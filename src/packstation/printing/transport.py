import contextlib
import errno
import logging
import os
import select
import socket
import time
from collections.abc import Callable
from typing import Protocol

import serial

LOGGER = logging.getLogger(__name__)


class PrinterError(Exception):
    """The printer could not be reached or rejected the data."""


class PrinterTransport(Protocol):
    """Anything that can deliver a finished label program to a printer."""

    def send(self, data: bytes) -> None: ...


class RawDevicePrinter:
    """Writes straight to a device node such as /dev/usb/lp0, giving up after a deadline."""

    def __init__(self, path: str, timeout_seconds: float = 5.0):
        self.path = path
        self.timeout_seconds = timeout_seconds

    def send(self, data: bytes) -> None:
        try:
            descriptor = os.open(self.path, os.O_WRONLY | os.O_NONBLOCK | os.O_TRUNC)
        except OSError as error:
            raise PrinterError(f"Cannot write to printer device {self.path}: {error}") from error
        try:
            self._write_all(descriptor, data)
        except OSError as error:
            raise PrinterError(f"Cannot write to printer device {self.path}: {error}") from error
        finally:
            os.close(descriptor)

    def _write_all(self, descriptor: int, data: bytes) -> None:
        deadline = time.monotonic() + self.timeout_seconds
        view = memoryview(data)
        while view:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([], [descriptor], [], remaining)[1]:
                raise PrinterError(
                    f"Printer device {self.path} did not accept data within"
                    f" {self.timeout_seconds:g} s"
                )
            try:
                view = view[os.write(descriptor, view) :]
            except BlockingIOError:
                continue


class SerialPrinter:
    """Writes to a Bluetooth or USB serial port."""

    def __init__(self, port: str, baudrate: int = 9600, timeout_seconds: float = 5.0):
        self.port = port
        self.baudrate = baudrate
        self.timeout_seconds = timeout_seconds

    def send(self, data: bytes) -> None:
        try:
            with serial.Serial(
                self.port,
                self.baudrate,
                timeout=self.timeout_seconds,
                write_timeout=self.timeout_seconds,
            ) as connection:
                connection.write(data)
                self._drain(connection)
        except (serial.SerialException, OSError) as error:
            raise PrinterError(f"Cannot write to printer port {self.port}: {error}") from error

    def _drain(self, connection) -> None:
        """Wait for the port to send everything, but never past the deadline.

        flush() (tcdrain) has no timeout; if the printer stops taking data, the unsent rest is
        dropped so that closing the port cannot hang either.
        """
        deadline = time.monotonic() + self.timeout_seconds
        while connection.out_waiting:
            if time.monotonic() >= deadline:
                connection.reset_output_buffer()
                raise PrinterError(
                    f"Printer port {self.port} did not take the label within"
                    f" {self.timeout_seconds:g} s"
                )
            time.sleep(0.02)


RFCOMM_CHANNEL = 1


def rfcomm_socket() -> socket.socket:
    """A Bluetooth serial (RFCOMM) socket; plain sockets, so no rfcomm bind and no sudo."""
    family = getattr(socket, "AF_BLUETOOTH", None)
    if family is None:
        raise OSError("Bluetooth sockets are not available on this system")
    return socket.socket(family, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)


BUSY_RETRIES = 2
RELEASE_TIMEOUT_SECONDS = 5.0
STATUS_WAIT_SECONDS = 2.0
NOT_FOUND_ERRNOS = frozenset({errno.EHOSTDOWN, errno.EHOSTUNREACH, errno.ETIMEDOUT,
                              errno.ENOENT, errno.ECONNRESET})
# TSPL status byte (ESC ! ?): bits that stop a label. 0x08 (no ribbon) is ignored on purpose:
# a direct thermal printer has none; 0x20 means printing, which is fine.
# 0x40 is not in the base TSPL table (model specific), hence the guess.
STATUS_FAULTS = ((0x01, "head open"), (0x02, "paper jam"), (0x04, "out of paper"),
                 (0x10, "paused"), (0x40, "printer error 0x40 (cover open?)"),
                 (0x80, "printer error"))
STATUS_HINTS = ((0x01, "close the print head"),
                (0x06, "reseat the roll, press feed or calibrate (check label_row_gap_mm)"),
                (0x10, "press the feed button"), (0xC0, "switch the printer off and on"))


def release_bluetooth_link(address: str, timeout: float) -> None:
    """Drop BlueZ's own link to the device ('bluetoothctl disconnect <address>'); never unpairs."""
    from packstation.devices import BluetoothControl

    BluetoothControl().disconnect(address, timeout)


def status_faults(status: int) -> list[str]:
    return [reason for bit, reason in STATUS_FAULTS if status & bit]


def status_message(status: int) -> str:
    """'Printer reports: paper jam, out of paper (status 06) - reseat the roll, ..., then Retry'."""
    hints = [hint for bits, hint in STATUS_HINTS if status & bits]
    return (f"Printer reports: {', '.join(status_faults(status))} (status {status:02x})"
            f" - {'; '.join(hints)}, then Retry")


class BluetoothPrinter:
    """Sends the label over a Bluetooth serial (RFCOMM) connection to a paired printer.

    Each label opens its own connection, so a printer that was switched off and on is simply
    found again by the next label. BlueZ can leave a link up (after pairing, or after the
    printer went away) that makes connect() fail with EBUSY: the link is then released with
    'bluetoothctl disconnect <address>' and the connection tried again (twice at most).
    With status_query (TSPL: ESC ! ?) the printer is asked for its status before the label,
    so "out of paper" or "head open" is reported instead of a silent loss, and again after it,
    which also makes sure every byte has reached the printer before the connection closes.
    The whole send, retries included, gives up after 2 x timeout_seconds: the station's print
    deadline.
    """

    def __init__(
        self,
        address: str,
        channel: int = RFCOMM_CHANNEL,
        timeout_seconds: float = 5.0,
        socket_factory: Callable[[], socket.socket] = rfcomm_socket,
        release_link: Callable[[str, float], None] = release_bluetooth_link,
        status_query: bytes | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.address = address
        self.channel = channel
        self.timeout_seconds = timeout_seconds
        self.status_query = status_query
        self._socket_factory = socket_factory
        self._release_link = release_link
        self._clock = clock

    def send(self, data: bytes) -> None:
        deadline = self._clock() + 2 * self.timeout_seconds
        for attempt in range(BUSY_RETRIES + 1):
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise PrinterError(
                    f"Bluetooth printer {self.address} did not take the label within"
                    f" {2 * self.timeout_seconds:g} s"
                )
            try:
                self._send_once(data, deadline)
                return
            except OSError as error:
                if error.errno == errno.EBUSY:
                    if attempt < BUSY_RETRIES:
                        self._release(deadline)
                        continue
                    raise PrinterError(
                        f"Bluetooth link to the printer {self.address} stays busy ({error})."
                        " Run: bluetoothctl power off; bluetoothctl power on"
                    ) from error
                if error.errno == errno.ECONNREFUSED:
                    raise PrinterError(
                        f"Bluetooth printer {self.address} refused the connection on channel"
                        f" {self.channel} ({error}) - check printer_channel, and that this is"
                        " the classic address, not the '-LE' one"
                    ) from error
                if isinstance(error, TimeoutError) or error.errno in NOT_FOUND_ERRNOS:
                    raise PrinterError(
                        f"Bluetooth printer {self.address} not found - is it switched on and"
                        f" in range? ({error or 'timed out'})"
                    ) from error
                raise PrinterError(
                    f"Cannot send to Bluetooth printer {self.address}: {error}"
                ) from error

    def _send_once(self, data: bytes, deadline: float) -> None:
        with self._socket_factory() as connection:
            connection.settimeout(self._left(deadline, self.timeout_seconds))
            connection.connect((self.address, self.channel))
            answered = True
            if self.status_query is not None:
                status = self._query_status(connection, deadline)
                if status == b"":
                    raise OSError(errno.ECONNRESET, "the printer closed the connection")
                answered = status is not None
                if status and status_faults(status[0]):
                    raise PrinterError(status_message(status[0]))
            connection.settimeout(self._left(deadline, self.timeout_seconds))
            connection.sendall(data)
            if self.status_query is not None:
                if not answered:
                    self._drain(connection)  # a late answer to the first query
                status = self._query_status(connection, deadline)
                if not status:
                    LOGGER.warning("Bluetooth printer %s: no status after the label (%s);"
                                   " counted as sent", self.address,
                                   "closed" if status == b"" else "no answer")
                elif status_faults(status[0]):
                    raise PrinterError(
                        f"{status_message(status[0])}. The row may have printed partly: check"
                        " the labels before Retry, or skip the label"
                    )

    def _query_status(self, connection: socket.socket, deadline: float) -> bytes | None:
        """The status byte, b"" if the printer closed the connection, None if no answer."""
        connection.sendall(self.status_query)
        connection.settimeout(self._left(deadline, STATUS_WAIT_SECONDS))
        try:
            return connection.recv(1)
        except TimeoutError:
            return None  # some firmware does not answer; the label is sent all the same

    def _drain(self, connection: socket.socket) -> None:
        connection.settimeout(0.05)
        with contextlib.suppress(TimeoutError):
            while connection.recv(64):
                pass

    def _left(self, deadline: float, limit: float) -> float:
        return max(0.05, min(limit, deadline - self._clock()))

    def _release(self, deadline: float) -> None:
        try:
            self._release_link(self.address, self._left(deadline, RELEASE_TIMEOUT_SECONDS))
        except Exception as error:  # noqa: BLE001 - the retry says whether it helped
            LOGGER.warning("Could not release the Bluetooth link to %s: %s", self.address, error)


class UnconfiguredPrinter:
    """Stands in until a printer is chosen in the Devices dialog."""

    def send(self, data: bytes) -> None:
        raise PrinterError("No printer chosen - open Devices to connect one")


class SimulatedPrinter:
    """Records every payload instead of printing."""

    def __init__(self):
        self.sent: list[bytes] = []

    def send(self, data: bytes) -> None:
        self.sent.append(data)
