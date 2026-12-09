"""Scale line protocols, chosen by the station config key scale_protocol.

opal_kg: a bare weight in kilograms per line (OPAL004 and similar Bluetooth scales).
weight_unit: a labelled line such as 'ST,GS, 1.012 kg' (the earlier serial default).
Without scale_protocol a Bluetooth scale reads opal_kg and a wired one weight_unit.
"""

from collections.abc import Callable

from packstation.scale.base import ScaleReading
from packstation.scale.protocols.opal import OpalKgParser
from packstation.scale.protocols.weight_unit import parse_weight_line

Parser = Callable[[bytes], ScaleReading | None]
OPAL_KG, WEIGHT_UNIT = "opal_kg", "weight_unit"
PROTOCOLS: dict[str, Callable[[], Parser]] = {
    OPAL_KG: OpalKgParser,
    WEIGHT_UNIT: lambda: parse_weight_line,
}


def default_protocol(is_bluetooth: bool) -> str:
    return OPAL_KG if is_bluetooth else WEIGHT_UNIT


def make_parser(name: str) -> Parser:
    """A new parser for one scale (a parser may keep recent readings to judge steadiness)."""
    if name not in PROTOCOLS:
        raise ValueError(f"Unknown scale_protocol {name!r}; use one of: {', '.join(PROTOCOLS)}")
    return PROTOCOLS[name]()
