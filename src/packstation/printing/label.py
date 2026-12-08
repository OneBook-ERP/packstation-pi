"""Label content and a printer-independent layout sized from the configured label in mm."""

import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

DOTS_PER_INCH = 203
MM_PER_INCH = 25.4
DEFAULT_LABEL_WIDTH_MM = 100
DEFAULT_LABEL_HEIGHT_MM = 75
FORBIDDEN_CHARACTERS = '^~"'
ELLIPSIS = "..."
QR_ALPHANUMERIC = re.compile(r"[0-9A-Z $%*+\-./:]*")
# Version: (modules, alphanumeric capacity, byte capacity) at error correction level Q,
# the strictest level either renderer uses, so the code never needs more modules than budgeted.
QR_VERSIONS = ((21, 16, 11), (25, 29, 20), (29, 47, 32), (33, 67, 46), (37, 87, 60))
QR_MAX_MAGNIFICATION = 10
QR_MIN_MAGNIFICATION = 3


def mm_to_dots(mm: float) -> int:
    """Printer dots for a length in mm at 203 dpi, rounded up (100 mm -> 800 dots)."""
    return math.ceil(mm * DOTS_PER_INCH / MM_PER_INCH - 1e-6)


@dataclass(frozen=True)
class LabelSize:
    """Label media size; the renderers work in dots."""

    width_mm: int = DEFAULT_LABEL_WIDTH_MM
    height_mm: int = DEFAULT_LABEL_HEIGHT_MM

    @property
    def width_dots(self) -> int:
        return mm_to_dots(self.width_mm)

    @property
    def height_dots(self) -> int:
        return mm_to_dots(self.height_mm)


DEFAULT_LABEL_SIZE = LabelSize()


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
    items_per_pack: int = 1
    qty: int | None = None
    operator_name: str | None = None  # printed only when the station config asks for it

    @property
    def quantity(self) -> int:
        """Pieces in the carton: the recorded qty, or packs times items per pack."""
        return self.pack_count * self.items_per_pack if self.qty is None else self.qty


@dataclass(frozen=True)
class Font:
    """One printer font choice: the language's font token, its cell height and advance in dots."""

    token: str
    height: int
    char_width: int


@dataclass(frozen=True)
class TextField:
    x: int
    y: int
    font: Font
    text: str

    @property
    def right(self) -> int:
        return self.x + len(self.text) * self.font.char_width

    @property
    def bottom(self) -> int:
        return self.y + self.font.height


@dataclass(frozen=True)
class QrField:
    x: int
    y: int
    magnification: int
    modules: int
    data: str

    @property
    def size(self) -> int:
        return self.magnification * self.modules


@dataclass(frozen=True)
class LabelLayout:
    width: int
    height: int
    texts: list[TextField]
    qr: QrField


def sanitize_text(text: str) -> str:
    """Printable ASCII only; printer command characters are removed, other characters become ?."""
    printable = "".join(c if c.isprintable() else " " for c in text)
    stripped = "".join(c for c in printable if c not in FORBIDDEN_CHARACTERS)
    return stripped.encode("ascii", errors="replace").decode("ascii")


def format_weight(total_weight_g: int) -> str:
    """Weight in kilograms with three decimals."""
    return f"{total_weight_g / 1000:.3f} kg"


def qr_modules(data: str) -> int:
    """Modules across the QR symbol needed for the data (alphanumeric or byte mode, level Q)."""
    is_alphanumeric = QR_ALPHANUMERIC.fullmatch(data) is not None
    for modules, alphanumeric, byte in QR_VERSIONS:
        if len(data) <= (alphanumeric if is_alphanumeric else byte):
            return modules
    raise ValueError(f"carton code too long for the label QR code: {len(data)} characters")


def cut_to_width(text: str, width: int, font: Font) -> str:
    """The text, cut with an ellipsis when it is wider than the given dots."""
    limit = max(width // font.char_width, len(ELLIPSIS))
    if len(text) <= limit:
        return text
    return text[: limit - len(ELLIPSIS)] + ELLIPSIS


def largest_font(
    fonts: Sequence[Font], height: float, text: str = "", width: int = 0, minimum: float = 0
) -> Font:
    """The tallest font no taller than height that fits the text in width (when width is given).

    When nothing fits, the smallest font at least `minimum` tall; the caller cuts the text.
    """
    allowed = [font for font in fonts if font.height <= height] or [min(fonts, key=font_height)]
    fitting = [font for font in allowed if not width or len(text) * font.char_width <= width]
    if fitting:
        return max(fitting, key=font_height)
    readable = [font for font in allowed if font.height >= minimum]
    return min(readable, key=font_height) if readable else max(allowed, key=font_height)


def font_height(font: Font) -> int:
    return font.height


def wrap_words(text: str, limit: int, max_lines: int) -> list[str]:
    """Greedy word wrap into at most max_lines lines of limit characters; the last is cut."""
    lines: list[str] = []
    rest = text.split()
    while rest and len(lines) < max_lines - 1:
        line = rest.pop(0)
        while rest and len(line) + 1 + len(rest[0]) <= limit:
            line += " " + rest.pop(0)
        if len(line) > limit:
            rest.insert(0, line[limit:])
            line = line[:limit]
        lines.append(line)
    if rest:
        last = " ".join(rest)
        lines.append(last if len(last) <= limit else last[: limit - len(ELLIPSIS)] + ELLIPSIS)
    return lines


def name_lines(name: str, fonts: Sequence[Font], unit: float, width: int) -> tuple[Font, list[str]]:
    """The item name on one line if it fits large enough, otherwise on two lines."""
    one_line = largest_font(fonts, unit * 0.8, name, width)
    if len(name) * one_line.char_width <= width and one_line.height >= unit * 0.55:
        return one_line, [name]
    font = largest_font(fonts, unit * 0.6, name[: len(name) // 2 + 8], width, minimum=unit * 0.4)
    return font, wrap_words(name, max(width // font.char_width, len(ELLIPSIS) + 1), 2)


def code_layout(code: str, fonts: Sequence[Font], unit: float, width: int) -> tuple[Font, list[str]]:
    """The carton code on one line, or split in two when even the smallest font is too wide.

    The code is never cut; a split prefers the hyphen nearest the middle.
    """
    font = largest_font(fonts, unit * 0.6, code, width)
    if len(code) * font.char_width <= width:
        return font, [code]
    hyphens = [index + 1 for index, character in enumerate(code) if character == "-"]
    split = min(hyphens or [len(code) // 2], key=lambda index: abs(index - len(code) / 2))
    if max(split, len(code) - split) * font.char_width > width:
        split = len(code) // 2
    halves = [code[:split], code[split:]]
    return largest_font(fonts, unit * 0.6, max(halves, key=len), width), halves


def layout_label(content: LabelContent, size: LabelSize, fonts: Sequence[Font]) -> LabelLayout:
    """Place every field inside the label.

    Top to bottom: item name (one or two lines), quantity, packs "by weight check"; then
    PARTIAL, weight, closed time, station and (when configured) the operator beside the QR
    code; the carton code along the bottom. When the label is too short for the lines beside
    the QR code, the operator goes first, then the station, then the closed time.
    """
    width, height = size.width_dots, size.height_dots
    margin = max(12, round(min(width, height) * 0.04))
    gap = max(6, margin // 2)
    usable = width - 2 * margin
    code = sanitize_text(content.carton_code)
    unit = height / 12
    texts: list[TextField] = []
    y = margin

    name_font, names = name_lines(sanitize_text(content.item_name).strip(), fonts, unit, usable)
    for line in names:
        texts.append(TextField(margin, y, name_font, cut_to_width(line, usable, name_font)))
        y += name_font.height + gap // 2
    y += gap - gap // 2

    for text, scale in (
        (f"QTY: {content.quantity} pcs", 1.25),
        (f"PACKS: {content.pack_count} x {content.items_per_pack} - by weight check", 0.6),
    ):
        font = largest_font(fonts, unit * scale, text, usable)
        texts.append(TextField(margin, y, font, cut_to_width(text, usable, font)))
        y += font.height + gap

    code_font, code_lines = code_layout(code, fonts, unit, usable)
    code_y = height - margin - len(code_lines) * code_font.height - (len(code_lines) - 1) * (gap // 2)
    modules = qr_modules(code)
    block_bottom = code_y - gap
    magnification = min(QR_MAX_MAGNIFICATION, (block_bottom - y) // modules, round(width * 0.3) // modules)
    qr = QrField(
        width - margin - max(QR_MIN_MAGNIFICATION, magnification) * modules,
        y,
        max(QR_MIN_MAGNIFICATION, magnification),
        modules,
        code,
    )
    lines = [
        ("PARTIAL", 1.2) if content.is_partial else None,
        (f"WEIGHT: {format_weight(content.total_weight_g)}", 0.8),
        (f"CLOSED {content.closed_at:%Y-%m-%d %H:%M}", 0.7),
        (f"STATION: {sanitize_text(content.station_code)}", 0.7),
        (f"PACKED BY: {sanitize_text(content.operator_name)}", 0.7) if content.operator_name else None,
    ]
    column = qr.x - gap - margin
    texts.extend(place_block([line for line in lines if line], fonts, unit, margin, y, column, gap, block_bottom))
    for index, line in enumerate(code_lines):
        texts.append(TextField(margin, code_y + index * (code_font.height + gap // 2), code_font, line))
    return LabelLayout(width, height, texts, qr)


def place_block(
    lines: list[tuple[str, float]],
    fonts: Sequence[Font],
    unit: float,
    x: int,
    top: int,
    width: int,
    gap: int,
    bottom: int,
) -> list[TextField]:
    """Stack lines from top; drop the last (lowest-priority) lines until the rest fit above bottom."""
    while lines:
        placed, y = [], top
        for text, scale in lines:
            font = largest_font(fonts, unit * scale, text, width)
            placed.append(TextField(x, y, font, cut_to_width(text, width, font)))
            y += font.height + gap
        if y - gap <= bottom:
            return placed
        lines = lines[:-1]
    return []


def scaled_fonts(
    base: Sequence[tuple[str, int, int]], scales: range, token: Callable[[str, int], str]
) -> list[Font]:
    """Every font a language offers: each base font at each whole-number magnification."""
    return [
        Font(token(name, scale), base_height * scale, base_width * scale)
        for name, base_width, base_height in base
        for scale in scales
    ]
