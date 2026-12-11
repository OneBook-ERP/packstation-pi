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


def make_button(text: str, size: int = 16, two_lines: bool = False) -> QPushButton:
    """Touch-sized button; two_lines lets a "Name (note)" text break before the note."""
    button = FitButton(text, size, two_lines)
    button.setMinimumHeight(theme.TOUCH_HEIGHT)
    return button


class FitButton(QPushButton):
    """Button that shrinks its font so the text is never clipped and never widens the layout.

    With two_lines, a text such as "Close early (supervisor)" may be shown on two lines (broken
    before the bracket) when that gives a larger font than one line; text() stays the one-line
    text either way.
    """

    def __init__(self, text: str, size: int, two_lines: bool = False):
        super().__init__(text)
        self._text = text
        self._size = size
        self._two_lines = two_lines
        self.setFont(theme.font(size, bold=True))
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def text(self) -> str:
        return self._text

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_font()

    def setText(self, text: str) -> None:
        """A new text is fitted at once (only when it changes: states arrive ten times a second)."""
        if text != self._text:
            self._text = text
            super().setText(text)
            self._fit_font()

    def _fit_font(self) -> None:
        shown, size = self._text, self._fitting_size([self._text])
        broken = self._broken_text()
        if broken is not None:
            broken_size = self._fitting_size(broken.split("\n"))
            if broken_size > size:
                shown, size = broken, broken_size
        if super().text() != shown:
            super().setText(shown)
        self.setFont(theme.font(size, bold=True))

    def _broken_text(self) -> str | None:
        if not self._two_lines or " (" not in self._text:
            return None
        head, _space, tail = self._text.rpartition(" (")
        return f"{head}\n({tail}"

    def _fitting_size(self, lines: list[str]) -> int:
        """The largest size (down to 8) at which every line fits the width and the lines the
        height."""
        height = max(self.height(), theme.TOUCH_HEIGHT) - 8
        size = self._size
        while size > 8:
            metrics = QFontMetrics(theme.font(size, bold=True))
            wide = max(metrics.horizontalAdvance(line) for line in lines)
            if wide <= self.width() - 24 and metrics.lineSpacing() * len(lines) <= height:
                break
            size -= 1
        return size


class Overlay(QFrame):
    """Full-window panel that blocks the screen beneath it."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("overlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.layout_ = QVBoxLayout(self)
        self.layout_.setContentsMargins(40, 30, 40, 30)
        self.hide()
