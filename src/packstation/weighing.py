import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

EMPTY_BELOW_G = 50
HOLD_MS = 1000
DEFAULT_STABLE_BAND_G = 10  # two 5 g divisions of the OPAL scale


class State(StrEnum):
    """Verdict states shown to the operator."""

    EMPTY = "empty"
    TOO_LIGHT = "too_light"
    TOO_HEAVY = "too_heavy"
    IN_RANGE = "in_range"
    ACCEPTED = "accepted"
    CARTON_FULL = "carton_full"
    SCALE_UNAVAILABLE = "scale_unavailable"


@dataclass(frozen=True)
class Verdict:
    """Outcome of one scale reading."""

    state: State
    delta_g: int = 0
    hold_remaining_ms: int = 0
    accepted_weight_g: int | None = None


class PackCounter:
    """Counts packs whose weight holds inside the accept window.

    A pack counts once it has been in the window and stable for the whole hold, and the hold
    itself was steady: every reading of the hold within +-stable_band_g of the hold's centre
    (so the hold spans at most twice the band: a 10 g band takes flicker of two 5 g divisions
    either way), and the mean of the first half of the hold within half the band of the second
    half's. A weight
    that is still being filled or creeping restarts (or slides) the hold instead of counting
    while it moves. The band is never wider than half the tolerance. The pack is recorded at the
    hold's mean weight.
    """

    def __init__(
        self,
        target_g: int,
        tolerance_g: int,
        packs_per_carton: int,
        hold_ms: int = HOLD_MS,
        empty_below_g: int = EMPTY_BELOW_G,
        clock: Callable[[], float] = time.monotonic,
        stable_band_g: int = DEFAULT_STABLE_BAND_G,
    ):
        self._target_g = target_g
        self._tolerance_g = tolerance_g
        self._packs_per_carton = packs_per_carton
        self._hold_ms = hold_ms
        self._empty_below_g = empty_below_g
        self._clock = clock
        self._accepted_packs: list[int] = []
        self._hold_started_at: float | None = None
        self._awaiting_empty = False
        self._platform_loaded = False
        self._held: list[tuple[float, int]] = []
        self.stable_band_g = DEFAULT_STABLE_BAND_G
        self.set_stable_band(stable_band_g)

    def set_stable_band(self, band_g: int) -> None:
        """How far a reading of the hold may be from its centre (at most tolerance / 2)."""
        self.stable_band_g = max(1, min(int(band_g), self._tolerance_g // 2))

    @property
    def accepted_packs(self) -> list[int]:
        return list(self._accepted_packs)

    def reset(self) -> None:
        """Start a new carton; a pack still on the platform must be removed first."""
        self._accepted_packs = []
        self._restart_hold()
        self._awaiting_empty = self._platform_loaded

    def feed(self, weight_g: int | None, is_stable: bool = True) -> Verdict:
        """Process one reading; None means the scale is unavailable, unstable restarts the hold."""
        if weight_g is None:
            self._restart_hold()
            return Verdict(State.SCALE_UNAVAILABLE)
        self._platform_loaded = weight_g >= self._empty_below_g
        if len(self._accepted_packs) >= self._packs_per_carton:
            return Verdict(State.CARTON_FULL)
        if not self._platform_loaded:
            self._restart_hold()
            self._awaiting_empty = False
            return Verdict(State.EMPTY)
        return self._judge(weight_g, is_stable)

    def _judge(self, weight_g: int, is_stable: bool) -> Verdict:
        delta_g = self._target_g - weight_g
        if abs(delta_g) > self._tolerance_g:
            self._restart_hold()
            state = State.TOO_LIGHT if delta_g > 0 else State.TOO_HEAVY
            return Verdict(state, delta_g)
        if self._awaiting_empty:
            return Verdict(State.IN_RANGE)
        if not is_stable:
            self._restart_hold()
            return Verdict(State.IN_RANGE, hold_remaining_ms=self._hold_ms)
        return self._hold(weight_g)

    def _restart_hold(self) -> None:
        self._hold_started_at = None
        self._held = []

    def _hold(self, weight_g: int) -> Verdict:
        now = self._clock()
        self._held.append((now, weight_g))
        self._drop_unsteady_start()
        self._hold_started_at = self._held[0][0]
        held_ms = (now - self._hold_started_at) * 1000
        if held_ms < self._hold_ms:
            remaining_ms = round(self._hold_ms - held_ms)
            return Verdict(State.IN_RANGE, hold_remaining_ms=remaining_ms)
        if self._is_drifting():
            del self._held[: len(self._held) // 2]  # the hold continues from its second half
            self._hold_started_at = self._held[0][0]
            remaining_ms = round(self._hold_ms - (now - self._hold_started_at) * 1000)
            return Verdict(State.IN_RANGE, hold_remaining_ms=max(remaining_ms, 0))
        return self._accept(round(_mean(self._held)))

    def _drop_unsteady_start(self) -> None:
        """Drop the oldest readings until all are within +-band of their centre (the midpoint
        of the lowest and highest), i.e. they span at most twice the band."""
        while len(self._held) > 1:
            weights = [grams for _at, grams in self._held]
            if max(weights) - min(weights) <= 2 * self.stable_band_g:
                return
            self._held.pop(0)

    def _is_drifting(self) -> bool:
        half = len(self._held) // 2
        if half == 0:
            return False
        first, second = self._held[:half], self._held[-half:]
        return abs(_mean(second) - _mean(first)) > self.stable_band_g / 2

    def _accept(self, weight_g: int) -> Verdict:
        self._accepted_packs.append(weight_g)
        self._restart_hold()
        self._awaiting_empty = True
        return Verdict(State.ACCEPTED, accepted_weight_g=weight_g)


def _mean(held: list[tuple[float, int]]) -> float:
    return sum(grams for _at, grams in held) / len(held)


def settings_problem(target_g, tolerance_g) -> str | None:
    """Why a target and tolerance cannot be weighed against, or None.

    The tolerance must be above zero and below the target, as ERPNext requires for every item:
    a tolerance as large as the target would count two packs on the platform as one.
    """
    def is_number(value) -> bool:
        return isinstance(value, int | float) and not isinstance(value, bool)

    if not is_number(target_g) or target_g <= 0:
        return f"target_weight_grams {target_g!r} must be above 0"
    if not is_number(tolerance_g) or not 0 < tolerance_g < target_g:
        return f"tolerance_grams {tolerance_g!r} must be above 0 and below the target {target_g!r}"
    return None
