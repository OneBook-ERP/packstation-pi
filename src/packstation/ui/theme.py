from PySide6.QtGui import QFont

GREEN = "#1e9e55"
RED = "#d64545"
AMBER = "#e0a21b"
BLUE = "#2b6cb0"
GREY = "#2d3138"
CLOSED = "#1f8a8a"
SCALE_FAULT = "#5a3d42"

TOUCH_HEIGHT = 56
FONT_FAMILIES = ["Liberation Sans", "DejaVu Sans", "Helvetica Neue", "Arial"]
FONT_SCALE = 1.0


def font(size: int, bold: bool = False) -> QFont:
    """Station font from an explicit family list, scaled by FONT_SCALE."""
    result = QFont()
    result.setFamilies(FONT_FAMILIES)
    result.setPointSizeF(size * FONT_SCALE)
    result.setBold(bold)
    return result


def stylesheet(background: str) -> str:
    """Return the window stylesheet for a background colour."""
    return (
        f"OperatorWindow{{background:{background};}}"
        "QLabel{background:transparent;color:white;}"
        "QPushButton{background:#ffffff;color:#1a1d21;border-radius:10px;padding:0 12px;}"
        "QPushButton:disabled{background:rgba(0,0,0,70);color:rgba(255,255,255,130);}"
        "QProgressBar{background:rgba(0,0,0,90);border-radius:10px;}"
        "QProgressBar::chunk{background:white;border-radius:10px;}"
        "QFrame#overlay{background:rgba(15,17,20,235);}"
        "QFrame#overlay QPushButton#cancel{background:#4a5059;color:white;}"
    )
