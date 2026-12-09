"""Devices dialog: the scale and printer connections, a test for each, and choosing a connection."""

from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QScroller,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from packstation.devices import (
    BLUETOOTH,
    DEVICE_NAMES,
    KIND_NAMES,
    KINDS,
    PRINTER,
    SCALE,
    SIMULATED,
    DeviceChoice,
    describe,
)
from packstation.service import StationState
from packstation.ui import theme
from packstation.ui.items import ElideLabel
from packstation.ui.login import PinPad
from packstation.ui.widgets import FitButton, Overlay, make_button, make_label

STATE_WORDS = {
    "connected": "Connected",
    "searching": "Searching",
    "not_found": "Not found",
    "error": "Error",
    SIMULATED: "Simulated",
}
STATE_COLOURS = {
    "connected": "#6ee7a0",
    "searching": "#ffd166",
    "not_found": "#ff8a8a",
    "error": "#ff8a8a",
    SIMULATED: "#b8c4d2",
}
MISSING_STATES = ("not_found", "error")
WAITING_LABEL = "Print the waiting label first"
SIMULATED_DETAIL = {SCALE: "Weights from sim_weight.py", PRINTER: "Labels are not printed"}
SIMULATED_SETUP = {
    SCALE: "No real scale: weights come from sim_weight.py. Weighing keeps working.",
    PRINTER: "No real printer: labels are not printed. Weighing keeps working.",
}
REPLY_TIMEOUT_MS = 45000
ROW_BUTTON_WIDTH = {False: 124, True: 150}
PORT_WORDS = {SCALE: "USB serial port", PRINTER: "USB printer"}
# Digits the keypad takes for a Bluetooth pairing answer (min, max).
PIN_LIMITS = {"pin": (4, 8), "passkey": (6, 6)}
PIN_HINTS = {
    "pin": "Type the device's pairing PIN (often 0000 or 1234 - see its manual), then OK.",
    "passkey": "Type the 6-digit passkey the device shows or its manual gives, then OK.",
}


def needs_attention(devices: list[dict]) -> bool:
    """A real (not simulated) device that is missing or failing."""
    return any(
        entry["kind"] != SIMULATED and entry["state"] in MISSING_STATES for entry in devices
    )


def scale_is_real(devices: list[dict]) -> bool:
    return any(entry["device"] == SCALE and entry["kind"] != SIMULATED for entry in devices)


def kilograms(grams: int) -> str:
    return f"{grams / 1000:.3f} kg"


class DeviceRow(QFrame):
    """One device: name and state, its connection, the reason or reading, and its actions."""

    def __init__(self, device: str):
        super().__init__()
        self.device = device
        self.status: dict | None = None
        self.setObjectName("deviceRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.title_label = QLabel(DEVICE_NAMES[device])
        self.title_label.setFont(theme.font(18, bold=True))
        self.state_label = QLabel()
        self.state_label.setFont(theme.font(16, bold=True))
        self.connection_label = ElideLabel(13)
        self.detail_label = ElideLabel(13)
        for label in (self.connection_label, self.detail_label):
            label.setMinimumHeight(label.fontMetrics().lineSpacing() + 2)
        self.test_button = make_button("Test", 15)
        self.reconnect_button = make_button("Reconnect", 15)
        self.change_button = make_button("Change", 15)
        heading = QHBoxLayout()
        heading.setSpacing(14)
        heading.addWidget(self.title_label)
        heading.addWidget(self.state_label, 1)
        text = QVBoxLayout()
        text.setSpacing(0)
        text.addLayout(heading)
        text.addWidget(self.connection_label)
        text.addWidget(self.detail_label)
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 8, 10, 8)
        row.setSpacing(8)
        row.addLayout(text, 1)
        for button in (self.test_button, self.reconnect_button, self.change_button):
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            row.addWidget(button)

    @property
    def connection_text(self) -> str:
        return self.connection_label.full_text

    @property
    def detail_text(self) -> str:
        return self.detail_label.full_text

    def set_button_width(self, width: int) -> None:
        for button in (self.test_button, self.reconnect_button, self.change_button):
            button.setFixedWidth(width)

    def show_status(self, status: dict, detail: str, can_test: bool) -> None:
        self.status = status
        state = status["state"]
        self.state_label.setText(STATE_WORDS.get(state, state))
        self.state_label.setStyleSheet(f"color:{STATE_COLOURS.get(state, 'white')};")
        self.connection_label.set_full_text(
            describe(DeviceChoice(status["kind"], status["port"]))
        )
        self.detail_label.set_full_text(detail)
        self.test_button.setEnabled(can_test)
        self.reconnect_button.setEnabled(status["kind"] != SIMULATED and bool(status["port"]))


class Choice(QPushButton):
    """A touch row in the port or Bluetooth list; checked when chosen."""

    def __init__(self, text: str, value: str):
        super().__init__(text)
        self.value = value
        self.setObjectName("portChoice")
        self.setCheckable(True)
        self.setFont(theme.font(14))
        self.setMinimumHeight(theme.TOUCH_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        metrics = self.fontMetrics()
        full = self.property("full_text") or self.text()
        self.setProperty("full_text", full)
        self.setText(metrics.elidedText(full, Qt.TextElideMode.ElideMiddle, self.width() - 28))


class SetupPage(QWidget):
    """Choose how one device is connected: the kind, then a port or a Bluetooth device."""

    def __init__(self, on_back: Callable[[], None], on_refresh: Callable[[str], None],
                 on_apply: Callable[[str, str, str | None], None]):
        super().__init__()
        self.device = SCALE
        self.selected_kind = "serial"
        self.choices: list[Choice] = []
        self._on_refresh = on_refresh
        self._on_apply = on_apply
        self._ports: dict[str, list[str]] = {}
        self._bluetooth: dict = {"available": True, "reason": None, "command": None}
        self._found: list[dict] | None = None
        self._is_scanning = False
        self._is_applying = False
        self._error: str | None = None
        self._current: dict | None = None
        self._unavailable: dict[str, dict[str, str]] = {}
        self.title_label = make_label(18, bold=True)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.kind_buttons: dict[str, FitButton] = {}
        self._kind_row = QHBoxLayout()
        self._kind_row.setSpacing(8)
        self._kind_group = QButtonGroup(self)
        for kind in sorted(set(KINDS[SCALE] + KINDS[PRINTER]), key=list(KIND_NAMES).index):
            button = make_button(KIND_NAMES[kind], 15)
            button.setObjectName("kindChoice")
            button.setCheckable(True)
            button.clicked.connect(lambda _checked=False, value=kind: self._choose_kind(value))
            self._kind_group.addButton(button)
            self.kind_buttons[kind] = button
            self._kind_row.addWidget(button)
        self.list_area = QScrollArea()
        self.list_area.setObjectName("itemList")
        self.list_area.setWidgetResizable(True)
        self.list_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_area.verticalScrollBar().setFixedWidth(28)
        self.list_area.viewport().setAutoFillBackground(False)
        column = QWidget()
        column.setObjectName("itemColumn")
        self._list = QVBoxLayout(column)
        self._list.setContentsMargins(0, 0, 8, 0)
        self._list.setSpacing(6)
        self.list_area.setWidget(column)
        QScroller.grabGesture(self.list_area.viewport(), QScroller.ScrollerGestureType.TouchGesture)
        self._choice_group = QButtonGroup(self)
        self._choice_group.buttonClicked.connect(lambda _button: self._update_actions())
        self.message_label = make_label(13)
        self.message_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.message_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.back_button = make_button("Back", 16)
        self.back_button.setObjectName("cancel")
        self.back_button.clicked.connect(on_back)
        self.refresh_button = make_button("Refresh list", 16)
        self.refresh_button.clicked.connect(self._refresh)
        self.apply_button = make_button("Use this", 16)
        self.apply_button.clicked.connect(self._apply)
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        for button in (self.back_button, self.refresh_button, self.apply_button):
            bottom.addWidget(button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self.title_label)
        layout.addLayout(self._kind_row)
        layout.addWidget(self.list_area, 4)
        layout.addWidget(self.message_label, 1)
        layout.addLayout(bottom)

    @property
    def message_text(self) -> str:
        return self.message_label.text()

    def start(self, device: str, current: dict | None, ports: dict, bluetooth: dict) -> None:
        """Open for a device, starting from its current kind and port."""
        self.device = device
        self._current = current
        self._ports = ports
        self._bluetooth = bluetooth
        self._found = None
        self._is_scanning = self._is_applying = False
        self._error = None
        self.title_label.setText(f"How is the {device} connected?")
        self._show_kinds()
        kind = current["kind"] if current and current["kind"] in KINDS[device] else KINDS[device][0]
        self._choose_kind(kind)

    def _show_kinds(self) -> None:
        """The device's kinds; one the station refuses is shown off, with the reason."""
        unavailable = self._unavailable.get(self.device, {})
        for kind, button in self.kind_buttons.items():
            button.setVisible(kind in KINDS[self.device])
            reason = unavailable.get(kind)
            button.setEnabled(reason is None)
            button.setText(f"{KIND_NAMES[kind]} - off" if reason else KIND_NAMES[kind])
            button.setToolTip(reason or "")

    def set_overview(self, ports: dict, bluetooth: dict, unavailable: dict | None = None) -> None:
        self._ports = ports
        self._bluetooth = bluetooth
        if unavailable is not None:
            self._unavailable = unavailable
            self._show_kinds()
        if self.selected_kind != BLUETOOTH:
            self._error = None
        self._fill()

    def set_scan(self, reply: dict) -> None:
        self._is_scanning = False
        self._ports = reply.get("ports", self._ports)
        self._found = reply.get("bluetooth") or []
        if reply.get("bluetooth_error"):
            self._bluetooth = {"available": not reply.get("bluetooth_command"),
                               "reason": reply["bluetooth_error"],
                               "command": reply.get("bluetooth_command")}
            self._found = None
            self._error = reply["bluetooth_error"]
        self._fill()

    def finish_apply(self, error: str | None) -> None:
        self._is_applying = False
        self._error = error
        self._fill()

    def stop_waiting(self) -> None:
        self._is_scanning = self._is_applying = False
        self._fill()

    def name_for(self, address: str | None) -> str:
        """The scanned name of a Bluetooth device, else its address."""
        found = next((entry for entry in self._found or [] if entry["address"] == address), None)
        return found["name"] if found else (address or f"the {self.device}")

    def _choose_kind(self, kind: str) -> None:
        self.selected_kind = kind
        self.kind_buttons[kind].setChecked(True)
        self._error = None
        self._fill()

    def _entries(self) -> list[tuple[str, str]]:
        if self.selected_kind == SIMULATED:
            return []
        if self.selected_kind == BLUETOOTH:
            found = self._found if self._bluetooth.get("available", True) else []
            found = found or []
            return [(f"{entry['name']}  (paired)" if entry["paired"] else entry["name"],
                     entry["address"]) for entry in found]
        return [(port, port) for port in self._ports.get(self.device, [])]

    def _fill(self) -> None:
        previous = self._selected_value()
        current_port = (self._current or {}).get("port")
        while self._list.count():
            widget = self._list.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        for button in list(self._choice_group.buttons()):
            self._choice_group.removeButton(button)
        self.choices = []
        for text, value in self._entries():
            choice = Choice(text, value)
            self._choice_group.addButton(choice)
            self._list.addWidget(choice)
            self.choices.append(choice)
        self._list.addStretch(1)
        wanted = previous or current_port
        chosen = next((c for c in self.choices if c.value == wanted), None)
        if chosen is None and self.choices and self.selected_kind != BLUETOOTH:
            chosen = self.choices[0]
        if chosen is not None:
            chosen.setChecked(True)
        self.list_area.setVisible(bool(self.choices))
        self.message_label.setText(self._message())
        self._update_actions()

    def _selected_value(self) -> str | None:
        checked = self._choice_group.checkedButton()
        return checked.value if checked is not None else None

    def _message(self) -> str:
        device, kind = self.device, self.selected_kind
        if self._is_applying:
            if kind == BLUETOOTH:
                return "Pairing with the chosen device and saving - this can take 30 s..."
            return "Saving and connecting..."
        if self._error:
            return self._error
        if kind == SIMULATED:
            return SIMULATED_SETUP[device]
        off = self._unavailable.get(device, {}).get(SIMULATED)
        if off and kind != BLUETOOTH and self.choices:
            return f"Choose the port the {device} is plugged into.\nSimulated: {off.lower()}."
        if kind == BLUETOOTH:
            if not self._bluetooth.get("available", True):
                command = self._bluetooth.get("command")
                text = f"Bluetooth cannot be used on this station: {self._bluetooth.get('reason')}."
                if command:
                    text += f"\nThe installer must run this once on the station:\n{command}"
                return text
            if self._is_scanning:
                return "Searching for Bluetooth devices (about 10 s)..."
            if self._found is None:
                return (f"Switch the {device} on and make it visible for pairing, then tap Scan."
                        " Scanning only lists names; only the device you choose is paired.")
            if not self._found:
                return f"No Bluetooth devices found. Check the {device} is on, then Scan again."
            return f"Choose the {device}. Only the device you choose is paired."
        if not self.choices:
            plug = ("Plug the scale in (USB or RS-232 adapter)" if device == SCALE
                    else "Plug the printer in and switch it on")
            return f"No {PORT_WORDS[device]} found. {plug}, then tap Refresh list."
        return f"Choose the port the {device} is plugged into."

    def _update_actions(self) -> None:
        is_bluetooth = self.selected_kind == BLUETOOTH
        bluetooth_ok = self._bluetooth.get("available", True)
        is_waiting = self._is_scanning or self._is_applying
        self.refresh_button.setText("Scan" if is_bluetooth else "Refresh list")
        self.refresh_button.setVisible(self.selected_kind != SIMULATED)
        self.refresh_button.setEnabled(not is_waiting and (bluetooth_ok or not is_bluetooth))
        has_choice = self.selected_kind == SIMULATED or self._selected_value() is not None
        usable = bluetooth_ok or not is_bluetooth
        self.apply_button.setEnabled(has_choice and usable and not is_waiting)
        self.back_button.setEnabled(not self._is_applying)

    def _refresh(self) -> None:
        if self.selected_kind == BLUETOOTH:
            self._is_scanning = True
            self._error = None
            self._fill()
        self._on_refresh(self.selected_kind)

    def _apply(self) -> None:
        port = None if self.selected_kind == SIMULATED else self._selected_value()
        self.begin_apply()
        self._on_apply(self.device, self.selected_kind, port)

    def begin_apply(self) -> None:
        self._is_applying = True
        self._error = None
        self._fill()


class PinPage(QWidget):
    """On-screen keypad for a Bluetooth PIN or passkey; the digits stay in the keypad until
    sent, and are cleared after sending, on cancel and when the request ends."""

    def __init__(self, on_pin: Callable[[str], None], on_cancel: Callable[[], None]):
        super().__init__()
        self.request: dict | None = None
        self.title_label = make_label(18, bold=True)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.hint_label = make_label(13)
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.timer_label = make_label(13)
        self.timer_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.message_label = make_label(13)
        self.message_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.cancel_button = make_button("Cancel pairing", 16)
        self.cancel_button.setObjectName("cancel")
        self.cancel_button.clicked.connect(on_cancel)
        self.pad = PinPad(*PIN_LIMITS["pin"])
        self.pad.submitted.connect(on_pin)
        self.pad.setFixedWidth(330)
        text = QVBoxLayout()
        text.setSpacing(6)
        for label in (self.title_label, self.hint_label, self.timer_label, self.message_label):
            text.addWidget(label)
        text.addStretch(1)
        text.addWidget(self.cancel_button)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        layout.addLayout(text, 1)
        layout.addWidget(self.pad)

    def start(self, request: dict, name: str) -> None:
        self.request = request
        kind = request.get("kind", "pin")
        self.pad.set_limits(*PIN_LIMITS.get(kind, PIN_LIMITS["pin"]))
        self.pad.set_open(True)
        word = "passkey" if kind == "passkey" else "PIN"
        self.title_label.setText(f"Enter the {word} for {name}")
        self.hint_label.setText(PIN_HINTS.get(kind, PIN_HINTS["pin"]))
        self.message_label.setText("")
        self.update_request(request)

    def update_request(self, request: dict) -> None:
        self.request = request
        self.timer_label.setText(f"Pairing is cancelled in {request.get('seconds_left', 0)} s"
                                 " without an answer.")

    def show_message(self, text: str) -> None:
        self.message_label.setText(text)

    def reset(self) -> None:
        self.request = None
        self.pad.set_open(False)
        self.message_label.setText("")


class DevicesOverlay(Overlay):
    """Full-screen Devices dialog; every action is a command to the station service."""

    def __init__(self, parent: QWidget, send: Callable[..., bool],
                 ask_supervisor: Callable[[dict], None] | None = None):
        super().__init__(parent)
        self._send = send
        self._ask_supervisor = ask_supervisor
        self._last_change: dict | None = None
        self._state: StationState | None = None
        self._ports: dict = {}
        self._bluetooth: dict = {"available": True, "reason": None, "command": None}
        self.layout_.setContentsMargins(16, 10, 16, 10)
        self.layout_.setSpacing(8)
        self.reply_timer = QTimer(self)
        self.reply_timer.setSingleShot(True)
        self.reply_timer.timeout.connect(self._reply_overdue)
        self.title_label = QLabel("Devices")
        self.title_label.setFont(theme.font(20, bold=True))
        self.result_label = ElideLabel(13)
        self.result_label.setMinimumHeight(self.result_label.fontMetrics().lineSpacing() + 2)
        self.close_button = make_button("Close", 16)
        self.close_button.setObjectName("cancel")
        self.close_button.setFixedWidth(140)
        self.close_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.close_button.clicked.connect(self.hide)
        heading = QHBoxLayout()
        heading.setSpacing(12)
        heading.addWidget(self.title_label)
        heading.addWidget(self.result_label, 1)
        heading.addWidget(self.close_button)
        self.rows = {SCALE: DeviceRow(SCALE), PRINTER: DeviceRow(PRINTER)}
        overview = QWidget()
        overview_layout = QVBoxLayout(overview)
        overview_layout.setContentsMargins(0, 0, 0, 0)
        overview_layout.setSpacing(10)
        overview_layout.addLayout(heading)
        for device, row in self.rows.items():
            row.test_button.clicked.connect(lambda _c=False, d=device: self._test(d))
            row.reconnect_button.clicked.connect(lambda _c=False, d=device: self._reconnect(d))
            row.change_button.clicked.connect(lambda _c=False, d=device: self._change(d))
            overview_layout.addWidget(row)
        overview_layout.addStretch(1)
        self.overview = overview
        self.setup = SetupPage(self.show_overview, self._refresh_setup, self._apply)
        self.pin_page = PinPage(self._send_pin, self._cancel_pairing)
        self.pages = QStackedWidget()
        self.pages.addWidget(overview)
        self.pages.addWidget(self.setup)
        self.pages.addWidget(self.pin_page)
        self.layout_.addWidget(self.pages)

    @property
    def result_text(self) -> str:
        return self.result_label.full_text

    def open(self) -> None:
        self.show_overview()
        self.result_label.set_full_text("")
        self.show()
        self.raise_()
        self._send("devices")

    def show_overview(self) -> None:
        self.pages.setCurrentWidget(self.overview)

    def set_wide(self, is_wide: bool) -> None:
        for row in self.rows.values():
            row.set_button_width(ROW_BUTTON_WIDTH[is_wide])

    def update_state(self, state: StationState) -> None:
        self._state = state
        for status in state.devices:
            row = self.rows.get(status["device"])
            if row is not None:
                row.show_status(status, *self._detail(status, state))
        self._follow_pairing(state.pairing)

    def _follow_pairing(self, request: dict | None) -> None:
        """The keypad shows while a device being paired asks for a PIN, and only then."""
        on_pin_page = self.pages.currentWidget() is self.pin_page
        if request is None:
            if on_pin_page:
                self.pin_page.reset()
                self.pages.setCurrentWidget(self.setup)
            return
        self.reply_timer.start(REPLY_TIMEOUT_MS)  # the change waits for the PIN, not the station
        if on_pin_page:
            self.pin_page.update_request(request)
            return
        self.pin_page.start(request, self.setup.name_for(request.get("address")))
        self.pages.setCurrentWidget(self.pin_page)

    def _send_pin(self, pin: str) -> None:
        self.pin_page.show_message("PIN sent - waiting for the device...")
        self._send("pairing_pin", pin=pin)

    def _cancel_pairing(self) -> None:
        self.pin_page.pad.clear()
        self.pin_page.show_message("Cancelling...")
        self._send("pairing_cancel")

    def hide(self) -> None:
        """Closing the dialog while a PIN is asked cancels that pairing."""
        pages = getattr(self, "pages", None)  # Overlay hides itself before the pages exist
        if pages is not None and pages.currentWidget() is self.pin_page and self.pin_page.request:
            self._cancel_pairing()
            self.pin_page.reset()
            self.pages.setCurrentWidget(self.setup)
        super().hide()

    @staticmethod
    def _detail(status: dict, state: StationState) -> tuple[str, bool]:
        if status["device"] == SCALE:
            is_reading = status["state"] in ("connected", SIMULATED)
            if is_reading and state.weight_g is not None:
                return f"Reading now: {kilograms(state.weight_g)}", True
            if status["state"] == SIMULATED:
                return SIMULATED_DETAIL[SCALE], True
            return status["reason"] or "", True
        if state.is_label_unprinted:
            return WAITING_LABEL, False
        if status["state"] == SIMULATED:
            return SIMULATED_DETAIL[PRINTER], True
        if status["state"] == "connected":
            return status["reason"] or "Ready", True
        return status["reason"] or "", True

    def handle_reply(self, reply: dict) -> None:
        command = reply.get("cmd")
        device = reply.get("device")
        name = DEVICE_NAMES.get(device, "Device")
        if command == "devices" and reply.get("ok"):
            self._ports = reply.get("ports", {})
            self._bluetooth = reply.get("bluetooth", self._bluetooth)
            self.setup.set_overview(self._ports, self._bluetooth, reply.get("unavailable_kinds", {}))
            return
        if command in ("pairing_pin", "pairing_cancel"):
            if not reply.get("ok"):
                self.pin_page.show_message(reply.get("error") or "Not accepted")
            return
        self.reply_timer.stop()
        if command == "scan_devices":
            if reply.get("ok"):
                self.setup.set_scan(reply)
            else:
                self.setup.finish_apply(reply.get("error"))
        elif command == "test_device":
            self.result_label.set_full_text(self._test_result(name, reply))
        elif command == "set_device":
            if reply.get("ok"):
                self.setup.finish_apply(None)
                self.show_overview()
                choice = DeviceChoice(reply.get("kind"), reply.get("port"))
                self.result_label.set_full_text(f"{name} set to {describe(choice)}")
                self._send("devices")
            elif self.pages.currentWidget() is self.setup:
                self.setup.finish_apply(reply.get("error"))
            else:
                self.result_label.set_full_text(f"{name} not changed: {reply.get('error')}")
            if (not reply.get("ok") and reply.get("supervisor_needed")
                    and self._ask_supervisor is not None and self._last_change is not None):
                self._ask_supervisor(dict(self._last_change))

    @staticmethod
    def _test_result(name: str, reply: dict) -> str:
        if not reply.get("ok"):
            return f"{name} test failed: {reply.get('error')}"
        if "weight_g" in reply:
            steadiness = "steady" if reply.get("is_stable") else "settling"
            return f"Scale test: {kilograms(reply['weight_g'])} ({steadiness})"
        if reply.get("simulated"):
            return "Simulated printer: nothing printed"
        return "Test label sent to the printer"

    def _command(self, name: str, **fields) -> None:
        self.reply_timer.start(REPLY_TIMEOUT_MS)
        if not self._send(name, **fields):
            self.reply_timer.stop()
            self.result_label.set_full_text("Station not connected")
            self.setup.stop_waiting()

    def _test(self, device: str) -> None:
        text = "Printing a test label..." if device == PRINTER else "Reading the scale..."
        self.result_label.set_full_text(text)
        self._command("test_device", device=device)

    def _reconnect(self, device: str) -> None:
        status = self.rows[device].status
        if not status or status["kind"] == SIMULATED:
            return
        self.result_label.set_full_text(f"Reconnecting the {device}...")
        self._change_device({"device": device, "kind": status["kind"], "port": status["port"]})

    def _change(self, device: str) -> None:
        self.setup.start(device, self.rows[device].status, self._ports, self._bluetooth)
        self.pages.setCurrentWidget(self.setup)

    def _refresh_setup(self, kind: str) -> None:
        if kind == BLUETOOTH:
            self._command("scan_devices")
        else:
            self._send("devices")

    def _apply(self, device: str, kind: str, port: str | None) -> None:
        fields = {"device": device, "kind": kind}
        if port is not None:
            fields["port"] = port
        self._change_device(fields)

    def _change_device(self, fields: dict) -> None:
        self._last_change = fields
        self._command("set_device", **fields)

    def send_confirmed(self, fields: dict) -> None:
        """Send a device change again, now with the supervisor's PIN or badge."""
        if self.pages.currentWidget() is self.setup:
            self.setup.begin_apply()
        self._command("set_device", **fields)

    def _reply_overdue(self) -> None:
        self.setup.stop_waiting()
        self.result_label.set_full_text("No answer from the station - try again")
