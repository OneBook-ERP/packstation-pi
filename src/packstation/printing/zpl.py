from packstation.printing.label import (
    LABEL_HEIGHT_DOTS,
    LABEL_WIDTH_DOTS,
    LabelContent,
    label_lines,
)

LEFT_MARGIN = 60
LINE_SPACING = 70
FIRST_LINE_Y = 80
QR_Y = 460


def zpl_text(x: int, y: int, text: str, height: int = 60) -> str:
    """One ZPL text field."""
    return f"^CF0,{height}^FO{x},{y}^FD{text}^FS"


def render_zpl(content: LabelContent) -> bytes:
    """ZPL program for a 4x6 inch label at 203 DPI."""
    parts = ["^XA", f"^PW{LABEL_WIDTH_DOTS}", f"^LL{LABEL_HEIGHT_DOTS}"]
    for index, line in enumerate(label_lines(content)):
        parts.append(zpl_text(LEFT_MARGIN, FIRST_LINE_Y + index * LINE_SPACING, line))
    parts.append(f"^FO{LEFT_MARGIN},{QR_Y}^BQN,2,8^FDQA,{content.carton_code}^FS")
    parts.append(zpl_text(LEFT_MARGIN, QR_Y + 380, content.carton_code, height=50))
    if content.is_partial:
        parts.append(zpl_text(LEFT_MARGIN, QR_Y + 480, "PARTIAL", height=120))
    parts.append("^XZ")
    return "".join(parts).encode("ascii", errors="replace")
