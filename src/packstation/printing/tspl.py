from packstation.printing.label import (
    DEFAULT_LABEL_SIZE,
    LabelContent,
    LabelLayout,
    LabelSize,
    layout_for,
    scaled_fonts,
)

# Built-in bitmap fonts (name, width, height in dots) at whole-number magnifications.
TSPL_FONTS = scaled_fonts(
    (("2", 12, 20), ("3", 16, 24)), range(1, 7), lambda name, scale: f'"{name}",0,{scale},{scale}'
)
# Small labels: fonts 1 to 4 at their own size (font 1 is 8 x 12 dots).
TSPL_COMPACT_FONTS = scaled_fonts(
    (("1", 8, 12), ("2", 12, 20), ("3", 16, 24), ("4", 24, 32)),
    range(1, 2),
    lambda name, scale: f'"{name}",0,{scale},{scale}',
)
# ESC ! ? : the printer answers one status byte at once (0 = ready), even while it prints.
TSPL_STATUS_QUERY = b"\x1b!?"


def tspl_layout(content: LabelContent, size: LabelSize) -> LabelLayout:
    return layout_for(content, size, TSPL_FONTS, TSPL_COMPACT_FONTS)


def render_tspl(content: LabelContent, size: LabelSize = DEFAULT_LABEL_SIZE) -> bytes:
    """TSPL program for one print at 203 DPI; non-ASCII characters print as ?.

    One print is one row of the roll: with several labels across, the same label is drawn in
    every column and the row is printed once.
    """
    layout = tspl_layout(content, size)
    commands = [
        f"SIZE {size.row_width_mm:g} mm,{size.height_mm:g} mm",
        f"GAP {size.row_gap_mm:g} mm,0 mm",
        f"DENSITY {size.density}",
        f"SPEED {size.speed}",
        f"DIRECTION {size.direction}",
        "CLS",
    ]
    for offset in size.column_offsets_dots:
        for field in layout.texts:
            commands.append(f'TEXT {offset + field.x},{field.y},{field.font.token},"{field.text}"')
        qr = layout.qr
        commands.append(
            f'QRCODE {offset + qr.x},{qr.y},Q,{qr.magnification},A,0,M2,S7,"{qr.data}"'
        )
    commands.append("PRINT 1,1")
    return ("\r\n".join(commands) + "\r\n").encode("ascii", errors="replace")
