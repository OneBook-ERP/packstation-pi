"""Operator login on the touch screen: name tiles, an in-app PIN keypad and the badge scanner.

No PIN ever leaves this module except in the login (or supervisor) command to the station
service over its local socket; nothing here logs a PIN or a badge code.
"""

import math
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QEvent, QObject, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPixmap
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QScroller,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from packstation.operators import BadgeCapture
from packstation.ui import theme
from packstation.ui.items import SCROLLBAR_WIDTH, ElideLabel, two_lines
from packstation.ui.widgets import FitButton, Overlay, make_button
from packstation.units import format_weight

PIN_MIN, PIN_MAX = 4, 6
DELETE = "⌫"
TAP_NAME = "Tap your name, or scan your badge"
BADGE_NOTICE_MS = 6000
NO_SUPERVISOR = "No supervisor is available at this station - ask the line manager"
ENTER_PIN = "Enter your PIN"
TILE_HEIGHT = 64
ACTIVITY_INTERVAL_S = 20.0
SHAKE_MS = 420
REFRESH_TEXT = "Refresh from ERP"
REFRESH_FAILED_TEXT = "Could not reach the ERP - check the network and try again"
LOGO_PATH = Path(__file__).with_name("assets") / "onebook-logo.png"
LOGO_HEIGHT = 30


def make_logo_label() -> QLabel:
    """The Onebook logo on a white plate (the mark is blue, the login screen is dark).

    A missing or unreadable logo file hides the label: branding must never stop a login."""
    label = QLabel()
    label.setObjectName("brandLogo")
    pixmap = QPixmap(str(LOGO_PATH))
    if pixmap.isNull():
        label.hide()
        return label
    label.setPixmap(pixmap.scaledToHeight(LOGO_HEIGHT, Qt.TransformationMode.SmoothTransformation))
    label.setStyleSheet("QLabel#brandLogo{background:#ffffff;border-radius:6px;padding:3px 8px;}")
    label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    label.setAccessibleName("Onebook")
    return label


def lockout_text(seconds: int) -> str:
    return f"Too many wrong PINs - try again in {seconds} s"


def weight_text(grams: float | None) -> str:
    return "-- g" if grams is None else format_weight(grams)


class PinDots(QWidget):
    """One dot per possible digit; the typed ones are filled. Shakes after a wrong PIN."""

    def __init__(self, count: int = PIN_MAX):
        super().__init__()
        self.count = count
        self.filled = 0
        self.offset = 0.0
        self.setFixedHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        diameter, gap = 18, 14
        total = self.count * diameter + (self.count - 1) * gap
        left = (self.width() - total) / 2 + self.offset
        top = (self.height() - diameter) / 2
        for index in range(self.count):
            painter.setPen(QColor("white"))
            painter.setBrush(QColor("white") if index < self.filled else Qt.BrushStyle.NoBrush)
            painter.drawEllipse(round(left + index * (diameter + gap)), round(top), diameter, diameter)


class PinPad(QWidget):
    """Dots and a 3x4 keypad drawn in the app, so no on-screen keyboard is needed."""

    submitted = Signal(str)

    def __init__(self, pin_min: int = PIN_MIN, pin_max: int = PIN_MAX):
        super().__init__()
        self._digits = ""
        self._min, self._max = pin_min, pin_max
        self.shakes = 0
        self.reduce_motion = False
        self.dots = PinDots(pin_max)
        self.digit_buttons = {digit: make_button(str(digit), 22) for digit in range(10)}
        self.delete_button = make_button(DELETE, 22)
        self.delete_button.setObjectName("keyAction")
        self.ok_button = make_button("OK", 20)
        self.ok_button.setObjectName("keyOk")
        grid = QGridLayout()
        grid.setSpacing(6)
        for digit in range(1, 10):
            grid.addWidget(self.digit_buttons[digit], (digit - 1) // 3, (digit - 1) % 3)
        grid.addWidget(self.delete_button, 3, 0)
        grid.addWidget(self.digit_buttons[0], 3, 1)
        grid.addWidget(self.ok_button, 3, 2)
        for digit, button in self.digit_buttons.items():
            button.setFixedHeight(theme.TOUCH_HEIGHT)
            button.clicked.connect(lambda _checked=False, value=digit: self._type(str(value)))
        for button in (self.delete_button, self.ok_button):
            button.setFixedHeight(theme.TOUCH_HEIGHT)
        self.delete_button.clicked.connect(self._delete)
        self.ok_button.clicked.connect(self._submit)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self.dots)
        layout.addLayout(grid)
        self._shake = QVariantAnimation(self)
        self._shake.setStartValue(0.0)
        self._shake.setEndValue(1.0)
        self._shake.setDuration(SHAKE_MS)
        self._shake.setEasingCurve(QEasingCurve.Type.Linear)
        self._shake.valueChanged.connect(self._on_shake)
        self._is_open = False
        self._update()

    @property
    def filled(self) -> int:
        return len(self._digits)

    def set_open(self, is_open: bool) -> None:
        """Keys work only with a name chosen and no lockout."""
        self._is_open = is_open
        if not is_open:
            self._digits = ""
        self._update()

    def clear(self) -> None:
        self._digits = ""
        self._update()

    def set_limits(self, pin_min: int, pin_max: int) -> None:
        """How many digits an answer has (a Bluetooth PIN or passkey differs from a login PIN)."""
        self._min, self._max = pin_min, pin_max
        self.dots.count = pin_max
        self.clear()

    def shake(self) -> None:
        if self.reduce_motion:
            return
        self.shakes += 1
        self._shake.stop()
        self._shake.start()

    def _on_shake(self, value: float) -> None:
        self.dots.offset = math.sin(value * math.pi * 6) * 14 * (1 - value)
        self.dots.update()

    def _type(self, digit: str) -> None:
        if self._is_open and len(self._digits) < self._max:
            self._digits += digit
            self._update()

    def _delete(self) -> None:
        self._digits = self._digits[:-1]
        self._update()

    def _submit(self) -> None:
        if not self._is_open or len(self._digits) < self._min:
            return
        pin, self._digits = self._digits, ""
        self._update()
        self.submitted.emit(pin)

    def _update(self) -> None:
        self.dots.filled = len(self._digits)
        self.dots.update()
        for button in self.digit_buttons.values():
            button.setEnabled(self._is_open and len(self._digits) < self._max)
        self.delete_button.setEnabled(self._is_open and bool(self._digits))
        self.ok_button.setEnabled(self._is_open and len(self._digits) >= self._min)


class OperatorTile(QPushButton):
    """One operator's name (two lines at most), touch sized; a supervisor is marked."""

    def __init__(self, entry: dict):
        super().__init__()
        self.operator_id = entry["id"]
        self.name_text = entry["name"]
        self.is_supervisor = bool(entry.get("supervisor"))
        self.setObjectName("operatorTile")
        self.setCheckable(True)
        self.setFixedHeight(max(TILE_HEIGHT, theme.TOUCH_HEIGHT))
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.name_label = QLabel()
        self.name_label.setFont(theme.font(13, bold=True))
        self.role_label = QLabel("Supervisor" if self.is_supervisor else "")
        self.role_label.setFont(theme.font(9))
        self.role_label.setVisible(self.is_supervisor)
        for label in (self.name_label, self.role_label):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 2, 10, 2)
        layout.setSpacing(0)
        layout.addWidget(self.name_label, 1)
        layout.addWidget(self.role_label)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        metrics = QFontMetrics(self.name_label.font())
        width = max(self.width() - 24, 1)
        lines = 1 if self.is_supervisor else 2
        shown = two_lines(self.name_text, metrics, width)[:lines]
        if self.is_supervisor and len(two_lines(self.name_text, metrics, width)) > 1:
            shown = [metrics.elidedText(self.name_text, Qt.TextElideMode.ElideRight, width)]
        self.name_label.setText("\n".join(shown))


class OperatorTiles(QScrollArea):
    """Scrollable grid of name tiles; drag with a finger or use the wide scroll bar."""

    chosen = Signal(str)

    def __init__(self, columns: int = 2):
        super().__init__()
        self.setObjectName("itemList")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.verticalScrollBar().setFixedWidth(SCROLLBAR_WIDTH)
        self.viewport().setAutoFillBackground(False)
        self._columns = columns
        self._grid_widget = QWidget()
        self._grid_widget.setObjectName("itemColumn")
        self._grid = QGridLayout(self._grid_widget)
        self._grid.setContentsMargins(0, 0, 8, 0)
        self._grid.setSpacing(8)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(self._grid_widget)
        QScroller.grabGesture(self.viewport(), QScroller.ScrollerGestureType.TouchGesture)
        self.buttons: list[OperatorTile] = []
        self._shown: list | None = None

    def set_operators(self, operators: list[dict]) -> None:
        if operators == self._shown:
            return
        self._shown = [dict(entry) for entry in operators]
        while self._grid.count():
            widget = self._grid.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.buttons = []
        for index, entry in enumerate(operators):
            button = OperatorTile(entry)
            button.clicked.connect(lambda _checked=False, value=entry["id"]: self._choose(value))
            self._grid.addWidget(button, index // self._columns, index % self._columns)
            self.buttons.append(button)

    def select(self, operator_id: str | None) -> None:
        for button in self.buttons:
            button.setChecked(button.operator_id == operator_id)

    def _choose(self, operator_id: str) -> None:
        self.select(operator_id)
        self.chosen.emit(operator_id)


class LoginPanel(QWidget):
    """Tiles on the left, the chosen name, a status line and the keypad on the right."""

    pin_entered = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.tiles = OperatorTiles()
        self.name_label = ElideLabel(15, bold=True)
        self.name_label.setFixedHeight(QFontMetrics(self.name_label.font()).lineSpacing() + 4)
        self.status_label = QLabel()
        self.status_label.setFont(theme.font(11))
        self.status_label.setWordWrap(True)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setFixedHeight(2 * QFontMetrics(self.status_label.font()).lineSpacing() + 4)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.pad = PinPad()
        right = QVBoxLayout()
        right.setSpacing(4)
        right.addWidget(self.name_label)
        right.addWidget(self.status_label)
        right.addWidget(self.pad)
        right.addStretch(1)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        layout.addWidget(self.tiles, 5)
        layout.addLayout(right, 4)
        self.tiles.chosen.connect(self._choose)
        self.pad.submitted.connect(self._submit)
        self._selected: str | None = None
        self._lockouts: dict = {}
        self._notice: str | None = None
        # Shown in place of "Tap your name" when there is no name to tap.
        self.empty_text: str | None = None
        # Why a scanned badge was refused, shown for a few seconds while no name is chosen.
        self._badge_notice: str | None = None
        self.badge_notice_timer = QTimer(self)
        self.badge_notice_timer.setSingleShot(True)
        self.badge_notice_timer.timeout.connect(self._clear_badge_notice)
        self._update()

    def selected_name(self) -> str:
        return self.name_label.full_text

    def status_text(self) -> str:
        return self.status_label.text()

    def set_operators(self, operators: list[dict]) -> None:
        self.tiles.set_operators(operators)
        if self._selected not in {entry["id"] for entry in operators}:
            self._selected = None
            self._notice = None
        self.tiles.select(self._selected)
        self._update()

    def set_lockouts(self, lockouts: dict) -> None:
        if lockouts != self._lockouts:
            self._lockouts = dict(lockouts or {})
            self._update()

    def show_refusal(self, text: str) -> None:
        self._notice = text
        self.pad.clear()
        self.pad.shake()
        self._update()

    def show_badge_refusal(self, text: str) -> None:
        self._badge_notice = text
        self.badge_notice_timer.start(BADGE_NOTICE_MS)
        self._update()

    def _clear_badge_notice(self) -> None:
        self._badge_notice = None
        self._update()

    def reset(self) -> None:
        self._selected = None
        self._notice = None
        self.tiles.select(None)
        self.pad.clear()
        self._update()

    def _choose(self, operator_id: str) -> None:
        self._selected = operator_id
        self._notice = None
        self.pad.clear()
        self._update()

    def _submit(self, pin: str) -> None:
        if self._selected is not None:
            self.pin_entered.emit(self._selected, pin)

    def _update(self) -> None:
        name = next((b.name_text for b in self.tiles.buttons if b.operator_id == self._selected), "")
        self.name_label.set_full_text(name)
        seconds = self._lockouts.get(self._selected) if self._selected else None
        if self._selected is None:
            if self._badge_notice:
                text = self._badge_notice
            elif self.empty_text and not self.tiles.buttons:
                text = self.empty_text
            else:
                text = TAP_NAME
        elif seconds:
            text = lockout_text(seconds)
        else:
            text = self._notice or ENTER_PIN
        self.status_label.setText(text)
        self.pad.set_open(self._selected is not None and not seconds)


class LoginOverlay(Overlay):
    """Shown while login is required and nobody is logged in; covers the whole screen."""

    def __init__(self, parent: QWidget, on_login, on_refresh):
        super().__init__(parent)
        self.layout_.setContentsMargins(16, 8, 16, 8)
        self.layout_.setSpacing(6)
        self.title_label = QLabel("Log in to pack")
        self.title_label.setFont(theme.font(18, bold=True))
        self.title_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.carton_label = ElideLabel(11)
        self.scale_label = ElideLabel(11)
        info = QVBoxLayout()
        info.setSpacing(0)
        for label in (self.carton_label, self.scale_label):
            label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            label.setFixedHeight(QFontMetrics(label.font()).lineSpacing() + 2)
            info.addWidget(label)
        header = QHBoxLayout()
        header.setSpacing(12)
        self.logo_label = make_logo_label()
        header.addWidget(self.logo_label)
        header.addWidget(self.title_label)
        header.addLayout(info, 1)
        self.panel = LoginPanel()
        self.message_label = QLabel()
        self.message_label.setFont(theme.font(18, bold=True))
        self.message_label.setWordWrap(True)
        self.message_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._message: str | None = None
        self._refresh_failed = False
        self.refresh_button = make_button(REFRESH_TEXT, 16)
        self.refresh_button.clicked.connect(on_refresh)
        self.layout_.addLayout(header)
        self.layout_.addWidget(self.panel, 1)
        self.layout_.addWidget(self.message_label, 1)
        self.layout_.addWidget(self.refresh_button)
        self.panel.pin_entered.connect(on_login)
        self.message_label.hide()
        self.refresh_button.hide()

    def info_text(self) -> str:
        """The full (not shortened) header lines and the message, for tests and logs."""
        message = self.message_label.text() if self.message_label.isVisible() else ""
        return " ".join(filter(None, [self.carton_label.full_text, self.scale_label.full_text, message]))

    def update_state(self, state) -> None:
        """Fill from a state; the caller shows or hides the overlay."""
        self.panel.pad.reduce_motion = bool(state.reduce_motion)
        message = state.login_message if not state.operators else None
        self._show_message(message)
        self.refresh_button.setVisible(bool(message))
        self.panel.setVisible(not message)
        self.panel.set_operators(state.operators)
        self.panel.set_lockouts(state.lockouts)
        self.carton_label.set_full_text(self._carton_line(state))
        self.carton_label.setVisible(bool(self.carton_label.full_text))
        if state.verdict == "scale_unavailable":
            self.scale_label.set_full_text("Scale not connected")
        else:
            self.scale_label.set_full_text(
                f"Scale {weight_text(state.weight_g)} - packs are not counted until you log in"
            )

    @staticmethod
    def _carton_line(state) -> str:
        if not (state.carton_operator and state.pack_count):
            return ""
        if state.box is not None:
            return f"Carton {state.carton_code} is waiting for its box weight"
        noun = "pack" if state.pack_count == 1 else "packs"
        return (
            f"Carton {state.carton_code} open: {state.pack_count} {noun} by"
            f" {state.carton_operator['name']} - log in to continue it"
        )

    def set_refreshing(self, is_refreshing: bool, enabled: bool = True) -> None:
        self.refresh_button.setText("Refreshing..." if is_refreshing else REFRESH_TEXT)
        self.refresh_button.setEnabled(enabled and not is_refreshing)
        if is_refreshing:
            self._refresh_failed = False

    def show_refresh_failed(self) -> None:
        self._refresh_failed = True
        self._show_message(self._message)

    def _show_message(self, message: str | None) -> None:
        self._message = message
        text = message or ""
        if message and self._refresh_failed:
            text += f"\n{REFRESH_FAILED_TEXT}"
        self.message_label.setText(text)
        self.message_label.setVisible(bool(message))

    def handle_reply(self, reply: dict) -> None:
        if reply.get("ok"):
            return
        text = str(reply.get("error", "Login refused"))
        if reply.get("cmd") == "login_badge":
            self.panel.show_badge_refusal(text)
        else:
            self.panel.show_refusal(text)

    def reset(self) -> None:
        self.panel.reset()


class SupervisorOverlay(Overlay):
    """A supervisor confirms a supervisor-only action with their PIN or badge: close early, void,
    accept a wrong box, reprint a printed label, label done by hand, or a device change.

    The caller gives the title (what is being confirmed, e.g. "Void carton S01-... (4 packs)");
    the overlay adds the instruction line below it. Not shown when a supervisor is logged in or
    login is off: those send the command without asking.
    """

    def __init__(self, parent: QWidget, on_confirm):
        super().__init__(parent)
        self.layout_.setContentsMargins(16, 8, 16, 8)
        self.layout_.setSpacing(6)
        self.title_label = QLabel()
        self.title_label.setFont(theme.font(15, bold=True))
        self.title_label.setWordWrap(True)
        self.title_label.setMinimumWidth(1)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.cancel_button = FitButton("Cancel", 16)
        self.cancel_button.setObjectName("cancel")
        self.cancel_button.setFixedHeight(theme.TOUCH_HEIGHT)
        self.cancel_button.setFixedWidth(150)
        self.cancel_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.cancel_button.clicked.connect(self.hide)
        header = QHBoxLayout()
        header.addWidget(self.title_label, 1)
        header.addWidget(self.cancel_button)
        self.panel = LoginPanel()
        self.panel.empty_text = NO_SUPERVISOR
        self.layout_.addLayout(header)
        self.layout_.addWidget(self.panel, 1)
        self.panel.pin_entered.connect(on_confirm)
        self.command: str | None = None
        self.fields: dict = {}

    def open(self, command: str, fields: dict, title: str, state) -> None:
        self.command, self.fields = command, dict(fields)
        self.title_label.setText(f"{title}\nA supervisor taps their name and enters their PIN (or scans their badge)")
        self.panel.reset()
        self.update_state(state)
        self.show()
        self.raise_()

    def update_state(self, state) -> None:
        self.panel.pad.reduce_motion = bool(state.reduce_motion)
        self.panel.set_operators([entry for entry in state.operators if entry.get("supervisor")])
        self.panel.set_lockouts(state.lockouts)

    def hide(self) -> None:
        self.command, self.fields = None, {}
        if getattr(self, "panel", None) is not None:  # Overlay hides itself while being built
            self.panel.reset()
        super().hide()


SWIPE_DISTANCE = 80


class InputWatcher(QObject):
    """Application-wide filter: badge scanner bursts and touches on one operator window.

    The station has no text fields, so every key press on the window is taken here: a fast
    burst ending in Enter is a badge, anything else is dropped (Enter never presses a button).
    """

    badge_scanned = Signal(str)
    touched = Signal()
    swiped_left = Signal()
    swiped_right = Signal()

    def __init__(self, window: QWidget, clock):
        super().__init__(window)
        self._window = window
        self._clock = clock
        self.capture = BadgeCapture()
        self._press = None

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind not in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.MouseButtonPress,
                        QEvent.Type.TouchBegin, QEvent.Type.MouseButtonRelease):
            return False
        if not isinstance(watched, QWidget) or watched.window() is not self._window:
            return False
        if kind == QEvent.Type.MouseButtonRelease:
            self._release(event)
            return False
        if kind == QEvent.Type.MouseButtonPress:
            self._press = event.globalPosition()
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.TouchBegin):
            self.touched.emit()
            return False
        if kind == QEvent.Type.KeyPress:
            self._key(event)
        return True

    def _release(self, event) -> None:
        """A mostly sideways drag of SWIPE_DISTANCE or more is a swipe, reported once."""
        press, self._press = self._press, None
        if press is None:
            return
        moved = event.globalPosition() - press
        if abs(moved.x()) < SWIPE_DISTANCE or abs(moved.x()) < 2 * abs(moved.y()):
            return
        (self.swiped_left if moved.x() < 0 else self.swiped_right).emit()

    def _key(self, event) -> None:
        now = self._clock()
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            code = self.capture.enter(now)
            if code:
                self.badge_scanned.emit(code)
            return
        text = event.text()
        if len(text) == 1 and text.isprintable() and not text.isspace():
            self.capture.feed(text, now)


class ActivityThrottle:
    """At most one activity note to the station every ACTIVITY_INTERVAL_S."""

    def __init__(self, clock, interval_s: float = ACTIVITY_INTERVAL_S):
        self._clock = clock
        self._interval_s = interval_s
        self._last: float | None = None

    def is_due(self) -> bool:
        now = self._clock()
        if self._last is not None and now - self._last < self._interval_s:
            return False
        self._last = now
        return True
