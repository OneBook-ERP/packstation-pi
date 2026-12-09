"""A 203 dpi bitmap of what a TSPL program prints, for checking a layout without a printer.

The TSPL program itself is read back (SIZE, TEXT, QRCODE), so the preview shows the exact
coordinates sent to the printer. Text is drawn as a monospace font stretched to the printer
font's cell (8 x 12 dots for font 1 and so on); the QR code is encoded here the same way the
layout budgets it (level Q, alphanumeric or byte mode), module for module. Label cells are
outlined in grey. Used by deploy/label_preview.py and the tests; never by the station.
"""

import re

from packstation.printing.label import QR_ALPHANUMERIC, mm_to_dots

TSPL_FONT_CELLS = {"1": (8, 12), "2": (12, 20), "3": (16, 24), "4": (24, 32), "5": (32, 48)}
SIZE = re.compile(r"^SIZE ([\d.]+) mm,([\d.]+) mm$")
TEXT = re.compile(r'^TEXT (\d+),(\d+),"(\d)",0,(\d+),(\d+),"([^"]*)"$')
QRCODE = re.compile(r'^QRCODE (\d+),(\d+),Q,(\d+),A,0,M2,S7,"([^"]*)"$')

# --- QR code, model 2, error correction level Q, versions 1 to 6 ---------------------------

ALPHANUMERIC = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"
ECC_PER_BLOCK_Q = (0, 13, 22, 18, 26, 18, 24)
BLOCKS_Q = (0, 1, 1, 2, 2, 4, 4)
FORMAT_BITS_Q = 3
MASK = 7


def _raw_modules(version: int) -> int:
    result = (16 * version + 128) * version + 64
    if version >= 2:
        aligns = version // 7 + 2
        result -= (25 * aligns - 10) * aligns - 55
    return result


def _data_codewords(version: int) -> int:
    return _raw_modules(version) // 8 - ECC_PER_BLOCK_Q[version] * BLOCKS_Q[version]


def _segment_bits(data: str) -> list[int]:
    bits: list[int] = []

    def put(value: int, length: int) -> None:
        bits.extend((value >> shift) & 1 for shift in reversed(range(length)))

    if QR_ALPHANUMERIC.fullmatch(data):
        put(0b0010, 4)
        put(len(data), 9)
        for index in range(0, len(data) - 1, 2):
            put(ALPHANUMERIC.index(data[index]) * 45 + ALPHANUMERIC.index(data[index + 1]), 11)
        if len(data) % 2:
            put(ALPHANUMERIC.index(data[-1]), 6)
    else:
        raw = data.encode("utf-8")
        put(0b0100, 4)
        put(len(raw), 8)
        for byte in raw:
            put(byte, 8)
    return bits


def _gf_multiply(x: int, y: int) -> int:
    z = 0
    for shift in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> shift) & 1) * x
    return z


def _rs_divisor(degree: int) -> list[int]:
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for index in range(degree):
            result[index] = _gf_multiply(result[index], root)
            if index + 1 < degree:
                result[index] ^= result[index + 1]
        root = _gf_multiply(root, 0x02)
    return result


def _rs_remainder(data: list[int], divisor: list[int]) -> list[int]:
    result = [0] * len(divisor)
    for byte in data:
        factor = byte ^ result.pop(0)
        result.append(0)
        for index, coefficient in enumerate(divisor):
            result[index] ^= _gf_multiply(coefficient, factor)
    return result


def _codewords(data: str) -> tuple[int, list[int]]:
    bits = _segment_bits(data)
    version = next(
        (v for v in range(1, len(BLOCKS_Q)) if len(bits) <= _data_codewords(v) * 8), None
    )
    if version is None:
        raise ValueError(f"too long for the preview QR code: {data!r}")
    capacity = _data_codewords(version) * 8
    bits += [0] * min(4, capacity - len(bits))
    bits += [0] * (-len(bits) % 8)
    words = [int("".join(map(str, bits[i : i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(words) < capacity // 8:
        words.append(pad)
        pad ^= 0xEC ^ 0x11
    blocks_count, ecc_length = BLOCKS_Q[version], ECC_PER_BLOCK_Q[version]
    raw_words = _raw_modules(version) // 8
    short_blocks = blocks_count - raw_words % blocks_count
    short_length = raw_words // blocks_count
    divisor = _rs_divisor(ecc_length)
    blocks, start = [], 0
    for index in range(blocks_count):
        length = short_length - ecc_length + (0 if index < short_blocks else 1)
        block = words[start : start + length]
        start += length
        ecc = _rs_remainder(block, divisor)
        if index < short_blocks:
            block.append(0)
        blocks.append(block + ecc)
    result = []
    for position in range(len(blocks[0])):
        for index, block in enumerate(blocks):
            if position != short_length - ecc_length or index >= short_blocks:
                result.append(block[position])
    return version, result


def qr_matrix(data: str) -> list[list[bool]]:
    """The QR symbol for the data as rows of dark (True) modules, without the quiet zone."""
    version, words = _codewords(data)
    size = version * 4 + 17
    dark = [[False] * size for _ in range(size)]
    fixed = [[False] * size for _ in range(size)]

    def put(x: int, y: int, value: bool) -> None:
        dark[y][x] = value
        fixed[y][x] = True

    for index in range(size):
        put(6, index, index % 2 == 0)
        put(index, 6, index % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                if 0 <= cx + dx < size and 0 <= cy + dy < size:
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) not in (2, 4))
    if version >= 2:
        for cx, cy in ((size - 7, size - 7),):  # versions 2-6 have one alignment pattern
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)
    _format_bits(put, size)
    bit = 0
    for right in range(size - 1, 0, -2):
        if right <= 6:
            right -= 1
        for vertical in range(size):
            for column in range(2):
                x = right - column
                y = size - 1 - vertical if (right + 1) & 2 == 0 else vertical
                if not fixed[y][x] and bit < len(words) * 8:
                    dark[y][x] = bool((words[bit >> 3] >> (7 - (bit & 7))) & 1)
                    bit += 1
    for y in range(size):
        for x in range(size):
            if not fixed[y][x] and ((x + y) % 2 + x * y % 3) % 2 == 0:  # mask 7
                dark[y][x] = not dark[y][x]
    _format_bits(put, size)
    return dark


def _format_bits(put, size: int) -> None:
    data = FORMAT_BITS_Q << 3 | MASK
    remainder = data
    for _ in range(10):
        remainder = (remainder << 1) ^ ((remainder >> 9) * 0x537)
    bits = (data << 10 | remainder) ^ 0x5412

    def bit(index: int) -> bool:
        return (bits >> index) & 1 != 0

    for index in range(6):
        put(8, index, bit(index))
    put(8, 7, bit(6))
    put(8, 8, bit(7))
    put(7, 8, bit(8))
    for index in range(9, 15):
        put(14 - index, 8, bit(index))
    for index in range(8):
        put(size - 1 - index, 8, bit(index))
    for index in range(8, 15):
        put(8, size - 15 + index, bit(index))
    put(8, size - 8, True)


# --- bitmap ---------------------------------------------------------------------------------


def row_image(program: bytes, cells: list[tuple[int, int]] | None = None):
    """The printed row of a TSPL program as a QImage at 203 dpi (one pixel per dot).

    cells: (left, width) in dots of each label to outline in grey; needs a QGuiApplication.
    """
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QImage, QPainter

    lines = program.decode("ascii").split("\r\n")
    width_mm, height_mm = next(map(float, m.groups()) for m in map(SIZE.match, lines) if m)
    image = QImage(mm_to_dots(width_mm), mm_to_dots(height_mm), QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    painter.setPen(QColor(200, 200, 200))
    for left, width in cells or []:
        painter.drawRect(left, 0, width - 1, image.height() - 1)
    font = QFont("Menlo")
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setBold(True)
    for line in lines:
        if match := TEXT.match(line):
            x, y, name, sx, sy, text = match.groups()
            cell_w, cell_h = TSPL_FONT_CELLS[name]
            cell_w, cell_h = cell_w * int(sx), cell_h * int(sy)
            font.setPixelSize(cell_h)
            painter.setFont(font)
            painter.setPen(QColor("black"))
            natural = painter.fontMetrics().horizontalAdvance("M") or 1
            painter.save()
            painter.translate(int(x), int(y))
            painter.scale(cell_w / natural, 1)
            for index, character in enumerate(text):
                painter.drawText(QRectF(index * natural, 0, natural, cell_h),
                                 Qt.AlignmentFlag.AlignCenter, character)
            painter.restore()
        elif match := QRCODE.match(line):
            x, y, magnification, data = match.groups()
            step = int(magnification)
            for row, modules in enumerate(qr_matrix(data)):
                for column, is_dark in enumerate(modules):
                    if is_dark:
                        painter.fillRect(int(x) + column * step, int(y) + row * step, step, step,
                                         QColor("black"))
    painter.end()
    return image
