"""The header's icon buttons, and the Close shift screens."""

from PySide6.QtCore import QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QWidget,
)

from packstation.ui import theme
from packstation.ui.packets import FitLabel
from packstation.ui.tick import TickMark
from packstation.ui.widgets import Overlay, make_button, make_label
from packstation.units import format_weight

COUNT_MS = 1200
# Loose count is switched off on the floor for now; True brings it back here and in the drawer.
SHOW_LOOSE_COUNT = False


def _count(number: int, word: str, plural: str) -> str:
    return f"{number} {word if number == 1 else plural}"


def boxes_text(number: int) -> str:
    return _count(number, "box", "boxes")


def shift_text(shift: dict) -> str:
    """The header line; an ended shift asks to be closed."""
    lead = f"Close {shift['name']} shift" if shift.get("overdue") else shift["name"]
    return f"{lead} \u00b7 {boxes_text(shift['boxes'])}"


def totals_text(shift: dict) -> str:
    return f"{_count(shift['packs'], 'pack', 'packs')} \u00b7 {format_weight(shift['grams'])}"


def left_over_text(shift: dict) -> str:
    parts = []
    if shift.get("queued"):
        parts.append(f"{_count(shift['queued'], 'label', 'labels')} waiting")
    if shift.get("open_packs"):
        parts.append(f"1 open box ({_count(shift['open_packs'], 'pack', 'packs')}) carries over")
    return " \u00b7 ".join(parts)


class BarIcon(QPushButton):
    """A header button drawn as an icon, so it takes little room."""

    def __init__(self, width: int):
        super().__init__()
        self.setObjectName("barButton")
        self.setFixedSize(width, theme.BAR_BUTTON_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def paintEvent(self, _event) -> None:
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = ""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, self)
        colour = QColor(theme.BAR_ENABLED_TEXT if self.isEnabled() else "#ffffff")
        if not self.isEnabled():
            colour.setAlpha(125)
        painter.setPen(QPen(colour, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                            Qt.PenJoinStyle.RoundJoin))
        self.paint_icon(painter, colour)
        painter.end()


class RefreshButton(BarIcon):
    """A circular arrow. text() still says what it is doing, for screen readers."""

    def __init__(self):
        super().__init__(56)
        self.setText("Refresh")
        self.setAccessibleName("refresh")

    def paint_icon(self, painter: QPainter, colour: QColor) -> None:
        cx, cy, radius = self.width() / 2, self.height() / 2, 10.0
        painter.drawArc(QRectF(cx - radius, cy - radius, 2 * radius, 2 * radius), 60 * 16, 280 * 16)
        tip = QPointF(cx + radius * 0.5, cy - radius * 0.87)
        painter.setBrush(colour)
        painter.drawPolygon(QPolygonF([tip + QPointF(5, 3), tip + QPointF(-3, 5),
                                       tip + QPointF(-1, -5)]))


class LogoutButton(BarIcon):
    """A door with an arrow out of it, over the name of who is logged in."""

    def __init__(self):
        super().__init__(90)
        self.setAccessibleName("log out")
        self.name_text = self.hint_text = ""

    def set_item(self, name: str, hint: str) -> None:
        self.name_text, self.hint_text = name, hint
        self.update()

    def paint_icon(self, painter: QPainter, colour: QColor) -> None:
        cx = self.width() / 2
        painter.drawPolyline(QPolygonF([QPointF(cx - 2, 6), QPointF(cx - 10, 6),
                                        QPointF(cx - 10, 24), QPointF(cx - 2, 24)]))
        painter.drawLine(QPointF(cx - 3, 15), QPointF(cx + 11, 15))
        painter.drawPolyline(QPolygonF([QPointF(cx + 6, 10), QPointF(cx + 11, 15),
                                        QPointF(cx + 6, 20)]))
        is_asking = self.hint_text.startswith("Tap again")
        painter.setFont(theme.font(9, bold=True))
        below = QRectF(3, 26, self.width() - 6, self.height() - 27)
        text = "Tap again" if is_asking else painter.fontMetrics().elidedText(
            self.name_text, Qt.TextElideMode.ElideRight, int(below.width()))
        painter.drawText(below, Qt.AlignmentFlag.AlignCenter, text)


class ShiftOverlay(Overlay):
    """"Close Day shift?", then the shift's summary with a counting total."""

    def __init__(self, parent: QWidget, close, count_loose, done):
        super().__init__(parent)
        self.summary: dict | None = None
        self.layout_.setContentsMargins(24, 12, 24, 12)
        self.title_label = FitLabel(26, bold=True)
        self.tick = TickMark()
        self.count_label = FitLabel(54, bold=True)
        self.detail_label = make_label(17)
        self.back_button = make_button("Back", 18)
        self.back_button.setObjectName("cancel")
        self.loose_button = make_button("Count loose", 18)
        self.close_button = make_button("Close shift", 18)
        self.done_button = make_button("Log in", 20)
        self.back_button.clicked.connect(self.hide)
        self.loose_button.clicked.connect(lambda: (self.hide(), count_loose()))
        self.close_button.clicked.connect(lambda: (self.hide(), close()))
        self.done_button.clicked.connect(done)
        buttons = QHBoxLayout()
        buttons.setSpacing(12)
        for button in (self.back_button, self.loose_button, self.close_button, self.done_button):
            buttons.addWidget(button)
        self.layout_.addWidget(self.title_label)
        self.layout_.addWidget(self.tick, 1)
        self.layout_.addWidget(self.count_label)
        self.layout_.addWidget(self.detail_label)
        self.layout_.addLayout(buttons)
        self._counting = QVariantAnimation(self)
        self._counting.setDuration(COUNT_MS)
        self._counting.valueChanged.connect(
            lambda value: self.count_label.setText(boxes_text(int(value))))

    @property
    def title_text(self) -> str:
        return self.title_label.text()

    @property
    def detail_text(self) -> str:
        return self.detail_label.text()

    def ask(self, shift: dict) -> None:
        self.summary = None
        self._show(f"Close {shift['name']} shift?", is_summary=False)
        self.count_label.setText(boxes_text(shift["boxes"]))
        self.detail_label.setText("\n".join(filter(None, [
            f"{boxes_text(shift['boxes'])} \u00b7 {totals_text(shift)}",
            left_over_text(shift),
            "Loose packs or pieces left? Count them first." if SHOW_LOOSE_COUNT else ""])))

    def show_summary(self, summary: dict, needs_login: bool, reduce_motion: bool) -> None:
        self.done_button.setText("Log in" if needs_login else "OK")
        if summary == self.summary and self.isVisible():
            return
        self.summary = summary
        self._show(f"{summary['name']} shift closed", is_summary=True)
        numbers = f"Boxes {summary['first_box']:03d} to {summary['last_box']:03d}"
        self.detail_label.setText("\n".join(filter(None, [
            f"{totals_text(summary)} \u00b7 {numbers}", left_over_text(summary)])))
        self._counting.stop()
        if reduce_motion:
            self.count_label.setText(boxes_text(summary["boxes"]))
            return
        self._counting.setStartValue(0)
        self._counting.setEndValue(summary["boxes"])
        self._counting.start()

    def finish_count(self) -> None:
        """Jump to the total (a tap, or a test)."""
        if self.summary is not None:
            self._counting.stop()
            self.count_label.setText(boxes_text(self.summary["boxes"]))

    def _show(self, title: str, is_summary: bool) -> None:
        self.title_label.setText(title)
        for button in (self.back_button, self.close_button):
            button.setVisible(not is_summary)
        self.loose_button.setVisible(SHOW_LOOSE_COUNT and not is_summary)
        self.done_button.setVisible(is_summary)
        self.tick.setVisible(is_summary)
        self.show()
        self.raise_()
