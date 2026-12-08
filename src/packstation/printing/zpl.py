from packstation.printing.label import (
    DEFAULT_LABEL_SIZE,
    Font,
    LabelContent,
    LabelLayout,
    LabelSize,
    layout_label,
)

# Font 0 is scalable; its widest capitals and digits advance about 0.6 of the height.
ZPL_FONTS = [Font(f"^A0N,{height}", height, -(-height * 3 // 5)) for height in range(16, 161, 2)]


def zpl_layout(content: LabelContent, size: LabelSize) -> LabelLayout:
    return layout_label(content, size, ZPL_FONTS)


def render_zpl(content: LabelContent, size: LabelSize = DEFAULT_LABEL_SIZE) -> bytes:
    """ZPL program for the configured label at 203 DPI; non-ASCII characters print as ?."""
    layout = zpl_layout(content, size)
    parts = ["^XA", f"^PW{layout.width}", f"^LL{layout.height}"]
    for field in layout.texts:
        parts.append(f"{field.font.token}^FO{field.x},{field.y}^FD{field.text}^FS")
    qr = layout.qr
    parts.append(f"^FO{qr.x},{qr.y}^BQN,2,{qr.magnification}^FDQA,{qr.data}^FS")
    parts.append("^XZ")
    return "".join(parts).encode("ascii", errors="replace")
