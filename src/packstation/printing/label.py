from dataclasses import dataclass
from datetime import datetime

LABEL_WIDTH_DOTS = 812
LABEL_HEIGHT_DOTS = 1218
LEFT_MARGIN = 60
FIRST_LINE_Y = 80
LINE_SPACING = 70
QR_Y = 460
MAX_LINE_CHARS = 23
FORBIDDEN_CHARACTERS = '^~"'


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


def sanitize_text(text: str) -> str:
    """Printable ASCII only; printer command characters are removed, other characters become ?."""
    printable = "".join(c if c.isprintable() else " " for c in text)
    stripped = "".join(c for c in printable if c not in FORBIDDEN_CHARACTERS)
    return stripped.encode("ascii", errors="replace").decode("ascii")


def fit_line(text: str) -> str:
    """Sanitized text cut with an ellipsis so it fits the label width."""
    clean = sanitize_text(text)
    if len(clean) <= MAX_LINE_CHARS:
        return clean
    return clean[: MAX_LINE_CHARS - 3] + "..."


def format_weight(total_weight_g: int) -> str:
    """Weight in kilograms with three decimals."""
    return f"{total_weight_g / 1000:.3f} kg"


def label_lines(content: LabelContent) -> list[str]:
    """Human-readable text lines, top to bottom, shared by every printer language."""
    return [
        fit_line(content.item_name),
        f"PACKS: {content.pack_count}",
        f"WEIGHT: {format_weight(content.total_weight_g)}",
        f"CLOSED {content.closed_at:%Y-%m-%d %H:%M}",
        f"STATION: {sanitize_text(content.station_code)}",
    ]
