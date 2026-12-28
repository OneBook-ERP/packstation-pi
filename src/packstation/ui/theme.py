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
OVERLAY = "#0f1114"  # opaque: nothing of the operator screen shows through a dialog

# Top bar buttons: enabled = solid white with dark text (contrast about 16:1); disabled = no fill,
# dashed outline and dim text, so the two never look alike on any background colour.
BAR_ENABLED_BACKGROUND = "#ffffff"
BAR_ENABLED_TEXT = "#1a1d21"
BAR_ENABLED_HINT = "#3b414a"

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
        f"QPushButton#barButton{{background:{BAR_ENABLED_BACKGROUND};color:{BAR_ENABLED_TEXT};"
        "border:none;}"
        "QPushButton#barButton:disabled{background:rgba(0,0,0,40);color:rgba(255,255,255,120);"
        "border:1px dashed rgba(255,255,255,90);}"
        f"QFrame#overlay{{background:{OVERLAY};}}"
        "QFrame#sidePanel{background:rgba(0,0,0,120);}"
        "QFrame#drawer{background:#23272e;}"
        "QFrame#drawer QPushButton#cancel{background:#4a5059;color:white;}"
        "QPushButton#panelTab{background:rgba(0,0,0,90);color:white;padding:0;border-radius:8px;}"
        "QFrame#overlay QPushButton#cancel{background:#4a5059;color:white;}"
        f"QPushButton#barButton QLabel{{color:{BAR_ENABLED_TEXT};}}"
        f"QPushButton#barButton QLabel#hint{{color:{BAR_ENABLED_HINT};}}"
        "QPushButton#barButton QLabel:disabled, QPushButton#barButton QLabel#hint:disabled"
        "{color:rgba(255,255,255,125);}"
        "QFrame#deviceRow{background:rgba(255,255,255,22);border:1px solid rgba(255,255,255,70);"
        "border-radius:10px;}"
        "QPushButton#kindChoice:checked, QPushButton#portChoice:checked{background:#ffffff;"
        "color:#1a1d21;border:3px solid #6ee7a0;}"
        "QPushButton#kindChoice:!checked{background:rgba(255,255,255,40);color:white;"
        "border:1px solid rgba(255,255,255,140);}"
        "QPushButton#portChoice{background:rgba(255,255,255,28);color:white;text-align:left;"
        "padding:0 14px;border:1px solid rgba(255,255,255,120);border-radius:10px;}"
        "QScrollArea#itemList, QWidget#itemColumn{background:transparent;border:none;}"
        "QPushButton#itemChoice{background:rgba(255,255,255,28);border:1px solid"
        " rgba(255,255,255,120);border-radius:10px;}"
        "QPushButton#itemChoice[active=\"yes\"]{background:rgba(255,255,255,70);"
        "border:3px solid white;}"
        "QPushButton#itemChoice:pressed{background:rgba(255,255,255,110);}"
        "QPushButton#operatorTile{background:rgba(255,255,255,28);border:1px solid"
        " rgba(255,255,255,120);border-radius:10px;text-align:left;}"
        "QPushButton#operatorTile:checked{background:rgba(255,255,255,70);border:3px solid #6ee7a0;}"
        "QPushButton#operatorTile:pressed{background:rgba(255,255,255,110);}"
        f"QPushButton#keyOk{{background:{GREEN};color:white;}}"
        "QPushButton#keyOk:disabled, QPushButton#keyAction:disabled{background:rgba(255,255,255,30);"
        "color:rgba(255,255,255,110);}"
        "QPushButton#keyAction{background:#4a5059;color:white;}"
        "QScrollBar:vertical{width:28px;background:rgba(255,255,255,30);border-radius:8px;}"
        "QScrollBar::handle:vertical{background:white;min-height:48px;border-radius:8px;}"
        "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical{height:0;}"
    )
