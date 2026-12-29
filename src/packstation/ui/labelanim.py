"""Close, print and label animation: an in-window overlay driven by the label job in the state.

The picture is drawn with QPainter from pixmaps and shapes built once per job and size, so a
frame only moves cached pieces. Movement comes from one QVariantAnimation per stage; with
reduce motion every stage is a still picture. If an animation draws fewer than 25 frames a
second, the canvas switches to a light animation (a few steps instead of every frame).
"""

import hashlib
import logging
import time

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget

from packstation.ui import theme
from packstation.ui.labelflow import (
    CLOSING,
    FAILED,
    PRINTED,
    PRINTING,
    FrameMeter,
    LabelSequence,
    MotionMode,
    preview_lines,
    stage_detail,
    stage_title,
)
from packstation.ui.packets import FitLabel
from packstation.ui.widgets import Overlay, make_button, make_label

LOGGER = logging.getLogger(__name__)

DURATION_MS = {CLOSING: 1100, PRINTING: 1000, PRINTED: 450}
LIGHT_STEPS = 5
BLINK_MS = 450
PRINTING_OUT = 0.92  # how far the label is out while the printer works
FAILED_OUT = 0.6

CARDBOARD = QColor("#b98a52")
CARDBOARD_DARK = QColor("#8a6236")
CARDBOARD_INSIDE = QColor("#5c3f20")
TAPE = QColor("#d9c39a")
PACK = QColor("#f1f3f5")
PACK_EDGE = QColor("#9aa3ad")
PRINTER_BODY = QColor("#3d444d")
PRINTER_TOP = QColor("#4e5762")
SLOT = QColor("#0b0c0e")
PAPER = QColor("#fbfaf5")
INK = QColor("#1a1d21")
INK_SOFT = QColor("#4a5059")
LED_ON = QColor("#46e38b")
LED_OFF = QColor("#245a3c")
LED_FAULT = QColor("#ff4d4d")
BADGE_OK = QColor("#1e9e55")


def ease_out(value: float) -> float:
    value = min(max(value, 0.0), 1.0)
    return 1 - (1 - value) ** 3


def part(value: float, start: float, end: float) -> float:
    """Progress of one part of an animation that runs from start to end of the whole."""
    return min(max((value - start) / (end - start), 0.0), 1.0)


class LabelCanvas(QWidget):
    """The picture of a stage: a carton closing, or the label card sliding out of the printer."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(120)
        self.stage: str | None = None
        self.progress = 1.0
        self.motion = MotionMode()
        self._running_light = False
        self._job_id: str | None = None
        self.reduce_motion = False
        self.last_fps: float | None = None
        self.card_lines: tuple[str, ...] = ()
        self._job_key: tuple | None = None
        self._drawn_lines: list[tuple[str, int]] = []
        self._card_fits = True
        self._led_on = True
        self._meter = FrameMeter()
        self._animation = QVariantAnimation(self)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setEasingCurve(QEasingCurve.Type.Linear)
        self._animation.valueChanged.connect(self._on_value)
        self._animation.finished.connect(self._on_finished)
        self._blink = QTimer(self)
        self._blink.setInterval(BLINK_MS)
        self._blink.timeout.connect(self._toggle_led)
        self._background = QColor(theme.OVERLAY)
        self._scene_size = None
        self._card: QPixmap | None = None
        self._printer: QPixmap | None = None
        self._rect = QRectF()  # reused for every moving shape
        self._pen_none = QPen(Qt.PenStyle.NoPen)
        self._pen_edge = QPen(CARDBOARD_DARK, 2)
        self._pen_pack = QPen(PACK_EDGE, 1.5)
        self._pen_check = QPen(QColor("white"), 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                               Qt.PenJoinStyle.RoundJoin)
        self._brushes = {colour.name(): QBrush(colour) for colour in (
            CARDBOARD, CARDBOARD_INSIDE, TAPE, PACK, LED_ON, LED_OFF, LED_FAULT, BADGE_OK,
        )}
        self._check = QPainterPath()

    # --- state -----------------------------------------------------------------------------

    @property
    def is_animating(self) -> bool:
        return self._animation.state() == QVariantAnimation.State.Running

    def show_stage(self, stage: str, job: dict) -> None:
        """Draw a stage of a job; a new stage starts its animation from the beginning."""
        key = tuple(job.get(name) for name in (
            "id", "code", "item_name", "pack_count", "qty", "total_weight_g", "closed_at",
            "is_partial"))
        if key != self._job_key:
            self._job_key = key
            self.card_lines = preview_lines(job)
            self._card = None
            self.update()
        if stage == self.stage and job.get("id") == self._job_id:
            return
        self.stage = stage
        self._job_id = job.get("id")  # a new job in the same stage plays it again
        self._animation.stop()
        self._blink.stop()
        self._led_on = True
        if self.reduce_motion or stage == FAILED:
            self.progress = 1.0
        else:
            self.progress = 0.0
            self._animation.setDuration(DURATION_MS[stage])
            self._running_light = self.motion.start_animation()
            self._meter.begin(time.monotonic())
            self._animation.start()
        self._update_blink()
        self.update()

    def stop(self) -> None:
        self._animation.stop()
        self._blink.stop()
        self._meter.finish(time.monotonic())  # an interrupted animation is not judged
        self.stage = None
        self._job_id = None

    @property
    def is_light(self) -> bool:
        return self.motion.is_light

    def note_frame_rate(self, fps: float | None) -> None:
        """Measured frames per second of an animation; too few switches to the light animation."""
        self.last_fps = fps
        if fps is None:
            return
        LOGGER.info("Label animation: %.1f frames per second%s", fps,
                    " (light)" if self._running_light else "")
        was_light = self.motion.is_light
        self.motion.record(fps)
        if self.motion.is_light and not was_light:
            LOGGER.warning("Label animation too slow (%.1f fps): using the light animation", fps)
        elif was_light and not self.motion.is_light:
            LOGGER.info("Label animation fast again (%.1f fps): back to the full animation", fps)

    def _on_value(self, value: float) -> None:
        if self._running_light:
            value = round(value * LIGHT_STEPS) / LIGHT_STEPS
            if value == self.progress:
                return
        self.progress = value
        self.update()

    def _on_finished(self) -> None:
        self.progress = 1.0
        self.note_frame_rate(self._meter.finish(time.monotonic()))
        self._update_blink()
        self.update()

    def _update_blink(self) -> None:
        waiting = self.stage == PRINTING and not self.is_animating and not self.reduce_motion
        if waiting and not self._blink.isActive():
            self._blink.start()
        elif not waiting:
            self._blink.stop()

    def _toggle_led(self) -> None:
        self._led_on = not self._led_on
        if self._card is None:
            return
        self.update(self._led_rect.toAlignedRect().adjusted(-2, -2, 2, 2))

    # --- layout (once per size and job) ------------------------------------------------------

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._card = None

    def _ensure_scene(self) -> None:
        if self._card is not None and self._scene_size == self.size():
            return
        self._scene_size = self.size()
        width, height = self.width(), self.height()
        printer_height = max(36.0, height * 0.24)
        card_height = height - printer_height - 8
        card_width = min(card_height * 1.5, width * 0.66)
        self._card_rect = QRectF((width - card_width) / 2, 0, card_width, card_height)
        printer_width = card_width + 56
        self._printer_rect = QRectF((width - printer_width) / 2, 0, printer_width, printer_height)
        self._slot_y = printer_height - 12
        self._clip = QRectF(0, self._slot_y + 3, width, height)
        led = max(8.0, printer_height * 0.16)
        self._led_rect = QRectF(self._printer_rect.right() - 26 - led, 12, led, led)
        self._card = self._build_card(card_width, card_height)
        self._printer = self._build_printer(printer_width, printer_height, card_width)
        badge = min(card_height * 0.32, 64.0)
        self._badge_rect = QRectF(self._card_rect.right() - badge * 0.6,
                                  self._printer_rect.bottom() - badge * 0.2, badge, badge)
        self._check = QPainterPath(QPointF(-0.28, 0.02))
        self._check.lineTo(-0.06, 0.24)
        self._check.lineTo(0.3, -0.2)
        self._build_box(width, height)

    def _pixmap(self, width: float, height: float) -> QPixmap:
        ratio = self.devicePixelRatioF()
        pixmap = QPixmap(round(width * ratio), round(height * ratio))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        return pixmap

    def _build_card(self, width: float, height: float) -> QPixmap:
        pixmap = self._pixmap(width, height)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#c9c4b5"), 1.5))
        painter.setBrush(PAPER)
        painter.drawRoundedRect(QRectF(1, 1, width - 2, height - 2), 8, 8)
        pad = max(8.0, min(width, height) * 0.07)
        top = max(pad, height * (1 - PRINTING_OUT) + 6)  # all text is out while printing
        inner = height - top - pad
        code_square = min(inner, width * 0.27)
        show_code_square = width - code_square - 3 * pad >= width * 0.55
        text_width = width - 2 * pad - (code_square + pad if show_code_square else 0)
        if show_code_square:
            self._draw_code_square(painter, QRectF(width - pad - code_square,
                                                   top + (inner - code_square) / 2,
                                                   code_square, code_square))
        self._draw_card_text(painter, QRectF(pad, top, text_width, inner))
        painter.end()
        return pixmap

    def _draw_card_text(self, painter: QPainter, area: QRectF) -> None:
        """Code first and whole (shrunk to fit), then item, count, weight and time."""
        code, *rest = self.card_lines
        left, width, height = area.x(), area.width(), area.height()
        code_size, line_size = 20, 13
        while True:
            code_font = theme.font(code_size, bold=True)
            line_font = theme.font(line_size)
            code_metrics, line_metrics = QFontMetrics(code_font), QFontMetrics(line_font)
            total = code_metrics.height() + 4 + len(rest) * line_metrics.height()
            fits = code_metrics.horizontalAdvance(code) <= width and total <= height
            if fits or code_size <= 7:
                break
            code_size -= 1
            line_size = max(6, min(line_size, code_size - 3))
        spare = min(max(0.0, (height - total) / len(rest)), line_metrics.height() * 0.9)
        y = area.y() + max(0.0, height - total - spare * len(rest)) / 2
        painter.setPen(INK)
        painter.setFont(code_font)
        drawn = [(code, code_metrics.horizontalAdvance(code))]
        painter.drawText(QPointF(left, y + code_metrics.ascent()), code)
        y += code_metrics.height() + 4 + spare
        painter.setFont(line_font)
        for index, line in enumerate(rest):
            painter.setPen(INK if index == 0 else INK_SOFT)
            shown = line_metrics.elidedText(line, Qt.TextElideMode.ElideRight, int(width))
            drawn.append((shown, line_metrics.horizontalAdvance(shown)))
            painter.drawText(QPointF(left, y + line_metrics.ascent()), shown)
            y += line_metrics.height() + spare
        self._drawn_lines = drawn
        self._card_fits = fits and all(advance <= width for _text, advance in drawn)

    def _draw_code_square(self, painter: QPainter, rect: QRectF) -> None:
        """A QR-like square from the code, so each label preview looks like its own label."""
        modules = 21
        cell = rect.width() / modules
        bits = int.from_bytes(hashlib.sha256(self.card_lines[0].encode()).digest() * 2, "big")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(INK)
        finders = ((0, 0), (modules - 7, 0), (0, modules - 7))
        for row in range(modules):
            for column in range(modules):
                if any(fx <= column < fx + 7 and fy <= row < fy + 7 for fx, fy in finders):
                    continue
                if bits >> (row * modules + column) & 1:
                    painter.drawRect(QRectF(rect.x() + column * cell, rect.y() + row * cell,
                                            cell + 0.3, cell + 0.3))
        for fx, fy in finders:
            outer = QRectF(rect.x() + fx * cell, rect.y() + fy * cell, 7 * cell, 7 * cell)
            painter.setBrush(INK)
            painter.drawRect(outer)
            painter.setBrush(PAPER)
            painter.drawRect(outer.adjusted(cell, cell, -cell, -cell))
            painter.setBrush(INK)
            painter.drawRect(outer.adjusted(2 * cell, 2 * cell, -2 * cell, -2 * cell))

    def _build_printer(self, width: float, height: float, card_width: float) -> QPixmap:
        pixmap = self._pixmap(width, height)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(PRINTER_BODY)
        painter.drawRoundedRect(QRectF(0, 0, width, height), 12, 12)
        painter.setBrush(PRINTER_TOP)
        painter.drawRoundedRect(QRectF(6, 5, width - 12, height * 0.42), 8, 8)
        painter.setBrush(SLOT)
        slot_left = (width - card_width) / 2 - 6
        painter.drawRoundedRect(QRectF(slot_left, height - 15, card_width + 12, 7), 3, 3)
        painter.end()
        return pixmap

    def _build_box(self, width: float, height: float) -> None:
        box_width = min(width * 0.36, height * 1.05)
        box_height = height * 0.5
        left = (width - box_width) / 2
        top = height - box_height - 4
        self._box = QRectF(left, top, box_width, box_height)
        self._opening = box_height * 0.16
        self._pack_size = (box_width * 0.27, box_height * 0.42)
        gap = (box_width - 3 * self._pack_size[0]) / 4
        self._pack_x = [left + gap + index * (self._pack_size[0] + gap) for index in range(3)]
        self._pack_rest_y = top - self._opening * 0.6
        self._flap = QRectF(0, -self._opening, box_width / 2, self._opening)

    # --- drawing (every frame) -----------------------------------------------------------------

    def paintEvent(self, _event) -> None:
        self._meter.frame()
        painter = QPainter(self)
        painter.fillRect(self.rect(), self._background)
        if self.stage is None or not self.card_lines:
            return
        self._ensure_scene()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.stage == CLOSING:
            self._paint_box(painter, self.progress)
        else:
            self._paint_printer(painter, self.progress)

    def _paint_box(self, painter: QPainter, progress: float) -> None:
        box, rect = self._box, self._rect
        painter.setPen(self._pen_none)
        painter.setBrush(self._brushes[CARDBOARD_INSIDE.name()])
        rect.setRect(box.x(), box.y() - self._opening, box.width(), self._opening)
        painter.drawRect(rect)
        pack_width, pack_height = self._pack_size
        painter.setPen(self._pen_pack)
        painter.setBrush(self._brushes[PACK.name()])
        for index, x in enumerate(self._pack_x):
            fall = ease_out(part(progress, index * 0.12, 0.36 + index * 0.12))
            y = -pack_height + fall * (self._pack_rest_y + pack_height)
            rect.setRect(x, y, pack_width, pack_height)
            painter.drawRoundedRect(rect, 5, 5)
        painter.setPen(self._pen_edge)
        painter.setBrush(self._brushes[CARDBOARD.name()])
        painter.drawRect(box)
        closing = ease_out(part(progress, 0.55, 0.92))
        angle = -115 * (1 - closing)
        for mirror in (1, -1):
            painter.save()
            painter.translate(box.left() if mirror == 1 else box.right(), box.top())
            painter.scale(mirror, 1)
            painter.rotate(angle)
            painter.drawRect(self._flap)
            painter.restore()
        if progress >= 0.94:
            painter.setPen(self._pen_none)
            painter.setBrush(self._brushes[TAPE.name()])
            tape = box.width() * 0.16 * part(progress, 0.94, 1.0)
            rect.setRect(box.center().x() - tape / 2, box.top() - self._opening, tape,
                         self._opening + box.height() * 0.35)
            painter.drawRect(rect)

    def _paint_printer(self, painter: QPainter, progress: float) -> None:
        if self.stage == PRINTING:
            out = PRINTING_OUT * ease_out(progress)
        elif self.stage == PRINTED:
            out = PRINTING_OUT + (1 - PRINTING_OUT) * ease_out(progress)
        else:
            out = FAILED_OUT
        card = self._card_rect
        card_top = self._slot_y + 3 - card.height() + out * card.height()
        painter.save()
        painter.setClipRect(self._clip)
        painter.drawPixmap(QPointF(card.x(), card_top), self._card)
        painter.restore()
        painter.drawPixmap(self._printer_rect.topLeft(), self._printer)
        self._paint_led(painter)
        if self.stage == PRINTED:
            self._paint_badge(painter, ease_out(part(progress, 0.3, 1.0)), card_top)
        elif self.stage == FAILED:
            self._paint_fault(painter, card_top)

    def _paint_led(self, painter: QPainter) -> None:
        if self.stage == FAILED:
            colour = LED_FAULT
        else:
            colour = LED_ON if self._led_on else LED_OFF
        painter.setPen(self._pen_none)
        painter.setBrush(self._brushes[colour.name()])
        painter.drawEllipse(self._led_rect)

    def _paint_badge(self, painter: QPainter, scale: float, card_top: float) -> None:
        if scale <= 0:
            return
        size = self._badge_rect.width() * scale
        centre_x = self._badge_rect.center().x()
        centre_y = card_top + self._card_rect.height() * 0.22
        painter.setPen(self._pen_none)
        painter.setBrush(self._brushes[BADGE_OK.name()])
        self._rect.setRect(centre_x - size / 2, centre_y - size / 2, size, size)
        painter.drawEllipse(self._rect)
        painter.save()
        painter.translate(centre_x, centre_y)
        painter.scale(size, size)
        pen = self._pen_check
        pen.setWidthF(0.09)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(self._check)
        painter.restore()

    def _paint_fault(self, painter: QPainter, card_top: float) -> None:
        """Red mark on a label that did not print (a still picture, drawn once)."""
        size = self._badge_rect.width()
        centre_x = self._badge_rect.center().x()
        centre_y = max(card_top + self._card_rect.height() * 0.5, self._printer_rect.bottom() + size / 2)
        painter.setPen(self._pen_none)
        painter.setBrush(self._brushes[LED_FAULT.name()])
        painter.drawEllipse(QRectF(centre_x - size / 2, centre_y - size / 2, size, size))
        painter.setBrush(QColor("white"))
        bar = size * 0.12
        painter.drawRoundedRect(QRectF(centre_x - bar / 2, centre_y - size * 0.3, bar, size * 0.36),
                                bar / 2, bar / 2)
        painter.drawEllipse(QRectF(centre_x - bar * 0.65, centre_y + size * 0.14, bar * 1.3, bar * 1.3))

    # --- checks ---------------------------------------------------------------------------------

    def card_text_fits(self) -> bool:
        """The code is drawn whole and every line of the label preview fits the card."""
        self._ensure_scene()
        return self._card_fits and self._drawn_lines[0][0] == self.card_lines[0]


class LabelOverlay(Overlay):
    """Closing carton -> Printing label -> Label printed, over the operator screen.

    It shows only what the state says; packing rules stay with the service. Tap to close is
    possible on the printed stage (and on a failed reprint); a failed carton label offers
    Retry, the supervisor skip and the printer setup instead (the setup only for a supervisor,
    or with login off: operators never reach the devices).
    """

    def __init__(self, parent: QWidget, retry, skip, devices):
        super().__init__(parent)
        self.sequence = LabelSequence()
        self.layout_.setContentsMargins(24, 10, 24, 10)
        self.layout_.setSpacing(6)
        self.title_label = FitLabel(24, bold=True)
        self.canvas = LabelCanvas()
        self.code_label = FitLabel(34, bold=True)
        self.detail_label = make_label(15)
        self.retry_button = make_button("Retry print", 18)
        self.skip_button = make_button("Label done by hand", 16)
        self.devices_button = make_button("Printer setup", 16)
        self.done_button = make_button("Close", 18)
        self.done_button.setObjectName("cancel")
        self.devices_button.setObjectName("cancel")
        self.retry_button.clicked.connect(retry)
        self.skip_button.clicked.connect(skip)
        self.devices_button.clicked.connect(devices)
        self.done_button.clicked.connect(self._dismiss)
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        for button, stretch in ((self.devices_button, 2), (self.skip_button, 3),
                                (self.done_button, 2), (self.retry_button, 3)):
            buttons.addWidget(button, stretch)
        self.layout_.addWidget(self.title_label)
        self.layout_.addWidget(self.canvas, 1)
        self.layout_.addWidget(self.code_label)
        self.layout_.addWidget(self.detail_label)
        self.layout_.addLayout(buttons)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.advance)
        self._can_retry = self._can_skip = True
        self._can_setup = True
        self._shown: tuple | None = None
        self._is_fallback = False

    @property
    def stage(self) -> str | None:
        return self.sequence.stage

    @property
    def title_text(self) -> str:
        return self.title_label.text()

    @property
    def code_text(self) -> str:
        return self.code_label.text() if self.code_label.isVisible() else ""

    @property
    def detail_text(self) -> str:
        return self.detail_label.text()

    def buttons(self):
        return (self.retry_button, self.skip_button, self.devices_button, self.done_button)

    def apply(self, state) -> None:
        """A new state from the service."""
        self.canvas.reduce_motion = state.reduce_motion or self._is_fallback
        self.sequence.update(state)
        self._render()

    def fall_back(self) -> None:
        """Something about the job could not be shown: still pictures from now on, or nothing."""
        self._is_fallback = self.canvas.reduce_motion = True
        self._shown = None
        try:
            self._render()
        except Exception:
            LOGGER.exception("Label overlay cannot be shown")
            self.canvas.stop()
            self.hide()

    def set_actions(self, can_retry: bool, can_skip: bool) -> None:
        self._can_retry, self._can_skip = can_retry, can_skip
        self.retry_button.setEnabled(can_retry)
        self.skip_button.setEnabled(can_skip)

    def set_setup_allowed(self, allowed: bool) -> None:
        """Printer setup is offered to a supervisor (or with login off) only."""
        self._can_setup = allowed

    def reset(self) -> None:
        """Connection lost: hide; the next state resumes the sequence where the station is."""
        self.sequence.reset()
        self._render()

    def advance(self) -> None:
        self.sequence.advance()
        self._render()

    def _dismiss(self) -> None:
        if self.sequence.dismiss():
            self._render()

    def mousePressEvent(self, event) -> None:
        if self.stage == PRINTED:
            self._dismiss()
        event.accept()

    def _render(self) -> None:
        stage, job = self.sequence.stage, self.sequence.job
        self._timer.stop()
        if stage is None or job is None:
            self._shown = None
            self.canvas.stop()
            self.hide()
            return
        wait = self.sequence.seconds_to_next()
        if wait is not None:
            self._timer.start(max(1, round(wait * 1000) + 1))
        stalled = self.sequence.is_stalled
        shown = (stage, job.get("id"), job.get("phase"), job.get("error"),
                 self.sequence.is_queued, stalled, self._can_setup)
        if shown == self._shown:
            return  # a state arrives ten times a second; only a change touches the widgets
        self._shown = shown
        self.title_label.setText(stage_title(stage, job, stalled))
        is_queued = self.sequence.is_queued
        self.code_label.setVisible(stage == PRINTED)
        self.code_label.setText(str(job.get("code") or ""))
        is_failed = stage == FAILED
        detail = stage_detail(stage, job, stalled) if is_failed else (
            "Tap to close" if stage == PRINTED else "")
        if is_queued:  # which box this label belongs to
            detail = f"Box {job.get('code')}\n{detail}"
        self.detail_label.setText(detail)
        self.detail_label.setVisible(bool(detail))
        is_carton_label = job.get("kind") != "reprint"
        self.retry_button.setVisible(is_failed)
        # Skip is the supervisor flow; it is enabled by the same rules as on the main screen.
        self.skip_button.setVisible(is_failed and is_carton_label and (is_queued or stalled))
        self.devices_button.setVisible(is_failed and self._can_setup)
        self.done_button.setVisible(is_failed)
        self.canvas.show_stage(stage, job)
        self.show()
