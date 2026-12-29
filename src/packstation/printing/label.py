"""Label content and a printer-independent layout sized from the configured label in mm."""

import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from packstation.units import format_weight

DOTS_PER_INCH = 203
MM_PER_INCH = 25.4
DEFAULT_LABEL_WIDTH_MM = 100
DEFAULT_LABEL_HEIGHT_MM = 75
DEFAULT_COLUMN_SPACING_MM = 2  # column pitch = label width + 2 mm unless configured
DEFAULT_MARGIN_LEFT_MM = 1
DEFAULT_ROW_GAP_MM = 3
DEFAULT_DENSITY = 8
DEFAULT_SPEED = 4
COMPACT_BELOW_WIDTH_MM = 50  # the full layout was tested down to 50 x 30 mm
COMPACT_BELOW_HEIGHT_MM = 30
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
    """Label media: one label (cell) and the row it sits in; the renderers work in dots.

    A roll can carry several labels across (the Helett stock: 35 x 25 mm, three across). One
    print is then the whole row: the printer's page is row_width_mm wide, and the same label is
    drawn in every column at margin_left_mm + n * pitch_mm. With one column and no row width
    set, the page is the label itself, as before (margin and pitch are not used).
    """

    width_mm: int = DEFAULT_LABEL_WIDTH_MM
    height_mm: int = DEFAULT_LABEL_HEIGHT_MM
    columns: int = 1
    column_pitch_mm: float | None = None  # None: the label width + DEFAULT_COLUMN_SPACING_MM
    margin_left_mm: float = DEFAULT_MARGIN_LEFT_MM
    fixed_row_width_mm: float | None = None  # None: margins + columns, see row_width_mm
    row_gap_mm: float = DEFAULT_ROW_GAP_MM
    density: int = DEFAULT_DENSITY
    speed: int = DEFAULT_SPEED
    direction: int = 0  # TSPL DIRECTION: 0 or 1 (printed upside down relative to the feed)

    @property
    def width_dots(self) -> int:
        return mm_to_dots(self.width_mm)

    @property
    def height_dots(self) -> int:
        return mm_to_dots(self.height_mm)

    @property
    def is_single(self) -> bool:
        """One label per print with the page the size of the label (no margin, no pitch)."""
        return self.columns == 1 and self.fixed_row_width_mm is None

    @property
    def pitch_mm(self) -> float:
        """Distance from one column's left edge to the next column's."""
        if self.column_pitch_mm is None:
            return self.width_mm + DEFAULT_COLUMN_SPACING_MM
        return self.column_pitch_mm

    @property
    def cells_width_mm(self) -> float:
        """From the page's left edge to the right edge of the last column."""
        if self.is_single:
            return self.width_mm
        return self.margin_left_mm + (self.columns - 1) * self.pitch_mm + self.width_mm

    @property
    def row_width_mm(self) -> float:
        """The printer page (TSPL SIZE width): set by hand, else the columns plus both margins."""
        if self.fixed_row_width_mm is not None:
            return self.fixed_row_width_mm
        if self.is_single:
            return self.width_mm
        return self.cells_width_mm + self.margin_left_mm

    @property
    def row_width_dots(self) -> int:
        return mm_to_dots(self.row_width_mm)

    @property
    def column_offsets_dots(self) -> list[int]:
        """Left edge of each column on the page."""
        if self.is_single:
            return [0]
        return [mm_to_dots(self.margin_left_mm + index * self.pitch_mm)
                for index in range(self.columns)]

    @property
    def is_compact(self) -> bool:
        """Too small for the full layout: QR code, code and the key figures only."""
        return self.width_mm < COMPACT_BELOW_WIDTH_MM or self.height_mm < COMPACT_BELOW_HEIGHT_MM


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
    box_no: int | None = None  # the box number within its shift
    shift_name: str | None = None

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
    number = content.box_no
    lines = [
        (f"BOX {number:03d} - {sanitize_text(content.shift_name or '').upper()}", 1.2)
        if number else None,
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


COMPACT_MARGIN = 8  # 1 mm at 203 dpi: nothing is printed closer to a label's edge
QR_QUIET_MODULES = 4  # blank modules the QR standard asks for on every side
COMPACT_GAP = 4
CODE_LINE_GAP = 2
COMPACT_CODE_HEIGHT = 20  # the code in TSPL font 2 at most, so the item name still fits
COMPACT_LINE_HEIGHTS = (24, 20, 20, 20, 20)  # quantity, packs, PARTIAL, weight, closed time
COMPACT_NAME_HEIGHT = 20


def layout_for(
    content: LabelContent, size: LabelSize, fonts: Sequence[Font], compact_fonts: Sequence[Font]
) -> LabelLayout:
    """The full layout, or the compact one on a label smaller than 50 x 30 mm."""
    if size.is_compact:
        return compact_layout(content, size, compact_fonts)
    return layout_label(content, size, fonts)


def split_code(code: str, font: Font, width: int) -> list[str]:
    """The code on one line, else in two halves split at the hyphen nearest the middle."""
    if len(code) * font.char_width <= width:
        return [code]
    hyphens = [index + 1 for index, character in enumerate(code) if character == "-"]
    split = min(hyphens or [len(code) // 2], key=lambda index: abs(index - len(code) / 2))
    if max(split, len(code) - split) * font.char_width > width:
        split = len(code) // 2
    return [code[:split], code[split:]]


def compact_code(
    code: str, fonts: Sequence[Font], width: int, height: int
) -> tuple[Font, list[str]] | None:
    """The largest font (up to COMPACT_CODE_HEIGHT) that shows the whole code in one or two
    lines within width x height; one line wins a tie. None when nothing fits."""
    best = None
    for font in sorted(fonts, key=font_height):
        if font.height > COMPACT_CODE_HEIGHT:
            continue
        lines = split_code(code, font, width)
        tall = len(lines) * font.height + (len(lines) - 1) * CODE_LINE_GAP
        fits = max(len(line) for line in lines) * font.char_width <= width and tall <= height
        if fits and (best is None or (font.height, -len(lines)) > (best[0].height, -len(best[1]))):
            best = (font, lines)
    return best


def compact_layout(content: LabelContent, size: LabelSize, fonts: Sequence[Font]) -> LabelLayout:
    """A small label (the Helett 35 x 25 mm stock): what matters, in priority order.

    QR code of the carton code top left with its quiet zone; the carton code under it, whole
    (one line, or two in a smaller font); beside the QR code the quantity, pack count,
    PARTIAL, weight and closed time; the item name last, cut to the width. On 35 x 25 mm the
    code, quantity, PARTIAL and weight stay at font 2 (20 dots) or larger: when the lines do
    not fit, the closed time moves under the code and the pack count shrinks first, and the
    item name is the first line left out. Only on smaller labels does everything shrink and
    lines drop from the end. Nothing comes nearer than 1 mm to an edge.
    """
    width, height = size.width_dots, size.height_dots
    margin = COMPACT_MARGIN
    code = sanitize_text(content.carton_code)
    modules = qr_modules(code)
    code_width = width - 2 * margin
    choice = None
    for magnification in range(QR_MAX_MAGNIFICATION, QR_MIN_MAGNIFICATION - 1, -1):
        quiet = QR_QUIET_MODULES * magnification
        if (modules + 2 * QR_QUIET_MODULES) * magnification > width // 2 and magnification > (
            QR_MIN_MAGNIFICATION
        ):
            continue
        code_top = quiet + modules * magnification + quiet
        placed = compact_code(code, fonts, code_width, height - margin - code_top)
        if placed is not None:
            choice = magnification, code_top, placed
            break
    if choice is None:
        raise ValueError(f"label {size.width_mm} x {size.height_mm} mm is too small for {code}")
    magnification, code_top, (code_font, code_lines) = choice
    quiet = QR_QUIET_MODULES * magnification
    qr = QrField(quiet, quiet, magnification, modules, code)

    texts: list[TextField] = []
    y = code_top
    for line in code_lines:
        texts.append(TextField(margin, y, code_font, line))
        y += code_font.height + CODE_LINE_GAP
    code_bottom = y - CODE_LINE_GAP

    column_x = qr.x + qr.size + quiet
    column_width = width - margin - column_x
    column_bottom = code_top - COMPACT_GAP
    smallest = min(fonts, key=font_height)
    closed = f"{content.closed_at:%Y-%m-%d %H:%M}"
    times = [closed] if len(closed) * smallest.char_width <= column_width else [
        f"{content.closed_at:%Y-%m-%d}", f"{content.closed_at:%H:%M}"]
    packs = f"{content.pack_count} pack{'' if content.pack_count == 1 else 's'}"
    # (text, preferred height, smallest height allowed before anything is dropped)
    figures = [[f"{content.quantity} pcs", 24, 20], [packs, 20, 12]]
    box = [[f"BOX {content.box_no:03d}", 24, 20]] if content.box_no else []
    figures += [["PARTIAL", 20, 20]] if content.is_partial else []
    figures += [[format_weight(content.total_weight_g), 20, 20]]
    time_lines = [[text, 12, 12] for text in times]
    bottom_lines: list[list] = []
    column = None
    # First use the room under the code: the closed time moves there when it and the item name
    # both fit. Then shrink in priority order: the pack count to font 1, then the quantity to
    # font 2; last the closed time moves under the code anyway (the item name may then go).
    room = height - margin - (code_bottom + COMPACT_GAP)
    time_room = len(time_lines) * (smallest.height + COMPACT_GAP) + smallest.height
    steps = ("move", 1, 0) if room >= time_room else (1, 0, "move")
    for shrink in (None, *steps):
        if shrink == "move" and time_lines:
            bottom_lines, time_lines = time_lines, []
        elif shrink is not None:
            figures[shrink][1] = figures[shrink][2]
        column = stack_lines(box + figures + time_lines, fonts, column_x, column_width, margin,
                             column_bottom)
        if column is not None:
            break
    dropped = column is None
    if dropped:  # a label smaller than 35 x 25 mm: everything smaller, then drop the last lines
        column = fit_column([line[0] for line in box + figures], fonts, column_x, column_width, margin,
                            column_bottom)
        bottom_lines = time_lines + bottom_lines
    texts.extend(column)

    y = code_bottom + COMPACT_GAP
    for text, preferred, _smallest in bottom_lines:
        font = largest_font(fonts, preferred, text, code_width)
        if y + font.height > height - margin:
            break
        texts.append(TextField(margin, y, font, cut_to_width(text, code_width, font)))
        y += font.height + COMPACT_GAP
    else:
        name = sanitize_text(content.item_name).strip()
        if name and not dropped:  # the item name is the first thing left out
            for cap in (COMPACT_NAME_HEIGHT, smallest.height):
                font = largest_font(fonts, min(cap, height - margin - y), name, code_width)
                if y + font.height <= height - margin:
                    texts.append(TextField(margin, y, font, cut_to_width(name, code_width, font)))
                    break
    return LabelLayout(width, height, texts, qr)


def stack_lines(
    lines: list[list], fonts: Sequence[Font], x: int, width: int, top: int, bottom: int
) -> list[TextField] | None:
    """The lines stacked from top, each in the largest font up to its height that fits the
    width; None when they do not fit above bottom or a line would fall below its smallest."""
    placed, y = [], top
    for text, preferred, smallest in lines:
        font = largest_font(fonts, preferred, text, width)
        if font.height < smallest or len(text) * font.char_width > width:
            return None
        placed.append(TextField(x, y, font, text))
        y += font.height + COMPACT_GAP
    return placed if y - COMPACT_GAP <= bottom else None


def fit_column(
    entries: list[str], fonts: Sequence[Font], x: int, width: int, top: int, bottom: int
) -> list[TextField]:
    """Stack the lines from top; make them smaller, then drop the last ones, until they fit."""
    while entries:
        for limit in (99, 20, 12):
            placed, y = [], top
            for index, text in enumerate(entries):
                cap = min(COMPACT_LINE_HEIGHTS[min(index, len(COMPACT_LINE_HEIGHTS) - 1)], limit)
                font = largest_font(fonts, cap, text, width)
                placed.append(TextField(x, y, font, cut_to_width(text, width, font)))
                y += font.height + COMPACT_GAP
            if y - COMPACT_GAP <= bottom:
                return placed
        entries = entries[:-1]
    return []
