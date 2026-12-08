import logging
import threading
import time
from collections.abc import Callable

import serial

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
            except (serial.SerialException, OSError):
                self._latest = None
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
