import os
import select
import socket
import time
from collections.abc import Callable
from typing import Protocol

import serial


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


class BluetoothPrinter:
    """Sends the label over a Bluetooth serial connection to a paired printer."""

    def __init__(
        self,
        address: str,
        channel: int = RFCOMM_CHANNEL,
        timeout_seconds: float = 5.0,
        socket_factory: Callable[[], socket.socket] = rfcomm_socket,
    ):
        self.address = address
        self.channel = channel
        self.timeout_seconds = timeout_seconds
        self._socket_factory = socket_factory

    def send(self, data: bytes) -> None:
        try:
            with self._socket_factory() as connection:
                connection.settimeout(self.timeout_seconds)
                connection.connect((self.address, self.channel))
                connection.sendall(data)
        except OSError as error:
            raise PrinterError(f"Cannot send to Bluetooth printer {self.address}: {error}") from error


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
