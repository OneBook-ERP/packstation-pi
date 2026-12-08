from PySide6.QtGui import QFont

GREEN = "#1e9e55"
RED = "#d64545"
AMBER = "#e0a21b"
BLUE = "#2b6cb0"
GREY = "#2d3138"
CLOSED = "#1f8a8a"
SCALE_FAULT = "#5a3d42"
ICON_OK = "#ffffff"
ICON_FAULT = "#ff3b3b"
ICON_FAULT_FILL = "#1a1d21"

TOUCH_HEIGHT = 56
BAR_BUTTON_HEIGHT = 44
WIDE_BREAKPOINT = 900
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
        "QLabel[slot=\"accepted\"]{background:white;color:#1a1d21;border-radius:8px;}"
        "QLabel[slot=\"waiting\"]{border:2px solid white;border-radius:8px;}"
        "QLabel[slot=\"later\"]{background:rgba(0,0,0,60);color:rgba(255,255,255,140);"
        "border-radius:8px;}"
        "QLabel[row=\"waiting\"]{background:rgba(255,255,255,45);border-radius:6px;}"
        "QLabel[row=\"later\"]{color:rgba(255,255,255,140);}"
        "QWidget#packetPanel{background:rgba(0,0,0,60);border-radius:10px;}"
        "QWidget#topBar{background:rgba(0,0,0,70);border-radius:8px;}"
        "QPushButton#barButton{background:rgba(255,255,255,40);color:white;"
        "border:1px solid rgba(255,255,255,160);}"
        "QPushButton#barButton:disabled{color:rgba(255,255,255,130);}"
        "QFrame#overlay{background:rgba(15,17,20,235);}"
        "QFrame#overlay QPushButton#cancel{background:#4a5059;color:white;}"
        "QPushButton#barButton QLabel#hint{color:rgba(255,255,255,190);}"
        "QPushButton#barButton:disabled QLabel{color:rgba(255,255,255,150);}"
        "QScrollArea#itemList, QWidget#itemColumn{background:transparent;border:none;}"
        "QPushButton#itemChoice{background:rgba(255,255,255,28);border:1px solid"
        " rgba(255,255,255,120);border-radius:10px;}"
        "QPushButton#itemChoice[active=\"yes\"]{background:rgba(255,255,255,70);"
        "border:3px solid white;}"
        "QPushButton#itemChoice:pressed{background:rgba(255,255,255,110);}"
        "QScrollBar:vertical{width:28px;background:rgba(255,255,255,30);border-radius:8px;}"
        "QScrollBar::handle:vertical{background:white;min-height:48px;border-radius:8px;}"
        "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical{height:0;}"
    )
