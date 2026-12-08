from dataclasses import dataclass
from typing import Protocol

DEFAULT_STALE_AFTER_SECONDS = 0.5


@dataclass(frozen=True)
class ScaleReading:
    """One weight sample; received_at is a time.monotonic() value."""

    weight_g: int
    is_stable: bool
    received_at: float


class Scale(Protocol):
    def read(self) -> ScaleReading | None:
        """Return the latest reading without blocking, or None if unavailable."""

    def close(self) -> None:
        """Release the underlying device."""
