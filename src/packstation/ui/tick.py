"""A tick that draws itself: the pack is counted, take it off the scale."""

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

DRAW_MS = 450
CIRCLE_SHARE = 0.6  # the circle is drawn first, the tick in the rest of the time


class TickMark(QWidget):
    """A ring with a tick inside, drawn once each time it is shown."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.progress = 1.0
        self._animation = QVariantAnimation(self)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setDuration(DRAW_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._on_value)

    def showEvent(self, event) -> None:
        self.progress = 0.0
        self._animation.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._animation.stop()
        super().hideEvent(event)

    def _on_value(self, value: float) -> None:
        self.progress = value
        self.update()

    def paintEvent(self, event) -> None:
        side = min(self.width(), self.height()) * 0.9
        if side <= 0:
            return
        box = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        pen = QPen(QColor("white"), side * 0.09, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                   Qt.PenJoinStyle.RoundJoin)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(pen)
        ring = box.adjusted(side * 0.06, side * 0.06, -side * 0.06, -side * 0.06)
        turned = min(self.progress / CIRCLE_SHARE, 1.0)
        painter.drawArc(ring, 90 * 16, round(-360 * 16 * turned))
        drawn = max(self.progress - CIRCLE_SHARE, 0.0) / (1 - CIRCLE_SHARE)
        if drawn <= 0:
            return
        start, corner, end = (QPointF(box.x() + side * x, box.y() + side * y)
                              for x, y in ((0.29, 0.52), (0.44, 0.67), (0.72, 0.37)))
        short = min(drawn / 0.4, 1.0)  # the short stroke, then the long one
        path = QPainterPath(start)
        path.lineTo(start + (corner - start) * short)
        if drawn > 0.4:
            path.lineTo(corner + (end - corner) * ((drawn - 0.4) / 0.6))
        painter.drawPath(path)
