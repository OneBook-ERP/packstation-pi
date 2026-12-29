"""Painted device status icons for the top bar; no icon font or image files needed."""

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from packstation.ui import theme

ICON_SIZE = (44, 34)


class DeviceIcon(QWidget):
    """A scale or printer drawn in white, or in the fault colour on a dark pill; tap for Devices."""

    clicked = Signal()

    def __init__(self, kind: str):
        super().__init__()
        self.kind = kind
        self.is_fault = False
        self.badge = 0  # labels waiting, on the printer icon
        self.setFixedSize(*ICON_SIZE)
        self.setAccessibleName(kind)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def colour(self) -> str:
        return theme.ICON_FAULT if self.is_fault else theme.ICON_OK

    def set_fault(self, is_fault: bool) -> None:
        if is_fault != self.is_fault:
            self.is_fault = is_fault
            self.update()

    def set_badge(self, count: int) -> None:
        if count != self.badge:
            self.badge = count
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        colour = QColor(self.colour())
        if self.is_fault:
            painter.setPen(QPen(colour, 2))
            painter.setBrush(QColor(theme.ICON_FAULT_FILL))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 8, 8)
        pen = QPen(colour, 2.2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        width, height = self.width(), self.height()
        if self.kind == "scale":
            self._paint_scale(painter, colour, width, height)
        else:
            self._paint_printer(painter, colour, width, height)
        if self.badge:
            self._paint_badge(painter, width)
        painter.end()

    def _paint_badge(self, painter: QPainter, width: float) -> None:
        circle = QRectF(width - 20, 0, 20, 20)
        painter.setPen(QPen(QColor("white"), 1.5))
        painter.setBrush(QColor("#e0262f"))
        painter.drawEllipse(circle)
        font = theme.font(9, bold=True)
        painter.setFont(font)
        painter.drawText(circle, Qt.AlignmentFlag.AlignCenter, str(min(self.badge, 99)))

    @staticmethod
    def _paint_scale(painter: QPainter, colour: QColor, width: float, height: float) -> None:
        middle = width / 2
        painter.drawLine(QPointF(middle - 12, 9), QPointF(middle + 12, 9))
        painter.drawLine(QPointF(middle, 9), QPointF(middle, 15))
        base = QPolygonF([
            QPointF(middle - 10, 15), QPointF(middle + 10, 15),
            QPointF(middle + 13, height - 7), QPointF(middle - 13, height - 7),
        ])
        painter.drawPolygon(base)
        painter.setBrush(colour)
        painter.drawRect(QRectF(middle - 4, 19, 8, 4))

    @staticmethod
    def _paint_printer(painter: QPainter, colour: QColor, width: float, height: float) -> None:
        middle = width / 2
        painter.drawRect(QRectF(middle - 8, 5, 16, 8))
        painter.drawRoundedRect(QRectF(middle - 15, 13, 30, 12), 3, 3)
        painter.drawRect(QRectF(middle - 9, 21, 18, height - 26))
        painter.setBrush(colour)
        painter.drawEllipse(QPointF(middle + 10, 17), 1.5, 1.5)
