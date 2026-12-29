"""A looping picture for the box step: the packs go in, the box closes and goes on the scale."""

from PySide6.QtCore import QAbstractAnimation, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

LOOP_MS = 2600
PACKS = 3
PACKING, CLOSING, MOVING = 0.45, 0.65, 0.9  # where each part of the loop ends
STILL = 0.95  # the picture without motion: the closed box on the scale

CARDBOARD = QColor("#c79a63")
CARDBOARD_DARK = QColor("#8a6236")
INSIDE = QColor("#5c3f20")
TAPE = QColor("#e8d5ac")
PACK = QColor("#f1f3f5")
SCALE = QColor("#8b939c")
SCALE_PAN = QColor("#cfd4da")


def _part(value: float, start: float, end: float) -> float:
    return min(max((value - start) / (end - start), 0.0), 1.0)


class BoxPacking(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.progress = STILL
        self.reduce_motion = False
        self._animation = QVariantAnimation(self)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setDuration(LOOP_MS)
        self._animation.setLoopCount(-1)
        self._animation.valueChanged.connect(self._on_value)

    @property
    def is_running(self) -> bool:
        return self._animation.state() == QAbstractAnimation.State.Running

    @property
    def loop_count(self) -> int:
        return self._animation.loopCount()

    def showEvent(self, event) -> None:
        if self.reduce_motion:
            self.progress = STILL
        else:
            self._animation.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._animation.stop()
        super().hideEvent(event)

    def _on_value(self, value: float) -> None:
        self.progress = value
        self.update()

    def paintEvent(self, event) -> None:
        unit = min(self.width() / 420, self.height() / 260)
        if unit <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate((self.width() - 420 * unit) / 2, (self.height() - 260 * unit) / 2)
        painter.scale(unit, unit)
        painter.setPen(Qt.PenStyle.NoPen)
        self._paint_scale(painter)
        # The box is packed on the left, then carried over to the scale on the right.
        move = _part(self.progress, CLOSING, MOVING)
        lift = 40 * (1 - (2 * move - 1) ** 2)
        left = 30 + 210 * move
        top = 140 - lift + 2 * move
        self._paint_box(painter, left, top)

    def _paint_scale(self, painter: QPainter) -> None:
        painter.setBrush(SCALE_PAN)
        painter.drawRoundedRect(QRectF(235, 236, 160, 10), 4, 4)
        painter.setBrush(SCALE)
        painter.drawRoundedRect(QRectF(255, 246, 120, 14), 5, 5)

    def _paint_box(self, painter: QPainter, left: float, top: float) -> None:
        width, height = 150.0, 94.0
        closing = _part(self.progress, PACKING, CLOSING)
        if closing < 1:
            painter.setBrush(INSIDE)
            painter.drawRect(QRectF(left, top - 12, width, 16))
        for index in range(PACKS):  # each pack drops in, one after the other
            fallen = _part(self.progress, index * PACKING / PACKS, (index + 1) * PACKING / PACKS)
            if 0 < fallen < 1:
                painter.setBrush(PACK)
                x = left + 16 + index * 44
                painter.drawRoundedRect(QRectF(x, top - 120 + 118 * fallen, 34, 42), 5, 5)
        painter.setBrush(CARDBOARD)
        painter.drawRect(QRectF(left, top, width, height))
        painter.setPen(QPen(CARDBOARD_DARK, 2))
        for side, inward in ((left, 1), (left + width, -1)):
            # A flap stands open and outward, then folds down over the box.
            tip = QPointF(side + inward * (-32 + 107 * closing), top - 34 * (1 - closing))
            flap = QPolygonF([QPointF(side, top), tip, tip + QPointF(0, -10), QPointF(side, top - 10)])
            painter.drawPolygon(flap)
        painter.setPen(Qt.PenStyle.NoPen)
        if closing >= 1:
            painter.setBrush(TAPE)
            painter.drawRect(QRectF(left + width / 2 - 11, top - 10, 22, 34))
