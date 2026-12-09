"""OPAL scales (OPAL004 over Bluetooth SPP): a bare weight in kilograms on every line.

Measured on the customer's OPAL004: about ten lines a second, each like b'0.125\\r\\n' - the
weight in kilograms with three decimals in 5 g steps, no header, no unit and no stability flag
(an empty platform shows 0.000 with an occasional 0.005). Without a unit exactly three decimals
are required; with a unit suffix (kg or g) fewer or more are fine. CRLF, LF and CR endings are
all split by the transports. Anything else is a parse failure (ValueError), which the
transport logs at most once every 10 s and which never refreshes the reading, so a scale that
only sends garbage goes stale and shows as a fault.

The scale sends no stability flag, so motion is judged here: a reading is stable once the
readings of the last half second span at least a quarter second and stay within 20 g (two 5 g
divisions either way). The pack hold then also requires every reading of the whole 1 s hold to
stay within scale_stable_band_g of the hold's mean, with no drift (see weighing.PackCounter).
"""

import re
import time
from collections import deque
from collections.abc import Callable
from decimal import ROUND_HALF_UP, Decimal

from packstation.scale.base import ScaleReading

# Without a unit the scale always sends kilograms with three decimals, so a line cut short at
# the start of a connection ('25' from '4.525') is refused instead of read as 25 kg.
BARE_LINE = re.compile(r"[+-]?\d{1,4}\.\d{3}")
UNIT_LINE = re.compile(r"([+-]?\d{1,4}(?:\.\d{1,4})?)\s*(kg|g)", re.IGNORECASE)
LIMIT_G = 1_000_000  # 1000 kg: beyond any bench scale, so such a line is noise
STABLE_WINDOW_S = 0.5
STABLE_SPAN_S = 0.25
STABLE_BAND_G = 20


class OpalKgParser:
    """Callable parser for one scale: line bytes -> ScaleReading, None for a blank line."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        window_s: float = STABLE_WINDOW_S,
        band_g: int = STABLE_BAND_G,
    ) -> None:
        self._clock = clock
        self._window_s = window_s
        self._band_g = band_g
        self._recent: deque[tuple[float, int]] = deque()

    def __call__(self, line: bytes) -> ScaleReading | None:
        try:
            text = line.decode("ascii").strip()
        except UnicodeDecodeError as error:
            raise ValueError("not ASCII") from error
        if not text:
            return None
        if BARE_LINE.fullmatch(text):
            number, unit = text, None
        elif match := UNIT_LINE.fullmatch(text):
            number, unit = match.groups()
        else:
            raise ValueError("not a weight in kg with three decimals")
        scale = 1 if unit and unit.lower() == "g" else 1000
        grams = int((Decimal(number) * scale).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        if abs(grams) >= LIMIT_G:
            raise ValueError("weight out of range")
        now = self._clock()
        return ScaleReading(grams, self._is_stable(now, grams), now)

    def _is_stable(self, now: float, grams: int) -> bool:
        self._recent.append((now, grams))
        while now - self._recent[0][0] > self._window_s:
            self._recent.popleft()
        span = now - self._recent[0][0]
        values = [value for _at, value in self._recent]
        return span >= STABLE_SPAN_S and max(values) - min(values) <= self._band_g
