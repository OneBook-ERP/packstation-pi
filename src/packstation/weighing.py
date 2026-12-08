import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Verdict:
    """Outcome of one scale reading."""

    state: str
    delta_g: int = 0
    hold_remaining_ms: int = 0
    accepted_weight_g: int | None = None


class PackCounter:
    """Counts packs whose weight holds inside the accept window."""

    def __init__(
        self,
        target_g: int,
        tolerance_g: int,
        packs_per_carton: int,
        hold_ms: int = 1000,
        empty_below_g: int = 50,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._target_g = target_g
        self._tolerance_g = tolerance_g
        self._packs_per_carton = packs_per_carton
        self._hold_ms = hold_ms
        self._empty_below_g = empty_below_g
        self._clock = clock
        self.reset()

    @property
    def accepted_packs(self) -> list[int]:
        return list(self._accepted_packs)

    def reset(self) -> None:
        """Start a new carton."""
        self._accepted_packs: list[int] = []
        self._hold_started_at: float | None = None
        self._awaiting_empty = False

    def feed(self, weight_g: int | None) -> Verdict:
        """Process one reading; None means the scale is unavailable."""
        if weight_g is None:
            self._hold_started_at = None
            return Verdict("scale_unavailable")
        if len(self._accepted_packs) >= self._packs_per_carton:
            return Verdict("carton_full")
        if weight_g < self._empty_below_g:
            self._hold_started_at = None
            self._awaiting_empty = False
            return Verdict("empty")
        return self._judge(weight_g)

    def _judge(self, weight_g: int) -> Verdict:
        delta_g = self._target_g - weight_g
        if abs(delta_g) > self._tolerance_g:
            self._hold_started_at = None
            return Verdict("too_light" if delta_g > 0 else "too_heavy", delta_g)
        if self._awaiting_empty:
            return Verdict("in_range")
        return self._hold(weight_g)

    def _hold(self, weight_g: int) -> Verdict:
        now = self._clock()
        if self._hold_started_at is None:
            self._hold_started_at = now
        held_ms = (now - self._hold_started_at) * 1000
        if held_ms < self._hold_ms:
            return Verdict("in_range", hold_remaining_ms=round(self._hold_ms - held_ms))
        return self._accept(weight_g)

    def _accept(self, weight_g: int) -> Verdict:
        self._accepted_packs.append(weight_g)
        self._hold_started_at = None
        self._awaiting_empty = True
        return Verdict("accepted", accepted_weight_g=weight_g)
