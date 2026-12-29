"""The live weight: digits as large as the space allows, with a small unit beside them."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import QLabel, QSizePolicy

from packstation.ui import theme

UNIT_SHARE = 0.34  # unit size against the digits
GAP_SHARE = 0.08  # space between them, against the digit size
LARGEST, SMALLEST = 400, 20


class WeightLabel(QLabel):
    """text() stays "4.520 kg"; only the drawing differs, so the digits get most of the width."""

    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # The size comes from the layout, never from the text: a font fitted to the label must not
        # make the label ask for more room.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setFont(theme.font(60, bold=True))

    def setText(self, text: str) -> None:
        if text != self.text():
            super().setText(text)
            self._fit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 90)

    def sizeHint(self) -> QSize:
        return QSize(0, 90)

    def heightForWidth(self, width: int) -> int:
        return -1  # QLabel would answer from the text; any height will do, the font follows it

    def _parts(self) -> tuple[str, str]:
        number, _space, unit = self.text().partition(" ")
        return number, unit

    def _measure(self, size: float) -> tuple[int, int]:
        """Width of the reading at a digit size, and its height down to the unit's descender."""
        number, unit = self._parts()
        digits = QFontMetrics(theme.font(size, bold=True))
        small = QFontMetrics(theme.font(size * UNIT_SHARE, bold=True))
        width = digits.horizontalAdvance(number) + small.horizontalAdvance(unit)
        rise = max(digits.capHeight(), -digits.tightBoundingRect(number).top())  # 0, 2 overshoot
        return width + int(size * GAP_SHARE), rise + small.descent()

    def drawn_size(self) -> tuple[int, int]:
        return self._measure(self.font().pointSizeF() / theme.FONT_SCALE)

    def _fit(self) -> None:
        room = self.contentsRect()
        low, high = SMALLEST, LARGEST
        while low < high:
            middle = (low + high + 1) // 2
            width, height = self._measure(middle)
            if width <= room.width() and height <= room.height():
                low = middle
            else:
                high = middle - 1
        self.setFont(theme.font(low, bold=True))

    def paintEvent(self, event) -> None:
        number, unit = self._parts()
        size = self.font().pointSizeF() / theme.FONT_SCALE
        width, height = self._measure(size)
        room = self.contentsRect()
        left = room.x() + (room.width() - width) // 2
        descent = QFontMetrics(theme.font(size * UNIT_SHARE, bold=True)).descent()
        baseline = room.y() + (room.height() + height) // 2 - descent
        painter = QPainter(self)
        painter.setPen(QColor("white"))
        painter.setFont(self.font())
        painter.drawText(left, baseline, number)
        advance = QFontMetrics(self.font()).horizontalAdvance(number) + int(size * GAP_SHARE)
        painter.setFont(theme.font(size * UNIT_SHARE, bold=True))
        painter.drawText(left + advance, baseline, unit)
