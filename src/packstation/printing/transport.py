from typing import Protocol

import serial


class PrinterError(Exception):
    """The printer could not be reached or rejected the data."""


class PrinterTransport(Protocol):
    """Anything that can deliver a finished label program to a printer."""

    def send(self, data: bytes) -> None: ...


class RawDevicePrinter:
    """Writes straight to a device node such as /dev/usb/lp0."""

    def __init__(self, path: str):
        self.path = path

    def send(self, data: bytes) -> None:
        try:
            with open(self.path, "wb") as device:
                device.write(data)
        except OSError as error:
            raise PrinterError(f"Cannot write to printer device {self.path}: {error}") from error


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
