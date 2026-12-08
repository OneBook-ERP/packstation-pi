from dataclasses import dataclass
from datetime import datetime

LABEL_WIDTH_DOTS = 812
LABEL_HEIGHT_DOTS = 1218


@dataclass(frozen=True)
class LabelContent:
    """Everything printed on one carton label."""

    carton_code: str
    item_name: str
    pack_count: int
    total_weight_g: int
    closed_at: datetime
    station_code: str
    is_partial: bool


def format_weight(total_weight_g: int) -> str:
    """Weight in kilograms with three decimals."""
    return f"{total_weight_g / 1000:.3f} kg"


def label_lines(content: LabelContent) -> list[str]:
    """Human-readable text lines, top to bottom, shared by every printer language."""
    return [
        content.item_name,
        f"PACKS: {content.pack_count}",
        f"WEIGHT: {format_weight(content.total_weight_g)}",
        f"CLOSED: {content.closed_at:%Y-%m-%d %H:%M}",
        f"STATION: {content.station_code}",
    ]
