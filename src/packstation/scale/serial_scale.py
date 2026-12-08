import logging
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
        self.last_error: str | None = None
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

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
            while not self._stopped.is_set():
                line = device.readline()
                if line:
                    self._accept(line)

    def _accept(self, line: bytes) -> None:
        try:
            reading = self._parser(line)
        except Exception as error:  # noqa: BLE001 - a faulty parser must not kill the reader
            self._log_parser_failure(line, error)
            return
        if reading is not None:
            self.last_error = None
            self._latest = (reading, self._clock())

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


LINE_BUFFER_LIMIT = 4096


class BluetoothScale(SerialScale):
    """Scale on a Bluetooth serial (RFCOMM) connection to a paired device, read line by line."""

    def __init__(
        self,
        address: str,
        parser: Parser,
        channel: int = RFCOMM_CHANNEL,
        stale_after_seconds: float = DEFAULT_STALE_AFTER_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        socket_factory: Callable[[], socket.socket] = rfcomm_socket,
    ) -> None:
        self._address = address
        self._channel = channel
        self._socket_factory = socket_factory
        super().__init__(address, 0, parser, stale_after_seconds, clock)

    def _read_lines(self) -> None:
        with self._socket_factory() as connection:
            connection.settimeout(5)
            connection.connect((self._address, self._channel))
            connection.settimeout(0.2)
            buffer = b""
            while not self._stopped.is_set():
                try:
                    chunk = connection.recv(256)
                except TimeoutError:
                    continue
                if not chunk:
                    raise OSError("The Bluetooth scale closed the connection")
                *lines, buffer = (buffer + chunk).split(b"\n")
                buffer = buffer[-LINE_BUFFER_LIMIT:]
                for line in lines:
                    self._accept(line + b"\n")


class UnconfiguredScale:
    """Stands in until a scale port is chosen in the Devices dialog."""

    last_error = "No port chosen"

    def read(self) -> None:
        return None

    def close(self) -> None:
        pass
