import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

EMPTY_BELOW_G = 50
OUTSIDE_HOLD_MS = 1000  # how long an out-of-range pack must be steady to be offered
HOLD_MS = 1000  # PackCounter's parameter default; the service passes the item's pack hold
DEFAULT_STABLE_BAND_G = 10  # two 5 g divisions of the OPAL scale
DEFAULT_PACK_HOLD_S = 10
DEFAULT_BOX_HOLD_S = 3
MIN_HOLD_S = 1  # the shortest hold an item can have
PACK_HOLD_RANGE_S = (1, 60)
BOX_HOLD_RANGE_S = (1, 30)
PACKING_WEIGHT_RANGE_G = (0, 20000)
BOX_TOLERANCE_RANGE_G = (10, 2000)  # 0 = box weigh off for the item


class State(StrEnum):
    """Verdict states shown to the operator."""

    EMPTY = "empty"
    TOO_LIGHT = "too_light"
    TOO_HEAVY = "too_heavy"
    IN_RANGE = "in_range"
    ACCEPTED = "accepted"
    CARTON_FULL = "carton_full"
    SCALE_UNAVAILABLE = "scale_unavailable"
    BOX_CLEAR = "box_clear"
    BOX_EMPTY = "box_empty"
    BOX_TOO_LIGHT = "box_too_light"
    BOX_TOO_HEAVY = "box_too_heavy"
    BOX_IN_RANGE = "box_in_range"
    BOX_ACCEPTED = "box_accepted"


@dataclass(frozen=True)
class Verdict:
    """Outcome of one scale reading."""

    state: State
    delta_g: int = 0
    hold_remaining_ms: int = 0
    accepted_weight_g: int | None = None
    hold_total_ms: int = 0
    steady_g: int | None = None


class SteadyHold:
    """Readings that have stayed steady: the band and drift rules shared by packs and boxes.

    Every reading of the hold stays within +-band_g of the hold's centre (the oldest readings are
    dropped until they do, so the hold spans at most twice the band), and the hold is drifting
    while the mean of its first half is more than half the band from its second half's.
    """

    def __init__(self, band_g: int, clock: Callable[[], float]):
        self.band_g = band_g
        self._clock = clock
        self._held: list[tuple[float, int]] = []

    def add(self, weight_g: int) -> None:
        """Add a reading taken now; drop the oldest readings that no longer fit the band."""
        self._held.append((self._clock(), weight_g))
        self._drop_unsteady_start()

    def restart(self) -> None:
        self._held = []

    @property
    def held_ms(self) -> float:
        """How long the hold has lasted, from its oldest reading to its newest."""
        if not self._held:
            return 0.0
        return (self._held[-1][0] - self._held[0][0]) * 1000

    def is_drifting(self) -> bool:
        half = len(self._held) // 2
        if half == 0:
            return False
        first, second = self._held[:half], self._held[-half:]
        return abs(_mean(second) - _mean(first)) > self.band_g / 2

    def slide(self) -> None:
        """Continue the hold from its second half."""
        del self._held[: len(self._held) // 2]

    def mean_g(self) -> float:
        return _mean(self._held)

    def readings_since(self, started_at: float) -> list[tuple[float, int]]:
        return [(at, grams) for at, grams in self._held if at >= started_at]

    def _drop_unsteady_start(self) -> None:
        """Drop the oldest readings until all are within +-band of their centre (the midpoint
        of the lowest and highest), i.e. they span at most twice the band."""
        while len(self._held) > 1:
            weights = [grams for _at, grams in self._held]
            if max(weights) - min(weights) <= 2 * self.band_g:
                return
            self._held.pop(0)


def _band(band_g: int, tolerance_g: int) -> int:
    """The steady band: at most half the tolerance, at least 1 g."""
    return max(1, min(int(band_g), tolerance_g // 2))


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
        self._counted_pack_loaded = False
        self._awaiting_empty = False
        self._platform_loaded = False
        self._steady = SteadyHold(DEFAULT_STABLE_BAND_G, clock)
        self._outside = SteadyHold(DEFAULT_STABLE_BAND_G, clock)
        self.set_stable_band(stable_band_g)

    @property
    def stable_band_g(self) -> int:
        return self._steady.band_g

    def set_stable_band(self, band_g: int) -> None:
        """How far a reading of the hold may be from its centre (at most tolerance / 2)."""
        self._steady.band_g = self._outside.band_g = _band(band_g, self._tolerance_g)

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
            self._counted_pack_loaded = False
            return Verdict(State.EMPTY)
        return self._judge(weight_g, is_stable)

    def _judge(self, weight_g: int, is_stable: bool) -> Verdict:
        delta_g = self._target_g - weight_g
        if abs(delta_g) > self._tolerance_g:
            self._steady.restart()
            if is_stable and not self._awaiting_empty:
                self._outside.add(weight_g)
            else:
                self._outside.restart()
            state = State.TOO_LIGHT if delta_g > 0 else State.TOO_HEAVY
            return Verdict(state, delta_g)
        if self._awaiting_empty:
            return self._in_range(0)
        if not is_stable:
            self._restart_hold()
            return self._in_range(self._hold_ms)
        return self._hold(weight_g)

    @property
    def is_counted_pack_loaded(self) -> bool:
        """The pack just counted has not left the platform yet."""
        return self._counted_pack_loaded

    def steady_outside_g(self) -> int | None:
        """The weight of a pack outside the window that has been steady for a second, else None."""
        if self._outside.held_ms < OUTSIDE_HOLD_MS or self._outside.is_drifting():
            return None
        return round(self._outside.mean_g())

    def accept_outside(self, weight_g: int) -> None:
        """Count a pack outside the window, on a supervisor's say-so."""
        self._accept(weight_g)

    def _restart_hold(self) -> None:
        self._steady.restart()
        self._outside.restart()

    def _hold(self, weight_g: int) -> Verdict:
        self._steady.add(weight_g)
        held_ms = self._steady.held_ms
        if held_ms < self._hold_ms:
            return self._in_range(round(self._hold_ms - held_ms))
        if self._steady.is_drifting():
            self._steady.slide()  # the hold continues from its second half
            remaining_ms = round(self._hold_ms - self._steady.held_ms)
            return self._in_range(max(remaining_ms, 0))
        return self._accept(round(self._steady.mean_g()))

    def _in_range(self, remaining_ms: int) -> Verdict:
        return Verdict(
            State.IN_RANGE, hold_remaining_ms=remaining_ms, hold_total_ms=self._hold_ms
        )

    def _accept(self, weight_g: int) -> Verdict:
        self._accepted_packs.append(weight_g)
        self._counted_pack_loaded = True
        self._restart_hold()
        self._awaiting_empty = True
        return Verdict(State.ACCEPTED, accepted_weight_g=weight_g)


class BoxWeigher:
    """Judges the closed box against its expected gross weight (net packs + packing).

    A box only counts after the platform has read empty once (the last pack is never judged as
    a box). The box is accepted when the last hold_ms of readings were steady (the pack rule,
    with the band at most half the box tolerance) and every one of them was inside the window
    |reading - expected| <= tolerance; one reading outside restarts the acceptance clock while
    the steadiness clock keeps running, so flicker across the window edge never accepts. The
    gross is the rounded mean of the accepted readings. A steady hold that cannot be accepted
    offers its rounded mean as steady_g (for a supervisor override) until the reading moves.
    """

    def __init__(
        self,
        expected_g: int,
        tolerance_g: int,
        hold_ms: int,
        empty_below_g: int = EMPTY_BELOW_G,
        clock: Callable[[], float] = time.monotonic,
        stable_band_g: int = DEFAULT_STABLE_BAND_G,
    ):
        self._expected_g = expected_g
        self._tolerance_g = tolerance_g
        self._hold_ms = hold_ms
        self._empty_below_g = empty_below_g
        self._clock = clock
        self._steady = SteadyHold(_band(stable_band_g, tolerance_g), clock)
        self._inside_since: float | None = None
        self._seen_empty = False
        self._accepted = False

    @property
    def stable_band_g(self) -> int:
        return self._steady.band_g

    def set_stable_band(self, band_g: int) -> None:
        """The station's steady band, at most half the box tolerance (at least 1 g)."""
        self._steady.band_g = _band(band_g, self._tolerance_g)

    def feed(self, weight_g: int | None, is_stable: bool = True) -> Verdict:
        """Process one reading; None means the scale is unavailable, unstable restarts the hold."""
        if self._accepted:
            return Verdict(State.BOX_ACCEPTED)
        if weight_g is None:
            self._restart()
            return Verdict(State.SCALE_UNAVAILABLE)
        if weight_g < self._empty_below_g:
            self._restart()
            self._seen_empty = True
            return Verdict(State.BOX_EMPTY)
        if not self._seen_empty:
            self._restart()
            return Verdict(State.BOX_CLEAR)
        if not is_stable:
            self._restart()
            return self._judge(weight_g, remaining_ms=self._hold_ms)
        return self._hold(weight_g)

    def _restart(self) -> None:
        self._steady.restart()
        self._inside_since = None

    def _inside(self, weight_g: int) -> bool:
        return abs(self._expected_g - weight_g) <= self._tolerance_g

    def _judge(self, weight_g: int, remaining_ms: int, steady_g: int | None = None) -> Verdict:
        if self._inside(weight_g):
            return Verdict(
                State.BOX_IN_RANGE,
                hold_remaining_ms=remaining_ms,
                hold_total_ms=self._hold_ms,
                steady_g=steady_g,
            )
        delta_g = self._expected_g - weight_g
        state = State.BOX_TOO_LIGHT if delta_g > 0 else State.BOX_TOO_HEAVY
        return Verdict(state, delta_g, steady_g=steady_g)

    def _hold(self, weight_g: int) -> Verdict:
        self._steady.add(weight_g)
        now = self._clock()
        if not self._inside(weight_g):
            self._inside_since = None
        elif self._inside_since is None:
            self._inside_since = now
        steady_ms = round(self._steady.held_ms)
        if steady_ms >= self._hold_ms and self._steady.is_drifting():
            self._steady.slide()
            steady_ms = round(self._steady.held_ms)
        inside_ms = 0 if self._inside_since is None else round((now - self._inside_since) * 1000)
        if min(steady_ms, inside_ms) >= self._hold_ms:
            return self._accept()
        steady_g = round(self._steady.mean_g()) if steady_ms >= self._hold_ms else None
        remaining_ms = max(self._hold_ms - min(steady_ms, inside_ms), 0)
        return self._judge(weight_g, remaining_ms, steady_g)

    def _accept(self) -> Verdict:
        gross_g = round(_mean(self._steady.readings_since(self._inside_since)))
        self._accepted = True
        self._restart()
        return Verdict(State.BOX_ACCEPTED, accepted_weight_g=gross_g)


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


def box_settings_problem(
    target_g, tolerance_g, packing_weight_g, box_tolerance_g, pack_hold_s, box_hold_s
) -> str | None:
    """Why an item's box and hold settings cannot be used, or None.

    Box tolerance 0 switches box weigh off; otherwise it must be 10 to 2000 g and below the
    lightest accepted pack (target - tolerance), or a box missing a pack would pass.
    """
    limits = (
        ("packing_weight_g", packing_weight_g, PACKING_WEIGHT_RANGE_G),
        ("pack_hold_s", pack_hold_s, PACK_HOLD_RANGE_S),
        ("box_hold_s", box_hold_s, BOX_HOLD_RANGE_S),
    )
    for name, value, (low, high) in limits:
        if not _is_whole(value) or not low <= value <= high:
            return f"{name} {value!r} must be a whole number from {low} to {high}"
    return _box_tolerance_problem(target_g, tolerance_g, box_tolerance_g)


def _box_tolerance_problem(target_g, tolerance_g, box_tolerance_g) -> str | None:
    low, high = BOX_TOLERANCE_RANGE_G
    if not _is_whole(box_tolerance_g):
        return f"box_tolerance_g {box_tolerance_g!r} must be a whole number: 0 (off) or {low} to {high}"
    if box_tolerance_g == 0:
        return None
    lightest_pack_g = target_g - tolerance_g
    if not low <= box_tolerance_g <= high or box_tolerance_g >= lightest_pack_g:
        return (
            f"box_tolerance_g {box_tolerance_g!r} must be 0 (off) or {low} to {high}"
            f" and below the lightest accepted pack {lightest_pack_g!r}"
        )
    return None


def _is_whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
