"""Touch widgets shared by the operator screen and its dialogs."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from packstation.ui import theme


class TapLabel(QLabel):
    """A label that reports a tap (for text the operator can dismiss)."""

    tapped = Signal()

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        self.tapped.emit()


def make_label(size: int, bold: bool = False, kind: type[QLabel] = QLabel) -> QLabel:
    """Centred label with the station font."""
    label = kind()
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setFont(theme.font(size, bold))
    label.setWordWrap(True)
    policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    policy.setHeightForWidth(True)
    label.setSizePolicy(policy)
    return label


def make_button(text: str, size: int = 16) -> QPushButton:
    """Touch-sized button."""
    button = FitButton(text, size)
    button.setMinimumHeight(theme.TOUCH_HEIGHT)
    return button


class FitButton(QPushButton):
    """Button that shrinks its font so the text is never clipped and never widens the layout."""

    def __init__(self, text: str, size: int):
        super().__init__(text)
        self._size = size
        self.setFont(theme.font(size, bold=True))
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_font()

    def _fit_font(self) -> None:
        size = self._size
        while size > 8:
            font = theme.font(size, bold=True)
            if QFontMetrics(font).horizontalAdvance(self.text()) <= self.width() - 24:
                break
            size -= 1
        self.setFont(font)


class Overlay(QFrame):
    """Full-window panel that blocks the screen beneath it."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("overlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.layout_ = QVBoxLayout(self)
        self.layout_.setContentsMargins(40, 30, 40, 30)
        self.hide()
