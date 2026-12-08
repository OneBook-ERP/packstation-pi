from packstation.printing.label import (
    DEFAULT_LABEL_SIZE,
    LabelContent,
    LabelLayout,
    LabelSize,
    layout_label,
    scaled_fonts,
)

# Built-in bitmap fonts (name, width, height in dots) at whole-number magnifications.
TSPL_FONTS = scaled_fonts(
    (("2", 12, 20), ("3", 16, 24)), range(1, 7), lambda name, scale: f'"{name}",0,{scale},{scale}'
)


def tspl_layout(content: LabelContent, size: LabelSize) -> LabelLayout:
    return layout_label(content, size, TSPL_FONTS)


def render_tspl(content: LabelContent, size: LabelSize = DEFAULT_LABEL_SIZE) -> bytes:
    """TSPL program for the configured label at 203 DPI; non-ASCII characters print as ?."""
    layout = tspl_layout(content, size)
    commands = [f"SIZE {size.width_mm} mm,{size.height_mm} mm", "GAP 0,0", "DIRECTION 0", "CLS"]
    for field in layout.texts:
        commands.append(f'TEXT {field.x},{field.y},{field.font.token},"{field.text}"')
    qr = layout.qr
    commands.append(f'QRCODE {qr.x},{qr.y},Q,{qr.magnification},A,0,M2,S7,"{qr.data}"')
    commands.append("PRINT 1")
    return ("\r\n".join(commands) + "\r\n").encode("ascii", errors="replace")
