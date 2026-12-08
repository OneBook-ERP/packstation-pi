from packstation.printing.label import (
    FIRST_LINE_Y,
    LABEL_HEIGHT_DOTS,
    LABEL_WIDTH_DOTS,
    LEFT_MARGIN,
    LINE_SPACING,
    QR_Y,
    LabelContent,
    label_lines,
    sanitize_text,
)


def zpl_text(x: int, y: int, text: str, height: int = 60) -> str:
    """One ZPL text field."""
    return f"^CF0,{height}^FO{x},{y}^FD{text}^FS"


def render_zpl(content: LabelContent) -> bytes:
    """ZPL program for a 4x6 inch label at 203 DPI; non-ASCII characters print as ?."""
    code = sanitize_text(content.carton_code)
    parts = ["^XA", f"^PW{LABEL_WIDTH_DOTS}", f"^LL{LABEL_HEIGHT_DOTS}"]
    for index, line in enumerate(label_lines(content)):
        parts.append(zpl_text(LEFT_MARGIN, FIRST_LINE_Y + index * LINE_SPACING, line))
    parts.append(f"^FO{LEFT_MARGIN},{QR_Y}^BQN,2,8^FDQA,{code}^FS")
    parts.append(zpl_text(LEFT_MARGIN, QR_Y + 380, code, height=50))
    if content.is_partial:
        parts.append(zpl_text(LEFT_MARGIN, QR_Y + 480, "PARTIAL", height=120))
    parts.append("^XZ")
    return "".join(parts).encode("ascii", errors="replace")
