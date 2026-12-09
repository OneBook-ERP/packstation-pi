"""Labelled weight lines such as 'ST,GS, 1.012 kg': a number with its unit, 'US' when unstable."""

import re
import time

from packstation.scale.base import ScaleReading

WEIGHT_PATTERN = re.compile(rb"(-?\d+(?:\.\d+)?)\s*(kg|g)\b", re.IGNORECASE)


def parse_weight_line(line: bytes) -> ScaleReading | None:
    """Read a line such as 'ST,GS, 1.012 kg' as grams; unstable lines contain US."""
    match = WEIGHT_PATTERN.search(line)
    if match is None:
        return None
    grams = float(match.group(1)) * (1000 if match.group(2).lower() == b"kg" else 1)
    return ScaleReading(round(grams), b"US" not in line, time.monotonic())
