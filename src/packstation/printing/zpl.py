from packstation.printing.label import (
    DEFAULT_LABEL_SIZE,
    Font,
    LabelContent,
    LabelLayout,
    LabelSize,
    layout_for,
)

# Font 0 is scalable; its widest capitals and digits advance about 0.6 of the height.
ZPL_FONTS = [Font(f"^A0N,{height}", height, -(-height * 3 // 5)) for height in range(16, 161, 2)]
ZPL_COMPACT_FONTS = [Font(f"^A0N,{height}", height, -(-height * 3 // 5)) for height in range(12, 41, 2)]


def zpl_layout(content: LabelContent, size: LabelSize) -> LabelLayout:
    return layout_for(content, size, ZPL_FONTS, ZPL_COMPACT_FONTS)


def render_zpl(content: LabelContent, size: LabelSize = DEFAULT_LABEL_SIZE) -> bytes:
    """ZPL program for one print (a row of labels) at 203 DPI; non-ASCII characters print as ?."""
    layout = zpl_layout(content, size)
    parts = ["^XA", f"^PW{size.row_width_dots}", f"^LL{layout.height}"]
    for offset in size.column_offsets_dots:
        for field in layout.texts:
            parts.append(f"{field.font.token}^FO{offset + field.x},{field.y}^FD{field.text}^FS")
        qr = layout.qr
        parts.append(f"^FO{offset + qr.x},{qr.y}^BQN,2,{qr.magnification}^FDQA,{qr.data}^FS")
    parts.append("^XZ")
    return "".join(parts).encode("ascii", errors="replace")
