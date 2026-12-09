import errno
import logging
import re
import socket
import threading
import time
from collections.abc import Callable

import serial

from packstation.printing.transport import RFCOMM_CHANNEL, rfcomm_socket
from packstation.scale.base import DEFAULT_STALE_AFTER_SECONDS, ScaleReading

LOGGER = logging.getLogger(__name__)
Parser = Callable[[bytes], ScaleReading | None]
RECONNECT_DELAY_SECONDS = 0.5
PARSER_LOG_INTERVAL_SECONDS = 10
LOGGED_LINE_LIMIT = 80
LINE_END = re.compile(rb"\r\n|\r|\n")
LINE_BUFFER_LIMIT = 4096


class LineSplitter:
    """Bytes in, whole lines out; a line may end with CRLF, LF or CR alone."""

    def __init__(self) -> None:
        self._buffer = b""

    def feed(self, chunk: bytes) -> list[bytes]:
        *lines, self._buffer = LINE_END.split(self._buffer + chunk)
        self._buffer = self._buffer[-LINE_BUFFER_LIMIT:]
        return [line + b"\n" for line in lines if line.strip()]


class SerialScale:
    """Scale on a serial device path (RS-232 adapter or Bluetooth serial).

    A reading older than stale_after_seconds is withheld, so a cable pulled at the scale end
    counts as unavailable; keep it shorter than the pack hold.
    """

    def __init__(
        self,
        port: str,
        baud: int,
        parser: Parser,
        stale_after_seconds: float = DEFAULT_STALE_AFTER_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._port = port
        self._baud = baud
        self._parser = parser
        self._stale_after_seconds = stale_after_seconds
        self._clock = clock
        self._next_parser_log_at = 0.0
        self._latest: tuple[ScaleReading, float] | None = None
        self.last_error: str | None = self._initial_error()
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _initial_error(self) -> str | None:
        return None

    def read(self) -> ScaleReading | None:
        latest = self._latest
        if latest is None:
            return None
        reading, arrived_at = latest
        if self._clock() - arrived_at > self._stale_after_seconds:
            return None
        return reading

    def close(self) -> None:
        self._stopped.set()
        self._thread.join(timeout=2)

    def _run(self) -> None:
        while not self._stopped.is_set():
            try:
                self._read_lines()
            except (serial.SerialException, OSError) as error:
                self._latest = None
                self.last_error = str(error) or type(error).__name__
                self._stopped.wait(RECONNECT_DELAY_SECONDS)

    def _read_lines(self) -> None:
        with serial.Serial(self._port, self._baud, timeout=0.1) as device:
            lines = LineSplitter()
            while not self._stopped.is_set():
                chunk = device.read(max(1, device.in_waiting))
                for line in lines.feed(chunk):
                    self._accept(line)

    def _accept(self, line: bytes) -> None:
        try:
            reading = self._parser(line)
        except Exception as error:  # noqa: BLE001 - a faulty parser must not kill the reader
            self._log_parser_failure(line, error)
            self._note_unreadable(error)
            return
        if reading is not None:
            self.last_error = None
            self._latest = (reading, self._clock())
            self._note_reading()

    def _note_unreadable(self, error: Exception) -> None:
        """A line that is not a weight never refreshes the reading; the reason is kept for the
        Devices dialog, which shows it once the last good reading has gone stale."""
        self.last_error = f"Scale data not understood ({error})"

    def _note_reading(self) -> None:
        """Hook for transports that track their link."""

    def _log_parser_failure(self, line: bytes, error: Exception) -> None:
        """Warn about a line the parser choked on, at most once every few seconds."""
        now = self._clock()
        if now < self._next_parser_log_at:
            return
        self._next_parser_log_at = now + PARSER_LOG_INTERVAL_SECONDS
        LOGGER.warning(
            "Scale line not understood (%s: %s): %r",
            type(error).__name__,
            error,
            line[:LOGGED_LINE_LIMIT],
        )


RETRY_DELAYS_SECONDS = (0.5, 1.0, 2.0, 4.0, 5.0)
SILENCE_RECONNECT_SECONDS = 2.0
CONNECT_TIMEOUT_SECONDS = 5.0
STUCK_AFTER_BUSY = 2
NOT_FOUND_ERRNOS = frozenset({errno.EHOSTDOWN, errno.EHOSTUNREACH, errno.ETIMEDOUT,
                              errno.ENOENT, errno.ECONNRESET})
SEARCHING, CONNECTED, NOT_FOUND, ERROR = "searching", "connected", "not_found", "error"


def release_with_bluetoothctl(address: str) -> None:
    """Drop BlueZ's own link to the scale ('bluetoothctl disconnect <address>')."""
    from packstation.devices import BluetoothControl

    BluetoothControl().disconnect(address)


class BluetoothScale(SerialScale):
    """Scale on a Bluetooth serial (RFCOMM) connection to a paired device, read line by line.

    The link is kept up by the reader thread, never by weighing or the interface:
    - connect() failing with EBUSY (BlueZ keeps an ACL link up after pairing) releases that link
      with 'bluetoothctl disconnect <address>' and retries;
    - a closed socket, a socket error or no bytes for silence_reconnect_s (the scale streams
      about ten lines a second) closes the connection and connects again;
    - failed attempts back off through retry_delays (the last delay repeats).
    link_state and last_error say what is happening, for the Devices dialog: searching
    (connecting, or connected and waiting for the first weight), connected, not_found (switched
    off or out of range) or error (with the reason).
    """

    def __init__(
        self,
        address: str,
        parser: Parser,
        channel: int = RFCOMM_CHANNEL,
        stale_after_seconds: float = DEFAULT_STALE_AFTER_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        socket_factory: Callable[[], socket.socket] = rfcomm_socket,
        release_link: Callable[[str], None] = release_with_bluetoothctl,
        retry_delays: tuple[float, ...] = RETRY_DELAYS_SECONDS,
        silence_reconnect_s: float = SILENCE_RECONNECT_SECONDS,
    ) -> None:
        self._address = address
        self._channel = channel
        self._socket_factory = socket_factory
        self._release_link = release_link
        self._retry_delays = retry_delays
        self._silence_reconnect_s = silence_reconnect_s
        self._failures = 0
        self._busy_count = 0
        self.link_state = SEARCHING
        super().__init__(address, 0, parser, stale_after_seconds, clock)

    def _initial_error(self) -> str | None:
        return f"Connecting to {self._address}"

    def _run(self) -> None:
        while not self._stopped.is_set():
            try:
                self._read_lines()
            except OSError as error:
                self._latest = None
                self._note_failure(error)
            if self._stopped.is_set():
                return
            step = min(max(self._failures, 1), len(self._retry_delays))
            self._stopped.wait(self._retry_delays[step - 1])

    def _note_failure(self, error: OSError) -> None:
        self._failures += 1
        reason = str(error) or type(error).__name__
        if error.errno == errno.EBUSY:
            self._busy_count += 1
            self._release()
            if self._busy_count >= STUCK_AFTER_BUSY:
                self._set_link(ERROR, f"Bluetooth link busy ({reason}) - retrying. If it stays,"
                                      " run: bluetoothctl power off; bluetoothctl power on")
            else:
                self._set_link(SEARCHING, "Bluetooth link busy - releasing it and retrying")
            return
        self._busy_count = 0
        if isinstance(error, TimeoutError) or error.errno in NOT_FOUND_ERRNOS:
            self._set_link(NOT_FOUND, reason)
        elif self.link_state == CONNECTED:
            self._set_link(SEARCHING, f"Link lost ({reason}) - reconnecting")
        else:
            self._set_link(ERROR, reason)
        if self._failures == 1 or self._failures % 30 == 0:
            LOGGER.warning("Bluetooth scale %s: %s", self._address, reason)

    def _release(self) -> None:
        try:
            self._release_link(self._address)
        except Exception as error:  # noqa: BLE001 - a failed release is retried next time
            LOGGER.warning("Could not release the Bluetooth link to %s: %s", self._address, error)

    def _set_link(self, state: str, reason: str | None) -> None:
        self.link_state = state
        self.last_error = reason

    def _note_reading(self) -> None:
        self.link_state = CONNECTED
        self._failures = 0

    def _note_unreadable(self, error: Exception) -> None:
        super()._note_unreadable(error)
        self.link_state = ERROR

    def _read_lines(self) -> None:
        with self._socket_factory() as connection:
            connection.settimeout(CONNECT_TIMEOUT_SECONDS)
            connection.connect((self._address, self._channel))
            if self._stopped.is_set():
                return
            self._busy_count = 0
            if self.link_state != CONNECTED:
                self._set_link(SEARCHING, "Connected - waiting for a weight")
            connection.settimeout(0.2)
            lines = LineSplitter()
            is_first_line = True  # it may be cut short: the scale was streaming already
            heard_at = time.monotonic()
            while not self._stopped.is_set():
                try:
                    chunk = connection.recv(256)
                except TimeoutError:
                    if time.monotonic() - heard_at > self._silence_reconnect_s:
                        raise OSError(
                            f"No data for {self._silence_reconnect_s:g} s"
                        )
                    continue
                if not chunk:
                    raise OSError("The Bluetooth scale closed the connection")
                heard_at = time.monotonic()
                for line in lines.feed(chunk):
                    if is_first_line:
                        is_first_line = False
                        continue
                    self._accept(line)


class UnconfiguredScale:
    """Stands in until a scale port is chosen in the Devices dialog."""

    last_error = "No port chosen"

    def read(self) -> None:
        return None

    def close(self) -> None:
        pass
