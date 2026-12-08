from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from packstation.service import StationState
from packstation.ui import theme

BACKGROUNDS = {
    "empty": theme.GREY,
    "too_light": theme.AMBER,
    "too_heavy": theme.RED,
    "in_range": theme.GREEN,
    "accepted": theme.GREEN,
    "carton_full": theme.BLUE,
    "scale_unavailable": theme.SCALE_FAULT,
}


def kilograms(grams: float | None) -> str:
    """Format grams as kilograms with three decimals."""
    return "-- kg" if grams is None else f"{grams / 1000:.3f} kg"


def pack_count_text(count: int) -> str:
    """Return the counter text with correct singular and plural."""
    return f"{count} pack accepted" if count == 1 else f"{count} packs accepted"


def status_text(state: StationState) -> str:
    """Plain-words instruction for what the operator should do next."""
    if state.verdict == "scale_unavailable":
        return scale_fault_text(state)
    if state.is_carton_closed:
        return closed_text(state)
    if state.message and state.verdict == "empty":
        return state.message
    text = VERDICT_TEXT.get(state.verdict, lambda _state: "")(state)
    if state.printer_error:
        text += f"\nLabel not printed ({state.printer_error}) - tap Reprint"
    return text


def scale_fault_text(state: StationState) -> str:
    """Status while the scale is missing, with the service message when there is one."""
    if state.message:
        return f"Scale not connected - {state.message}"
    return "Scale not connected"


def closed_text(state: StationState) -> str:
    """Status once a carton is closed, including a print failure."""
    if state.printer_error:
        return f"Label not printed ({state.printer_error}) - tap Reprint"
    return (
        f"Carton closed - label printed: {state.carton_code}"
        "\nRemove the last pack, then start the next carton"
    )


VERDICT_TEXT = {
    "empty": lambda _state: "Place a pack on the scale",
    "too_light": lambda state: f"Too light - add about {abs(state.delta_g)} g",
    "too_heavy": lambda state: f"Too heavy - remove about {abs(state.delta_g)} g",
    "in_range": lambda state: f"In range - hold steady {state.hold_remaining_ms / 1000:.1f}s",
    "accepted": lambda state: f"Pack {state.pack_count} accepted - remove it",
    "carton_full": lambda _state: "Carton full - close it",
}


def range_text(state: StationState) -> str:
    """Target and accept window line, or why the buttons are off during a scale fault."""
    if state.verdict == "scale_unavailable":
        return "Buttons are off until the scale is connected again"
    if state.target_g is None or state.tolerance_g is None:
        return state.item_name
    low = kilograms(state.target_g - state.tolerance_g)
    high = kilograms(state.target_g + state.tolerance_g)
    return f"{state.item_name}   Target {kilograms(state.target_g)}   (accept {low} - {high})"


def sync_text(state: StationState) -> str:
    """Discreet sync summary; empty when there is nothing to mention."""
    parts = []
    if not state.is_online:
        parts.append("Offline")
    if state.sync_pending:
        parts.append(f"{state.sync_pending} waiting to sync")
    if state.sync_failed:
        parts.append(f"{state.sync_failed} need attention")
    return "  |  ".join(parts)


def make_label(size: int, bold: bool = False) -> QLabel:
    """Centred label with the station font."""
    label = QLabel()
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


class OperatorWindow(QWidget):
    """Shows the station state and sends operator commands; it holds no weighing logic."""

    busy_milliseconds = 400
    notice_milliseconds = 4000

    def __init__(self, client):
        super().__init__()
        self._client = client
        self._is_busy = False
        self._is_awaiting_state = False
        self.busy_timer = self._single_shot_timer(self._on_busy_timeout)
        self.notice_timer = self._single_shot_timer(lambda: self.notice_label.setText(""))
        self._state: StationState | None = None
        self._pending_command: str | None = None
        self.background = theme.GREY
        self.setWindowTitle("Weigh and pack station")
        self._build_main()
        self._build_confirmation()
        self._build_connecting()
        self._connect_client()
        self._apply_background(theme.GREY)

    def _single_shot_timer(self, callback) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(callback)
        return timer

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        for overlay in (self.confirmation_overlay, self.connecting_overlay):
            overlay.setGeometry(self.rect())

    def _build_main(self) -> None:
        self.sync_label = make_label(12)
        self.notice_label = make_label(13)
        self.status_label = make_label(20, bold=True)
        self.weight_label = make_label(60, bold=True)
        self.range_label = make_label(14)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 8, 24, 12)
        layout.setSpacing(4)
        for widget in (self.sync_label, self.status_label):
            layout.addWidget(widget)
        layout.addWidget(self.weight_label, 1)
        layout.addWidget(self.range_label)
        layout.addWidget(self.notice_label)
        layout.addLayout(self._build_counter_row())
        layout.addLayout(self._build_button_row())

    def _build_counter_row(self) -> QHBoxLayout:
        self.count_label = QLabel()
        self.count_label.setFont(theme.font(22, bold=True))
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(22)
        row = QHBoxLayout()
        row.addWidget(self.count_label)
        row.addWidget(self.progress_bar, 1)
        return row

    def _build_button_row(self) -> QHBoxLayout:
        self.close_button = make_button("Close carton and print label", 16)
        self.close_early_button = make_button("Close early")
        self.void_button = make_button("Void carton")
        self.reprint_button = make_button("Reprint label")
        self.close_button.clicked.connect(lambda: self._send("close_carton"))
        self.reprint_button.clicked.connect(lambda: self._send("reprint"))
        self.close_early_button.clicked.connect(lambda: self._ask("close_partial"))
        self.void_button.clicked.connect(lambda: self._ask("void"))
        row = QHBoxLayout()
        for button, stretch in (
            (self.close_button, 3),
            (self.close_early_button, 2),
            (self.void_button, 2),
            (self.reprint_button, 2),
        ):
            row.addWidget(button, stretch)
        return row

    def _build_confirmation(self) -> None:
        self.confirmation_overlay = Overlay(self)
        self.confirmation_text = make_label(22, bold=True)
        self.confirmation_text.setWordWrap(True)
        self.confirm_button = make_button("Confirm", 18)
        self.cancel_button = make_button("Cancel", 18)
        self.cancel_button.setObjectName("cancel")
        self.confirm_button.clicked.connect(self._confirm)
        self.cancel_button.clicked.connect(self._dismiss_confirmation)
        layout = self.confirmation_overlay.layout_
        layout.addWidget(self.confirmation_text, 1)
        buttons = QHBoxLayout()
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.confirm_button)
        layout.addLayout(buttons)

    def _build_connecting(self) -> None:
        self.connecting_overlay = Overlay(self)
        self.connecting_text = make_label(28, bold=True)
        self.connecting_text.setText("Connecting to station...")
        self.connecting_overlay.layout_.addWidget(self.connecting_text)
        self.connecting_overlay.show()

    def _connect_client(self) -> None:
        self._client.state_received.connect(self.show_state)
        self._client.connection_changed.connect(self._on_connection_changed)
        self._client.command_failed.connect(self._show_notice)

    def _on_connection_changed(self, is_connected: bool) -> None:
        if not is_connected:
            self._dismiss_confirmation()
            self._release_busy()
            self.connecting_overlay.show()

    def _show_notice(self, text: str) -> None:
        self.notice_label.setText(text)
        self.notice_timer.start(self.notice_milliseconds)

    def show_state(self, state: StationState) -> None:
        """Render a state snapshot from the service."""
        self._state = state
        self.connecting_overlay.hide()
        self._is_awaiting_state = False
        if not self.busy_timer.isActive():
            self._is_busy = False
        self._apply_background(self._background_for(state))
        self._fill_labels(state)
        self._update_buttons(state)
        self._refresh_confirmation()

    def _background_for(self, state: StationState) -> str:
        if state.verdict == "scale_unavailable":
            return theme.SCALE_FAULT
        if state.is_carton_closed:
            return theme.CLOSED
        return BACKGROUNDS.get(state.verdict, theme.GREY)

    def _apply_background(self, colour: str) -> None:
        self.background = colour
        self.setStyleSheet(theme.stylesheet(colour))

    def _fill_labels(self, state: StationState) -> None:
        self.status_label.setText(status_text(state))
        self.weight_label.setText(kilograms(state.weight_g))
        self.range_label.setText(range_text(state))
        self.sync_label.setText(sync_text(state))
        shown_count = state.packs_per_carton if state.is_carton_closed else state.pack_count
        self.count_label.setText(
            "Carton closed" if state.is_carton_closed else pack_count_text(state.pack_count)
        )
        self.progress_bar.setRange(0, max(state.packs_per_carton, 1))
        self.progress_bar.setValue(shown_count)

    def _allowed_actions(self, state: StationState) -> dict[str, bool]:
        has_scale = state.verdict != "scale_unavailable"
        is_open = state.pack_count > 0 and not state.is_carton_closed and has_scale
        is_full = state.verdict == "carton_full" and not state.is_carton_closed and has_scale
        return {
            "close_carton": is_full,
            "close_partial": is_open and not is_full,
            "void": is_open,
            "reprint": state.is_carton_closed or state.can_reprint or bool(state.printer_error),
        }

    def _update_buttons(self, state: StationState) -> None:
        allowed = self._allowed_actions(state)
        is_idle = not self._is_busy
        self.close_button.setEnabled(allowed["close_carton"] and is_idle)
        self.close_early_button.setEnabled(allowed["close_partial"] and is_idle)
        self.void_button.setEnabled(allowed["void"] and is_idle)
        self.reprint_button.setVisible(allowed["reprint"])
        self.reprint_button.setEnabled(allowed["reprint"] and is_idle)

    def _send(self, command: str) -> None:
        if self._is_busy:
            return
        self._is_busy = True
        self._is_awaiting_state = True
        self.notice_label.setText("")
        self.busy_timer.start(self.busy_milliseconds)
        if self._state:
            self._update_buttons(self._state)
        self._client.send_command(command)

    def _on_busy_timeout(self) -> None:
        if not self._is_awaiting_state:
            self._release_busy()

    def _release_busy(self) -> None:
        self._is_busy = False
        self._is_awaiting_state = False
        self.busy_timer.stop()
        if self._state:
            self._update_buttons(self._state)

    def _ask(self, command: str) -> None:
        self._pending_command = command
        self._refresh_confirmation()

    def _refresh_confirmation(self) -> None:
        state = self._state
        if self._pending_command is None or state is None:
            return
        if not self._allowed_actions(state)[self._pending_command]:
            self._dismiss_confirmation()
            self._show_notice("That action is no longer available")
            return
        self.confirmation_text.setText(confirmation_text(self._pending_command, state))
        self.confirmation_overlay.show()
        self.confirmation_overlay.raise_()

    def _confirm(self) -> None:
        command = self._pending_command
        self._dismiss_confirmation()
        if command:
            self._send(command)

    def _dismiss_confirmation(self) -> None:
        self._pending_command = None
        self.confirmation_overlay.hide()


def confirmation_text(command: str, state: StationState) -> str:
    """Question shown before a destructive carton action, with the real count."""
    if command == "close_partial":
        return (
            f"Close this carton with only {state.pack_count} of {state.packs_per_carton} packs?"
            "\nThe label will show the real count."
        )
    noun = "pack" if state.pack_count == 1 else "packs"
    return f"Void this carton?\nThe {state.pack_count} {noun} counted will be discarded."
