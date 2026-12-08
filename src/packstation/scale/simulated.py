import time

from packstation.scale.base import ScaleReading


class SimulatedScale:
    """In-memory scale for development and tests."""

    def __init__(self) -> None:
        self._reading: ScaleReading | None = None

    def set_weight(self, weight_g: int) -> None:
        self._reading = ScaleReading(weight_g, True, time.monotonic())

    def disconnect(self) -> None:
        self._reading = None

    def read(self) -> ScaleReading | None:
        return self._reading

    def close(self) -> None:
        self.disconnect()
