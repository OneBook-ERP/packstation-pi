import os
import select
import time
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
                connection.flush()
        except (serial.SerialException, OSError) as error:
            raise PrinterError(f"Cannot write to printer port {self.port}: {error}") from error


class SimulatedPrinter:
    """Records every payload instead of printing."""

    def __init__(self):
        self.sent: list[bytes] = []

    def send(self, data: bytes) -> None:
        self.sent.append(data)
