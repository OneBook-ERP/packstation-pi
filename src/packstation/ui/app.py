import logging
import math
import time
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from packstation.devices import DeviceChoice, describe
from packstation.service import (
    DEVICE_COMMANDS,
    OVERRIDE_REASONS,
    PACK_REASONS,
    VOID_REASON,
    StationState,
)
from packstation.ui import theme
from packstation.ui.boxanim import BoxPacking
from packstation.ui.devices import DevicesOverlay, needs_attention, scale_is_real
from packstation.ui.icons import DeviceIcon
from packstation.ui.items import (
    CHANGE_HINT,
    ItemList,
    ItemPickerButton,
    elide_keeping_end,
    target_text,
)
from packstation.ui.labelanim import LabelOverlay
from packstation.ui.login import ActivityThrottle, InputWatcher, LoginOverlay, SupervisorOverlay
from packstation.ui.packets import WAITING_TEXT, FitLabel, PacketTable
from packstation.ui.shiftview import (
    SHOW_LOOSE_COUNT,
    LogoutButton,
    RefreshButton,
    ShiftOverlay,
    shift_text,
)
from packstation.ui.sidepanel import SidePanel
from packstation.ui.tick import TickMark
from packstation.ui.weight import WeightLabel
from packstation.ui.widgets import Overlay, TapLabel, make_button, make_label
from packstation.units import format_weight

LOGGER = logging.getLogger(__name__)
BACKGROUNDS = {
    "empty": theme.GREY,
    "too_light": theme.AMBER,
    "too_heavy": theme.RED,
    "in_range": theme.GREEN,
    "accepted": theme.GREEN,
    "carton_full": theme.BLUE,
    "scale_unavailable": theme.SCALE_FAULT,
    "box_clear": theme.BLUE,
    "box_empty": theme.GREY,
    "box_too_light": theme.AMBER,
    "box_too_heavy": theme.RED,
    "box_in_range": theme.GREEN,
    "box_accepted": theme.GREEN,
}
HOLD_VERDICTS = ("in_range", "box_in_range")
SUPERVISOR_BOX_HINT = "Still wrong after checking? A supervisor can accept the box"
BOX_REMOVED_TEXT = "Take the box off the scale, then start the next carton"
PANEL_TAB_WIDTH, PANEL_TAB_HEIGHT = 22, 96


def weight_text(grams: float | None) -> str:
    return "-- g" if grams is None else format_weight(grams)


def pieces_text(packs: int, pieces: int) -> str:
    """Packs and the pieces they hold, e.g. "3 packs - 300 pieces", singular where it applies."""
    pack_noun = "pack" if packs == 1 else "packs"
    piece_noun = "piece" if pieces == 1 else "pieces"
    return f"{packs} {pack_noun} - {pieces} {piece_noun}"


NON_BREAKING_HYPHEN = "\u2011"


def unbroken(code: str | None) -> str:
    """The carton code with non-breaking hyphens, so a wrapped line never splits it."""
    return (code or "").replace("-", NON_BREAKING_HYPHEN)


def shown_pack_count(state: StationState) -> int:
    """Packs of the carton on screen: the open one, or the closed one on the closed screen."""
    return len(state.pack_weights_g) if state.is_carton_closed else state.pack_count


SKIP_REASON = "Supervisor: label handled manually"
CALL_SUPERVISOR = " - call a supervisor"


def is_supervisor_view(state: StationState) -> bool:
    """Station configuration is shown: login is off, or a supervisor is logged in."""
    if not state.login_required:
        return True
    return bool(state.operator) and state.operator.get("role") == "Supervisor"


def is_printed_reprint(state: StationState) -> bool:
    """Reprint would print a label that already printed (a supervisor action); an unprinted
    label, also one printing for the first time right now, is the operator's Print label."""
    if state.is_label_unprinted:
        return False
    job = state.label_job or {}
    return not (job.get("phase") == "printing" and job.get("kind") != "reprint")


def reprint_button_text(state: StationState) -> str:
    if not is_printed_reprint(state):
        return "Print label"
    if state.reprints_left is None:
        return "Reprint label (supervisor)"
    return f"Reprint label ({state.reprints_left} left)"


def label_failure_text(state: StationState) -> str:
    """One line about an unprinted label; the service's own wording is not wrapped twice.

    An operator may print a label that never printed; anything else needs a supervisor."""
    error = state.printer_error or ""
    reason = error if error.startswith("Label not printed") else f"Label not printed ({error})"
    if is_supervisor_view(state):
        button = "Reprint label" if is_printed_reprint(state) else "Print label"
        return f"{reason} - tap {button}"
    if is_printed_reprint(state):
        return reason + CALL_SUPERVISOR
    return f"{reason} - tap Print label or call a supervisor"


def status_text(state: StationState) -> str:
    """Plain-words instruction for what the operator should do next."""
    if state.verdict == "scale_unavailable":
        return scale_fault_text(state)
    if state.is_carton_closed:
        return closed_text(state)
    if state.remove_pack and state.verdict != "box_clear":
        return f"Pack {state.pack_count} counted - take it off the scale"
    if state.message and state.verdict == "empty":
        return state.message
    text = VERDICT_TEXT.get(state.verdict, lambda _state: "")(state)
    is_steady_wrong = state.box is not None and state.box.get("steady_g") is not None
    if is_steady_wrong and state.verdict in ("box_too_light", "box_too_heavy"):
        text += "\n" + SUPERVISOR_BOX_HINT
    if state.printer_error and not state.labels_queued:  # a queue shows on the printer icon
        text += "\n" + label_failure_text(state)
    return text


def scale_fault_text(state: StationState) -> str:
    """Status while the scale is missing, with the service message when there is one; an
    operator cannot reach the devices, so they are told to call a supervisor."""
    text = f"Scale not connected - {state.message}" if state.message else "Scale not connected"
    return text if is_supervisor_view(state) else text + CALL_SUPERVISOR


def closed_text(state: StationState) -> str:
    """Status once a carton is closed, including a print failure."""
    if state.printer_error:
        return label_failure_text(state)
    if state.message:
        return state.message
    last_line = BOX_REMOVED_TEXT if is_box_weighed(state) else (
        "Remove the last pack, then start the next carton"
    )
    return (
        f"Carton closed: {pieces_text(shown_pack_count(state), state.qty)}"
        f" - label printed: {unbroken(state.carton_code)}\n{last_line}"
    )


def is_box_weighed(state: StationState) -> bool:
    """The closed carton on screen had its box weighed (its label job says so)."""
    return bool(state.label_job and state.label_job.get("box_weighed"))


def is_take_off(state: StationState) -> bool:
    """A counted pack is still on the scale, or the full carton's last one before the box."""
    return state.verdict != "scale_unavailable" and (
        state.remove_pack or state.verdict == "box_clear"
    )


def hold_seconds(state: StationState) -> int:
    """Whole seconds left of the hold, rounded up so it never shows 0 s while still holding."""
    return math.ceil(state.hold_remaining_ms / 1000)


VERDICT_TEXT = {
    "empty": lambda _state: "Place a pack on the scale",
    "too_light": lambda state: f"Too light - add about {abs(state.delta_g)} g",
    "too_heavy": lambda state: f"Too heavy - remove about {abs(state.delta_g)} g",
    "in_range": lambda state: f"In range - hold steady {hold_seconds(state)} s",
    "accepted": lambda state: f"Pack {state.pack_count} accepted - remove it",
    "carton_full": lambda _state: "Carton full - printing the label",
    "box_clear": lambda _state: (
        "Carton complete - clear the scale, close the box, then put the box on the scale"
    ),
    "box_empty": lambda _state: "Put the closed box on the scale",
    "box_too_light": lambda state: (
        f"Box too light by {abs(state.delta_g)} g - check the box and weigh again"
    ),
    "box_too_heavy": lambda state: (
        f"Box too heavy by {abs(state.delta_g)} g - check the box and weigh again"
    ),
    "box_in_range": lambda state: f"Box OK - hold steady {hold_seconds(state)} s",
    "box_accepted": lambda _state: "",
}


def opening_loose_text(opening: dict) -> str:
    return (
        f"Opening loose ({opening['at']}): packs {weight_text(opening['packs_g'])},"
        f" pieces {weight_text(opening['pieces_g'])}"
    )


def range_text(state: StationState) -> str:
    """Target and accept window line, or why the buttons are off during a scale fault."""
    if state.verdict == "scale_unavailable" and state.box is not None:
        return f"{box_waiting_text(state.box)} - {BOX_SCALE_FAULT_TEXT}"
    if state.verdict == "scale_unavailable":
        return "Buttons are off until the scale is connected again"
    if state.box is not None:
        return box_range_text(state.box)
    if state.target_g is None or state.tolerance_g is None:
        return state.item_name
    low = weight_text(state.target_g - state.tolerance_g)
    high = weight_text(state.target_g + state.tolerance_g)
    return f"{state.item_name}   Target {weight_text(state.target_g)}   (accept {low} - {high})"


BOX_SCALE_FAULT_TEXT = "only Void carton works until the scale is connected again"


def box_range_text(box: dict) -> str:
    """Expected box weight with its parts and the accept window, and since when the box waits
    (spec 4.2: a carton stuck in the box step shows `waiting since HH:MM`)."""
    expected = box["expected_g"]
    low = weight_text(expected - box["tolerance_g"])
    high = weight_text(expected + box["tolerance_g"])
    if box.get("is_fixed"):
        text = (
            f"Box with packs: accept {weight_text(box['min_g'])} - {weight_text(box['max_g'])}"
            f"   (packs {weight_text(box['net_g'])})"
        )
    else:
        text = (
            f"Box {weight_text(expected)} = packs {weight_text(box['net_g'])}"
            f" + packing {weight_text(box['packing_g'])}   (accept {low} - {high})"
        )
    if box.get("is_partial"):
        text += "   PARTIAL"
    if box.get("waiting_since"):
        text += f"   waiting since {box['waiting_since']}"
    return text


def box_waiting_text(box: dict) -> str:
    """The box step during a scale fault: the carton waits, only a void can end it."""
    since = box.get("waiting_since")
    return f"Box waiting since {since}" if since else "Box waiting"


def allow_button_text(state: StationState) -> str:
    if state.roll_batch is None:
        return "Allow weight (no roll open)"
    return f"Allow weight ({state.allow_left} left)"


def offline_text(state: StationState) -> str:
    """ "Offline since 14:20 (35 min)"; plain "Offline" when the ERP never answered."""
    if state.offline_since is None:
        return "Offline"
    minutes = (state.offline_s or 0) // 60
    if minutes < 1:
        gone = "under 1 min"
    elif minutes < 60:
        gone = f"{minutes} min"
    elif minutes < 24 * 60:
        gone = f"{minutes // 60} h {minutes % 60} min"
    else:
        days = minutes // (24 * 60)
        gone = f"{days} day" if days == 1 else f"{days} days"
    return f"Offline since {state.offline_since} ({gone})"


def sync_text(state: StationState) -> str:
    """Discreet sync summary; empty when there is nothing to mention."""
    parts = []
    if not state.is_online:
        parts.append(offline_text(state))
    if state.sync_pending:
        parts.append(f"{state.sync_pending} waiting to sync")
    if state.sync_failed:
        parts.append(f"{state.sync_failed} need attention")
    return "  |  ".join(parts)


REFRESH_FAILED = "Config not refreshed - using the saved config"
NO_LONGER_AVAILABLE = "That action is no longer available"
# Switched off on the floor for now; True brings the button back.
SHOW_CLOSE_EARLY = False
ITEM_BUTTON_WIDTH = {False: 210, True: 300}
LOG_OUT_HINT = "Log out"
CONFIRM_LOG_OUT_HINT = "Tap again to log out"
LOG_OUT_CONFIRM_S = 3.0
AUTO_CLOSE_RETRY_S = 5.0
SUPERVISOR_LOG_OUT_HINT = "Supervisor - Log out"
# Confirmed by a supervisor unless one is logged in (or login is off); reprint only when printed.
SUPERVISOR_COMMANDS = (
    "close_partial", "void", "accept_box", "skip_label", "reprint", "allow_weight"
)
REASON_TITLE = "Why accept this box?"
PACK_REASON_TITLE = "Why allow this weight?"
NOTICE_HINT = " - tap to hide"


def switch_text(entry: dict) -> str:
    """Question before the next cartons are packed as another item."""
    return f"Switch to {entry['item_name'] or entry['item']}?\n{target_text(entry)}"


def active_entry(state: StationState) -> dict | None:
    return next((entry for entry in state.items if entry["item"] == state.active_item), None)


def config_age_text(age_s: int | None) -> str:
    """How long ago the item config last came from the ERP."""
    if age_s is None:
        return "Config never updated"
    if age_s < 60:
        return "Config updated just now"
    if age_s < 3600:
        return f"Config updated {age_s // 60} min ago"
    if age_s < 2 * 86400:
        return f"Config updated {age_s // 3600} h ago"
    return f"Config updated {age_s // 86400} days ago"


def waiting_text(state: StationState) -> str:
    """Text of the next empty slot in the packet table."""
    return "Scale not connected" if state.verdict == "scale_unavailable" else WAITING_TEXT


class OperatorWindow(QWidget):
    """Shows the station state and sends operator commands; it holds no weighing logic."""

    busy_milliseconds = 400
    notice_milliseconds = 4000
    stale_milliseconds = 3000
    refresh_milliseconds = 30000
    logout_confirm_milliseconds = int(LOG_OUT_CONFIRM_S * 1000)

    def __init__(self, client, clock=time.monotonic):
        super().__init__()
        self._client = client
        self._clock = clock
        self._activity = ActivityThrottle(clock)
        self._is_busy = False
        self._is_awaiting_state = False
        self._is_stale = False
        self._confirmation_step = 1
        self._is_refreshing = False
        self._refresh_is_alone = False
        self.is_wide: bool | None = None
        self.busy_timer = self._single_shot_timer(self._on_busy_timeout)
        self.notice_timer = self._single_shot_timer(lambda: self.notice_label.setText(""))
        self.stale_timer = self._single_shot_timer(self._on_state_overdue)
        self.refresh_timer = self._single_shot_timer(self._end_refresh)
        self._logout_asked_at: float | None = None
        self.logout_timer = self._single_shot_timer(self._cancel_log_out)
        self._state: StationState | None = None
        self._pending_command: str | None = None
        self._pending_item: str | None = None
        self._override_reason: str | None = None
        self._override_weight_g: int | None = None
        self._listed_items: tuple | None = None
        self._devices_checked = False
        self._auto_closed: tuple | None = None
        self._auto_closed_at = 0.0
        self.background = theme.GREY
        self._styled_background: str | None = None
        self.setWindowTitle("Weigh and pack station")
        self._build_main()
        self._build_item_list()
        self._build_loose_overlay()
        self._build_side_panel()
        self.label_overlay = LabelOverlay(
            self,
            retry=self._reprint,
            skip=lambda: self._ask("skip_label"),
            devices=self._open_devices,
        )
        self._build_reasons()
        self._build_confirmation()
        self.devices_overlay = DevicesOverlay(
            self, self._client.send_command,
            ask_supervisor=lambda fields: self._ask_supervisor("set_device", fields),
        )
        self.supervisor_overlay = SupervisorOverlay(self, self._supervisor_confirmed)
        self.login_overlay = LoginOverlay(self, self._log_in, self._refresh_config)
        self.shift_overlay = ShiftOverlay(
            self,
            close=lambda: self._send("close_shift"),
            count_loose=self._open_loose,
            done=lambda: self._client.send_command("dismiss_shift"),
        )
        self._build_stale()
        self._build_connecting()
        self._connect_client()
        self._apply_background(theme.GREY)
        self._apply_width_mode()
        self.input_watcher = InputWatcher(self, clock)
        self.input_watcher.badge_scanned.connect(self._on_badge)
        self.input_watcher.touched.connect(self._on_touch)
        self.input_watcher.swiped_left.connect(self._open_panel)
        self.input_watcher.swiped_right.connect(self.side_panel.hide)
        application = QApplication.instance()
        if application is not None:
            application.installEventFilter(self.input_watcher)

    def _single_shot_timer(self, callback) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(callback)
        return timer

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_width_mode()
        overlays = (
            self.item_overlay, self.side_panel, self.label_overlay, self.reason_overlay, self.confirmation_overlay,
            self.devices_overlay,
            self.supervisor_overlay, self.login_overlay, self.shift_overlay, self.stale_overlay,
            self.connecting_overlay,
        )
        for overlay in overlays:
            overlay.setGeometry(self.rect())
        self.panel_tab.setGeometry(
            self.width() - PANEL_TAB_WIDTH, (self.height() - PANEL_TAB_HEIGHT) // 2,
            PANEL_TAB_WIDTH, PANEL_TAB_HEIGHT,
        )

    def _build_main(self) -> None:
        self.notice_label = make_label(13, kind=TapLabel)
        self.notice_label.tapped.connect(self._on_notice_tapped)
        self.status_label = make_label(20, bold=True)
        self.hold_bar = QProgressBar()
        self.hold_bar.setTextVisible(False)
        self.hold_bar.setFixedHeight(10)
        self.hold_bar.hide()
        self.weight_label = WeightLabel()
        self.tick_mark = TickMark()
        self.tick_mark.hide()
        self.box_packing = BoxPacking()
        self.box_packing.hide()
        self.range_label = make_label(14)
        self.packet_table = PacketTable()
        self.packet_strip = PacketTable(compact=True)
        reading = QVBoxLayout()
        reading.setSpacing(3)
        reading.addWidget(self.status_label)
        reading.addWidget(self.hold_bar)
        reading.addWidget(self.weight_label, 1)
        reading.addWidget(self.tick_mark, 1)
        reading.addWidget(self.box_packing, 1)
        reading.addWidget(self.range_label)
        reading.addWidget(self.notice_label)
        body = QHBoxLayout()
        body.setSpacing(16)
        body.addLayout(reading, 3)
        body.addWidget(self.packet_table, 2)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 6, 24, 8)
        layout.setSpacing(3)
        layout.addWidget(self._build_top_bar())
        layout.addLayout(body, 1)
        layout.addWidget(self.packet_strip)
        layout.addWidget(self._build_counter_row())

    def _build_top_bar(self) -> QWidget:
        """Slim bar: device icons, sync summary, config age and the manual refresh."""
        self.top_bar = QWidget()
        self.top_bar.setObjectName("topBar")
        self.top_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.scale_icon = DeviceIcon("scale")
        self.printer_icon = DeviceIcon("printer")
        for icon in (self.scale_icon, self.printer_icon):
            icon.clicked.connect(self._open_devices)
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        self.sync_label = FitLabel(12, align=left)
        self.config_label = FitLabel(12, align=right)
        self.refresh_button = RefreshButton()
        self.refresh_button.clicked.connect(self._refresh_config)
        self.item_button = ItemPickerButton()
        self.item_button.clicked.connect(self._open_item_list)
        self.item_button.hide()
        self.operator_button = LogoutButton()
        self.operator_button.clicked.connect(self._log_out)
        self.operator_button.hide()
        row = QHBoxLayout(self.top_bar)
        row.setContentsMargins(6, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(self.scale_icon)
        row.addWidget(self.printer_icon)
        row.addWidget(self.item_button)
        self.shift_label = make_label(15, bold=True)
        self.shift_label.setWordWrap(False)
        self.shift_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.clock_label = make_label(18, bold=True)
        self.clock_label.setWordWrap(False)
        self.clock_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.wall_clock = datetime.now
        self.clock_timer = QTimer(self)
        self.clock_timer.timeout.connect(self._tick_clock)
        self.clock_timer.start(1000)
        self._tick_clock()
        row.addWidget(self.shift_label)
        row.addWidget(self.sync_label, 5)
        row.addWidget(self.config_label, 4)
        row.addWidget(self.clock_label)
        row.addWidget(self.refresh_button)
        row.addWidget(self.operator_button)
        return self.top_bar

    def _tick_clock(self) -> None:
        self.clock_label.setText(f"{self.wall_clock():%I:%M %p}".lstrip("0"))

    def _show_shift(self, state: StationState) -> None:
        """The header count, the Close shift action and the summary of a closed shift."""
        self._tick_clock()
        shift = state.shift
        self.shift_label.setVisible(shift is not None)
        if shift is not None:
            self.shift_label.setText(shift_text(shift))
            colour = "background:#ffb020;color:black;border-radius:8px;" if shift["overdue"] else ""
            self.shift_label.setStyleSheet(f"padding:2px 8px;{colour}")
        self.close_shift_button.setEnabled(
            bool(shift and shift["boxes"]) and not self._is_stale and not self._is_busy)
        overlay = self.shift_overlay
        if state.shift_closed is not None:
            overlay.show_summary(state.shift_closed, state.login_required, state.reduce_motion)
            overlay.raise_()
        elif overlay.summary is not None or (overlay.isVisible() and state.locked):
            overlay.summary = None
            overlay.hide()

    def _ask_close_shift(self) -> None:
        if self._state is not None and self._state.shift is not None:
            self.side_panel.hide()
            self.shift_overlay.ask(self._state.shift)

    def _build_counter_row(self) -> QWidget:
        """Pack count and progress; on the small display the chip strip replaces it."""
        self.count_label = QLabel()
        self.count_label.setFont(theme.font(22, bold=True))
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(22)
        self.counter_bar = QWidget()
        row = QHBoxLayout(self.counter_bar)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.count_label)
        row.addWidget(self.progress_bar, 1)
        return self.counter_bar

    def _build_side_panel(self) -> None:
        """Every carton action sits in the drawer; only a thin edge tab shows on the screen."""
        self.allow_button = make_button("Allow weight", two_lines=True)
        self.allow_button.hide()
        self.loose_button = make_button("Loose count (shift end)", two_lines=True)
        self.close_shift_button = make_button("Close shift")
        self.close_shift_button.clicked.connect(self._ask_close_shift)
        self.close_early_button = make_button("Close early (supervisor)", two_lines=True)
        self.void_button = make_button("Void carton (supervisor)", two_lines=True)
        self.accept_box_button = make_button("Accept box (supervisor)", two_lines=True)
        self.accept_box_button.hide()
        self.reprint_button = make_button("Reprint label (supervisor)", two_lines=True)
        self.skip_label_button = make_button("Label done by hand")
        self.connect_button = make_button("Connect device")
        self.connect_button.clicked.connect(self._open_devices)
        self.connect_button.hide()
        self.reprint_button.clicked.connect(self._reprint)
        self.accept_box_button.clicked.connect(self._open_reasons)
        self.allow_button.clicked.connect(self._open_pack_reasons)
        self.loose_button.clicked.connect(self._open_loose)
        self.close_early_button.clicked.connect(lambda: self._ask("close_partial"))
        self.void_button.clicked.connect(lambda: self._ask("void"))
        self.skip_label_button.clicked.connect(lambda: self._ask("skip_label"))
        self.panel_tab = QPushButton("\u2039", self)
        self.panel_tab.setObjectName("panelTab")
        self.panel_tab.setFont(theme.font(20, bold=True))
        self.panel_tab.clicked.connect(self._open_panel)
        self.side_panel = SidePanel(self)
        for button in (
            self.allow_button,
            self.loose_button,
            self.close_shift_button,
            self.close_early_button,
            self.void_button,
            self.accept_box_button,
            self.reprint_button,
            self.skip_label_button,
            self.connect_button,
        ):
            self.side_panel.add_action(button)
        self.loose_button.setVisible(SHOW_LOOSE_COUNT)
        self.close_early_button.setVisible(SHOW_CLOSE_EARLY)

    def _open_panel(self) -> None:
        if self._state is not None and not self._is_stale and not self._blocking_overlay():
            self.side_panel.open()

    def _blocking_overlay(self) -> bool:
        """A dialog or full screen that the drawer must never cover."""
        return any(overlay.isVisible() for overlay in (
            self.item_overlay, self.loose_overlay, self.label_overlay, self.reason_overlay, self.confirmation_overlay,
            self.devices_overlay, self.supervisor_overlay, self.login_overlay, self.shift_overlay,
            self.stale_overlay, self.connecting_overlay,
        ))

    def _print_full_carton(self, state: StationState) -> None:
        """A full carton closes and prints by itself, and asks again if the close did not happen."""
        if not self._allowed_actions(state)["close_carton"]:
            self._auto_closed = None
            return
        carton = (state.carton_code, state.pack_count)
        if self._is_busy or self._is_locked():
            return
        now = time.monotonic()
        if self._auto_closed == carton and now - self._auto_closed_at < AUTO_CLOSE_RETRY_S:
            return
        self._auto_closed, self._auto_closed_at = carton, now
        self._send("close_carton")

    def _apply_width_mode(self) -> None:
        """Packet table beside the weight on a large display, chip strip below it on 800x480."""
        is_wide = self.width() >= theme.WIDE_BREAKPOINT
        if is_wide == self.is_wide:
            return
        self.is_wide = is_wide
        self.packet_table.setVisible(is_wide)
        self.counter_bar.setVisible(is_wide)
        self.packet_strip.setVisible(not is_wide)
        self.item_button.setFixedWidth(ITEM_BUTTON_WIDTH[is_wide])
        self.devices_overlay.set_wide(is_wide)
        self._apply_status_font()

    def _apply_status_font(self) -> None:
        """Two long lines (the wrong-box hint) get a smaller font so they still fit."""
        size = 20 if self.is_wide else 18
        if SUPERVISOR_BOX_HINT in self.status_label.text():
            size -= 5
        wanted = theme.font(size, bold=True)
        if self.status_label.font().pointSizeF() != wanted.pointSizeF():
            self.status_label.setFont(wanted)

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

    def _build_reasons(self) -> None:
        """Touch list of the fixed override reasons (the station has no keyboard)."""
        self.reason_overlay = Overlay(self)
        self.reason_overlay.layout_.setContentsMargins(24, 12, 24, 12)
        layout = self.reason_overlay.layout_
        layout.setSpacing(8)
        self.reason_title = make_label(20, bold=True)
        self.reason_title.setText(REASON_TITLE)
        layout.addWidget(self.reason_title, 1)
        self._reason_command = "accept_box"
        self.reason_buttons = []
        for reason in OVERRIDE_REASONS:
            button = make_button(reason, 18)
            button.clicked.connect(
                lambda _checked=False, chosen=button: self._choose_reason(chosen.text())
            )
            self.reason_buttons.append(button)
            layout.addWidget(button)
        self.reason_cancel_button = make_button("Cancel", 18)
        self.reason_cancel_button.setObjectName("cancel")
        self.reason_cancel_button.clicked.connect(self.reason_overlay.hide)
        layout.addWidget(self.reason_cancel_button)

    def _build_loose_overlay(self) -> None:
        """Weigh the loose packs, then the loose pieces, at the end of a shift."""
        self.loose_overlay = Overlay(self)
        self.loose_overlay.layout_.setContentsMargins(24, 12, 24, 12)
        layout = self.loose_overlay.layout_
        layout.setSpacing(10)
        self.loose_title = make_label(22, bold=True)
        self.loose_weight = make_label(48, bold=True)
        self.loose_save_button = make_button("Save", 20)
        self.loose_none_button = make_button("None", 18)
        self.loose_cancel_button = make_button("Cancel", 18)
        self.loose_cancel_button.setObjectName("cancel")
        self.loose_save_button.clicked.connect(lambda: self._take_loose(self._state.weight_g))
        self.loose_none_button.clicked.connect(lambda: self._take_loose(0))
        self.loose_cancel_button.clicked.connect(self._cancel_loose)
        for widget in (self.loose_title, self.loose_weight, self.loose_save_button,
                       self.loose_none_button, self.loose_cancel_button):
            layout.addWidget(widget)
        self._loose_weights: list[int] | None = None

    def _open_loose(self) -> None:
        if self._is_busy or self._state is None or self._state.box is not None:
            return
        self._loose_weights = []
        self._send("loose_begin")
        self._refresh_loose(self._state)
        self.loose_overlay.show()
        self.loose_overlay.raise_()

    def _take_loose(self, grams: int | None) -> None:
        if self._loose_weights is None or grams is None or self._is_busy:
            return
        self._loose_weights.append(max(0, grams))
        if len(self._loose_weights) < 2:
            self._refresh_loose(self._state)
            return
        packs_g, pieces_g = self._loose_weights
        self._close_loose()
        self._send("save_loose", packs_g=packs_g, pieces_g=pieces_g)

    def _cancel_loose(self) -> None:
        self._close_loose()
        self._send("loose_cancel")

    def _close_loose(self) -> None:
        self._loose_weights = None
        self.loose_overlay.hide()

    def _refresh_loose(self, state: StationState) -> None:
        if self._loose_weights is None:
            return
        what = ("packs", "pieces")[len(self._loose_weights)]
        self.loose_title.setText(f"Put the loose {what} on the scale")
        self.loose_weight.setText(weight_text(state.weight_g))
        self.loose_save_button.setText(f"Save loose {what}")
        self.loose_save_button.setEnabled((state.weight_g or 0) > 0)
        self.loose_none_button.setText(f"No loose {what}")

    def _open_reasons(self) -> None:
        state = self._state
        if state is None or self._is_busy or not self._allowed_actions(state)["accept_box"]:
            return
        self._override_weight_g = state.box["steady_g"]
        self._show_reasons("accept_box", REASON_TITLE, OVERRIDE_REASONS)

    def _open_pack_reasons(self) -> None:
        state = self._state
        if state is None or self._is_busy or not self._allowed_actions(state)["allow_weight"]:
            return
        self._override_weight_g = state.allow_weight_g
        self._show_reasons("allow_weight", PACK_REASON_TITLE, PACK_REASONS)

    def _show_reasons(self, command: str, title: str, reasons: tuple[str, ...]) -> None:
        self._reason_command = command
        self.reason_title.setText(title)
        for button, reason in zip(self.reason_buttons, reasons, strict=True):
            button.setText(reason)
        self.reason_overlay.show()
        self.reason_overlay.raise_()

    def _choose_reason(self, reason: str) -> None:
        self.reason_overlay.hide()
        self._override_reason = reason
        self._ask(self._reason_command)

    def _refresh_reasons(self, state: StationState) -> None:
        command = self._reason_command
        if self.reason_overlay.isVisible() and not self._is_still_allowed(command, state):
            self.reason_overlay.hide()
            self._show_notice(NO_LONGER_AVAILABLE)

    def _build_item_list(self) -> None:
        """Touch list of the station's items; a choice still needs a confirmation."""
        self.item_overlay = Overlay(self)
        self.item_overlay.layout_.setContentsMargins(24, 12, 24, 12)
        title = make_label(20, bold=True)
        title.setText("Choose the item for the next carton")
        self.item_list = ItemList()
        self.item_cancel_button = make_button("Cancel", 18)
        self.item_cancel_button.setObjectName("cancel")
        self.item_cancel_button.clicked.connect(self.item_overlay.hide)
        layout = self.item_overlay.layout_
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(self.item_list, 1)
        layout.addWidget(self.item_cancel_button)

    @property
    def item_choices(self):
        return self.item_list.choices

    def _open_item_list(self) -> None:
        state = self._state
        if state is None or not self._allowed_actions(state)["select_item"] or self._is_busy:
            return
        self._fill_item_list(state)
        self.item_overlay.show()
        self.item_overlay.raise_()
        self.item_list.verticalScrollBar().setValue(0)

    def _fill_item_list(self, state: StationState) -> None:
        listed = (tuple(tuple(sorted(entry.items())) for entry in state.items), state.active_item)
        if listed != self._listed_items:
            self._listed_items = listed
            self.item_list.set_items(state.items, state.active_item, self._choose_item)

    def _choose_item(self, item: str) -> None:
        self.item_overlay.hide()
        if self._state is None or item == self._state.active_item:
            return
        self._pending_item = item
        self._ask("select_item")

    def _update_item_button(self, state: StationState, is_idle: bool) -> None:
        """Shown only when the station has more than one item; off while a carton is open."""
        is_shown = len(state.items) > 1
        self.item_button.setVisible(is_shown)
        if not is_shown:
            self.item_overlay.hide()
            return
        entry = active_entry(state)
        name = (entry["item_name"] or entry["item"]) if entry else state.item_name
        self.item_button.set_item(name, state.item_switch_blocked or CHANGE_HINT)
        allowed = self._allowed_actions(state)["select_item"]
        self.item_button.setEnabled(allowed and is_idle)
        if self.item_overlay.isVisible():
            if allowed and not self._is_stale:
                self._fill_item_list(state)
            else:
                self.item_overlay.hide()
                self._show_notice(NO_LONGER_AVAILABLE)

    def _build_stale(self) -> None:
        self.stale_overlay = Overlay(self)
        self.stale_text = make_label(28, bold=True)
        self.stale_text.setText("Station not responding")
        self.stale_overlay.layout_.addWidget(self.stale_text)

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
        self._client.reply_received.connect(self._on_reply)

    def _on_connection_changed(self, is_connected: bool) -> None:
        if not is_connected:
            self.label_overlay.reset()
            self.login_overlay.reset()
            self.supervisor_overlay.hide()
            self.item_overlay.hide()
            self.reason_overlay.hide()
            self.devices_overlay.hide()
            self._dismiss_confirmation()
            self._end_refresh()
            self._release_busy()
            self._clear_stale()
            self.stale_timer.stop()
            self.connecting_overlay.show()

    def _on_state_overdue(self) -> None:
        """No state line for stale_milliseconds: block the screen rather than show old data."""
        if self.connecting_overlay.isVisible():
            return
        self.item_overlay.hide()
        self.reason_overlay.hide()
        self.devices_overlay.hide()
        self.supervisor_overlay.hide()
        self._dismiss_confirmation()
        self._is_stale = True
        self.stale_overlay.show()
        self.stale_overlay.raise_()
        if self._state:
            self._update_buttons(self._state)

    def _clear_stale(self) -> None:
        self._is_stale = False
        self.stale_overlay.hide()

    def _show_notice(self, text: str) -> None:
        self.notice_label.setText(text)
        self.notice_timer.start(self.notice_milliseconds)

    def show_state(self, state: StationState) -> None:
        """Render a state snapshot from the service."""
        self._state = state
        self.connecting_overlay.hide()
        self._clear_stale()
        self.stale_timer.start(self.stale_milliseconds)
        self._is_awaiting_state = False
        if not self.busy_timer.isActive():
            self._is_busy = False
        self._apply_background(self._background_for(state))
        self._fill_labels(state)
        self._update_buttons(state)
        try:
            self.label_overlay.apply(state)
        except Exception:
            LOGGER.exception("Label overlay failed; showing still pictures")
            self.label_overlay.fall_back()
        if self.label_overlay.isVisible():
            self.item_overlay.hide()
        self._refresh_reasons(state)
        self._refresh_confirmation()
        if self.devices_overlay.isVisible() and not is_supervisor_view(state):
            self.devices_overlay.hide()  # the supervisor logged out, or login was switched on
        self.devices_overlay.update_state(state)
        self._update_login(state)
        self._show_shift(state)
        self._check_devices_at_start(state)
        if self._blocking_overlay():
            self.side_panel.hide()
        self._print_full_carton(state)

    # --- operator login ------------------------------------------------------------------------

    def _update_login(self, state: StationState) -> None:
        """Login screen while nobody is logged in; the operator chip and Log out otherwise."""
        is_locked = state.login_required and state.locked
        self.login_overlay.update_state(state)
        if is_locked:
            if not self.login_overlay.isVisible():
                self.item_overlay.hide()
                self.reason_overlay.hide()
                self.devices_overlay.hide()
                self.supervisor_overlay.hide()
                self._dismiss_confirmation()
                self.login_overlay.reset()
                self.login_overlay.show()
            self.login_overlay.raise_()
        elif self.login_overlay.isVisible():
            self.login_overlay.hide()
            self.login_overlay.reset()
        operator = state.operator if state.login_required else None
        self.operator_button.setVisible(operator is not None)
        # 800 px wide: the operator chip takes the config age's place (Refresh stays).
        self.config_label.setVisible(operator is None or bool(self.is_wide))
        if operator is not None:
            is_supervisor = operator.get("role") == "Supervisor"
            if self._logout_asked_at is not None:
                hint = CONFIRM_LOG_OUT_HINT
            else:
                hint = SUPERVISOR_LOG_OUT_HINT if is_supervisor else LOG_OUT_HINT
            self.operator_button.set_item(operator.get("name", ""), hint)
            self.operator_button.setEnabled(not self._is_stale)
        else:
            self._logout_asked_at = None
        if self.supervisor_overlay.isVisible():
            if self._supervisor_action_allowed(state):
                self.supervisor_overlay.update_state(state)
            else:
                self.supervisor_overlay.hide()
                self._show_notice(NO_LONGER_AVAILABLE)

    def _is_locked(self) -> bool:
        state = self._state
        return state is not None and state.login_required and state.locked

    def _log_in(self, operator_id: str, pin: str) -> None:
        self._client.send_command("login", operator_id=operator_id, pin=pin)

    def _log_out(self) -> None:
        """The first tap asks; a second tap within LOG_OUT_CONFIRM_S logs out."""
        asked_at, now = self._logout_asked_at, self._clock()
        if asked_at is not None and now - asked_at <= LOG_OUT_CONFIRM_S:
            self._cancel_log_out()
            self._client.send_command("logout")
            return
        self._logout_asked_at = now
        self.logout_timer.start(self.logout_confirm_milliseconds)
        self._refresh_operator_chip()

    def _cancel_log_out(self) -> None:
        self.logout_timer.stop()
        self._logout_asked_at = None
        self._refresh_operator_chip()

    def _refresh_operator_chip(self) -> None:
        if self._state is not None:
            self._update_login(self._state)

    def _on_badge(self, code: str) -> None:
        """A scanned badge confirms a pending supervisor action, or logs its owner in."""
        state = self._state
        if state is None or not state.login_required:
            return
        overlay = self.supervisor_overlay
        if overlay.isVisible() and overlay.command:
            command, fields = overlay.command, overlay.fields
            overlay.hide()
            self._send_confirmed(command, {**fields, "supervisor_badge": code})
            return
        self._client.send_command("login_badge", code=code)

    def _on_touch(self) -> None:
        state = self._state
        if state is not None and state.login_required and state.operator and self._activity.is_due():
            self._client.send_command("activity")

    def _needs_supervisor(self, command: str | None) -> bool:
        """A supervisor-only command while an operator (not a supervisor) is logged in."""
        state = self._state
        if state is None or command not in SUPERVISOR_COMMANDS or is_supervisor_view(state):
            return False
        return command != "reprint" or is_printed_reprint(state)

    def _is_still_allowed(self, command: str, state: StationState) -> bool:
        """An override already under way stays open for the whole box step: a steady reading
        that wavers while the supervisor comes is checked again by the service."""
        if command == "accept_box":
            return state.box is not None
        return self._allowed_actions(state)[command]

    def _supervisor_action_allowed(self, state: StationState) -> bool:
        command = self.supervisor_overlay.command
        if command == "set_device":
            return self.devices_overlay.isVisible()
        return command in SUPERVISOR_COMMANDS and self._is_still_allowed(command, state)

    def _ask_supervisor(self, command: str, fields: dict) -> None:
        state = self._state
        self.supervisor_overlay.open(command, fields, supervisor_title(command, fields, state), state)

    def _supervisor_confirmed(self, operator_id: str, pin: str) -> None:
        overlay = self.supervisor_overlay
        command, fields = overlay.command, overlay.fields
        overlay.hide()
        if command:
            self._send_confirmed(command, {**fields, "supervisor_id": operator_id, "supervisor_pin": pin})

    def _send_confirmed(self, command: str, fields: dict) -> None:
        """A supervisor-confirmed command; a device change goes back through the Devices dialog."""
        if command == "set_device":
            self.devices_overlay.send_confirmed(fields)
        else:
            self._send(command, **fields)

    def _check_devices_at_start(self, state: StationState) -> None:
        """Open the Devices dialog once at start when a real device is missing; never in simulation,
        and only for a supervisor (or with login off): operators never reach the devices."""
        if self._devices_checked or not state.devices or not is_supervisor_view(state):
            return
        # Only a dialog that really opened uses up the one automatic opening.
        self._devices_checked = not needs_attention(state.devices) or self._open_devices()

    def _open_devices(self) -> bool:
        """The Devices dialog; the icons stay as status for an operator but open nothing."""
        if self._state is None or self._is_stale or self.connecting_overlay.isVisible():
            return False
        if self._is_locked() or not is_supervisor_view(self._state):
            return False
        self.item_overlay.hide()
        self.devices_overlay.open()
        return True

    def _background_for(self, state: StationState) -> str:
        if state.verdict == "scale_unavailable":
            return theme.SCALE_FAULT
        if state.is_carton_closed:
            return theme.CLOSED
        if state.remove_pack and state.verdict != "scale_unavailable":
            return theme.GREEN
        return BACKGROUNDS.get(state.verdict, theme.GREY)

    def _apply_background(self, colour: str) -> None:
        """Restyle only when the colour changes: a restyle redraws the whole window (slow on
        the Pi), and a state arrives ten times a second."""
        self.background = colour
        if colour == self._styled_background:
            return
        self._styled_background = colour
        self.setStyleSheet(theme.stylesheet(colour))

    def _fill_labels(self, state: StationState) -> None:
        self.status_label.setText(status_text(state))
        self._apply_status_font()
        self.weight_label.setText(weight_text(state.weight_g))
        self._fill_tick(state)
        is_opening = state.opening_loose is not None and state.pack_count == 0
        text = opening_loose_text(state.opening_loose) if is_opening else range_text(state)
        if state.job_card and text:
            text += f"\nJob card {state.job_card}"
        self.range_label.setText(text)
        self._fill_hold_bar(state)
        self.sync_label.setText(sync_text(state))
        self._refresh_loose(state)
        self.sync_label.setVisible(bool(self.sync_label.text()))
        self.config_label.setText(config_age_text(state.config_age_s))
        if not self.notice_timer.isActive():
            notice = f"{state.item_notice}{NOTICE_HINT}" if state.item_notice else ""
            self.notice_label.setText(self._one_line(self.notice_label, notice))
        self.scale_icon.set_fault(state.verdict == "scale_unavailable")
        self.printer_icon.set_fault(bool(state.printer_error))
        self.printer_icon.set_badge(state.labels_queued)
        for packets in (self.packet_table, self.packet_strip):
            packets.set_packs(
                state.pack_weights_g, state.packs_per_carton, waiting_text(state), state.qty
            )
        shown_count = state.packs_per_carton if state.is_carton_closed else state.pack_count
        self.count_label.setText(pieces_text(shown_pack_count(state), state.qty))
        self.progress_bar.setRange(0, max(state.packs_per_carton, 1))
        self.progress_bar.setValue(shown_count)

    def _fill_tick(self, state: StationState) -> None:
        """The tick takes the weight's place while there is something counted to take off."""
        is_tick = is_take_off(state)
        is_packing = not is_tick and state.verdict == "box_empty"
        self.box_packing.reduce_motion = state.reduce_motion
        if is_tick != self.tick_mark.isHidden() and is_packing != self.box_packing.isHidden():
            return
        # Hide before showing, so two of them never share the room for a moment.
        pictures = ((self.weight_label, not (is_tick or is_packing)), (self.tick_mark, is_tick),
                    (self.box_packing, is_packing))
        for widget, is_shown in sorted(pictures, key=lambda picture: picture[1]):
            widget.setVisible(is_shown)

    def _fill_hold_bar(self, state: StationState) -> None:
        """The hold bar fills while a reading holds inside the window."""
        total = state.hold_total_ms
        is_holding = state.verdict in HOLD_VERDICTS and total > 0 and not is_take_off(state)
        self.hold_bar.setVisible(is_holding)
        if is_holding:
            self.hold_bar.setRange(0, total)
            self.hold_bar.setValue(max(0, min(total - state.hold_remaining_ms, total)))

    def _on_notice_tapped(self) -> None:
        """Tapping the fallback notice hides it (it stays until then or the carton closes)."""
        state = self._state
        if state is None or not state.item_notice or self.notice_timer.isActive():
            return
        self._client.send_command("dismiss_notice")

    def _one_line(self, label: QLabel, text: str) -> str:
        """Text shortened to one line of the label, keeping its end ("... now packing X")."""
        width = (label.width() if label.width() > 1 else self.width()) - 8
        return elide_keeping_end(text, QFontMetrics(label.font()), max(width, 100))

    def _allowed_actions(self, state: StationState) -> dict[str, bool]:
        has_scale = state.verdict != "scale_unavailable"
        is_open = state.pack_count > 0 and not state.is_carton_closed and has_scale
        is_full = state.verdict == "carton_full" and not state.is_carton_closed and has_scale
        in_box_step = state.box is not None
        return {
            "close_carton": is_full and not in_box_step,
            "close_partial": is_open and not is_full and not in_box_step,
            # A void needs no reading: a box step whose scale died can still be ended.
            "void": is_open or in_box_step,
            "reprint": (
                state.is_carton_closed or state.can_reprint or bool(state.printer_error)
            ) and not in_box_step,
            "skip_label": state.is_label_unprinted,
            "select_item": len(state.items) > 1 and state.item_switch_blocked is None,
            "accept_box": in_box_step and state.box.get("steady_g") is not None and has_scale,
            "allow_weight": state.allow_weight_g is not None and not in_box_step and has_scale,
        }

    def _update_buttons(self, state: StationState) -> None:
        allowed = self._allowed_actions(state)
        is_idle = not self._is_busy and not self._is_stale
        self.operator_button.setEnabled(not self._is_stale)
        for button in (self.close_early_button, self.void_button):
            button.setVisible(not allowed["skip_label"])
        if state.box is not None or not SHOW_CLOSE_EARLY:
            self.close_early_button.hide()
        self.skip_label_button.setVisible(allowed["skip_label"])
        self.skip_label_button.setEnabled(allowed["skip_label"] and is_idle)
        self.close_early_button.setEnabled(allowed["close_partial"] and is_idle)
        self.void_button.setEnabled(allowed["void"] and is_idle)
        self.allow_button.setVisible(state.allow_left is not None)
        if state.allow_left is not None:
            self.allow_button.setText(allow_button_text(state))
        self.allow_button.setEnabled(allowed["allow_weight"] and is_idle)
        self.accept_box_button.setVisible(allowed["accept_box"])
        self.accept_box_button.setEnabled(allowed["accept_box"] and is_idle)
        self.reprint_button.setText(reprint_button_text(state))
        self.reprint_button.setVisible(allowed["reprint"])
        is_used_up = state.reprints_left == 0 and not state.is_label_unprinted
        self.reprint_button.setEnabled(allowed["reprint"] and is_idle and not is_used_up)
        self.refresh_button.setEnabled(is_idle and not self._is_refreshing)
        self.refresh_button.setText("Refreshing..." if self._is_refreshing else "Refresh")
        self.login_overlay.set_refreshing(self._is_refreshing, enabled=not self._is_busy)
        self._update_item_button(state, is_idle)
        is_missing = needs_attention(state.devices) or (
            state.verdict == "scale_unavailable" and scale_is_real(state.devices)
        )
        is_supervisor = is_supervisor_view(state)
        self.connect_button.setVisible(is_missing and is_supervisor)
        self.connect_button.setEnabled(not self._is_stale)
        self.label_overlay.set_actions(
            can_retry=allowed["reprint"] and is_idle, can_skip=allowed["skip_label"] and is_idle
        )
        self.label_overlay.set_setup_allowed(is_supervisor)

    def _refresh_config(self) -> None:
        """Ask the station to pull the item config now; weighing never waits for it."""
        if self._is_busy or self._is_refreshing:
            return
        self._is_refreshing = True
        self._refresh_is_alone = True
        self.refresh_timer.start(self.refresh_milliseconds)
        self._send("refresh_config")

    def _end_refresh(self) -> None:
        self._is_refreshing = False
        self.refresh_timer.stop()
        if self._state:
            self._update_buttons(self._state)

    def _on_reply(self, reply: dict) -> None:
        """A refresh ends with its own reply, or with a refusal when nothing else was sent.

        Device command replies go to the Devices dialog.
        """
        if reply.get("cmd") in DEVICE_COMMANDS:
            self.devices_overlay.handle_reply(reply)
            return
        if reply.get("cmd") in ("login", "login_badge"):
            if self.login_overlay.isVisible():
                self.login_overlay.handle_reply(reply)
            return
        if not self._is_refreshing:
            return
        if reply.get("ok") and "refreshed" in reply:
            self._end_refresh()
            if not reply["refreshed"]:
                self._show_notice(REFRESH_FAILED)
                self.login_overlay.show_refresh_failed()
        elif not reply.get("ok") and self._refresh_is_alone:
            self._end_refresh()
            self._show_notice(f"Config not refreshed - {reply.get('error', 'Command failed')}")
            self.login_overlay.show_refresh_failed()

    def _send(self, command: str, **fields) -> None:
        if self._is_busy:
            return
        if command != "refresh_config":
            self._refresh_is_alone = False
        self._is_busy = True
        self._is_awaiting_state = True
        self.notice_label.setText("")
        self.busy_timer.start(self.busy_milliseconds)
        if self._state:
            self._update_buttons(self._state)
        self._client.send_command(command, **fields)

    def _reprint(self) -> None:
        """Print label (an unprinted label) goes straight out; a printed one needs a supervisor."""
        if self._needs_supervisor("reprint"):
            if not self._is_busy:
                self._ask_supervisor("reprint", {})
            return
        self._send("reprint")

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
        chosen = next((entry for entry in state.items if entry["item"] == self._pending_item), None)
        is_gone = self._pending_command == "select_item" and chosen is None
        if not self._is_still_allowed(self._pending_command, state) or is_gone:
            self._dismiss_confirmation()
            self._show_notice(NO_LONGER_AVAILABLE)
            return
        if self._pending_command == "select_item":
            text = switch_text(chosen)
        elif self._pending_command == "accept_box":
            # The reading confirmed is the steady one on screen; it follows a new steady
            # reading and keeps the last one while the reading moves.
            self._override_weight_g = state.box.get("steady_g") or self._override_weight_g
            text = override_confirmation_text(state, self._override_weight_g)
        elif self._pending_command == "allow_weight":
            self._override_weight_g = state.allow_weight_g or self._override_weight_g
            text = allow_confirmation_text(state, self._override_weight_g)
        else:
            text = confirmation_text(self._pending_command, state, self._confirmation_step)
        self.confirmation_text.setText(text)
        self.confirmation_overlay.show()
        self.confirmation_overlay.raise_()

    def _confirm(self) -> None:
        command = self._pending_command
        if command == "skip_label" and self._confirmation_step == 1:
            self._confirmation_step = 2
            self._refresh_confirmation()
            return
        fields = self._command_fields(command)
        self._dismiss_confirmation()
        if self._needs_supervisor(command):
            self._ask_supervisor(command, fields)
        elif command:
            self._send(command, **fields)

    def _command_fields(self, command: str | None) -> dict:
        if command == "select_item":
            return {"item": self._pending_item}
        if command in ("accept_box", "allow_weight"):
            return {"reason": self._override_reason, "weight_g": self._override_weight_g}
        return dict(COMMAND_FIELDS.get(command, {}))

    def _dismiss_confirmation(self) -> None:
        self._pending_command = None
        self._pending_item = None
        self._override_reason = None
        self._confirmation_step = 1
        self.confirmation_overlay.hide()


COMMAND_FIELDS = {"skip_label": {"reason": SKIP_REASON}, "void": {"reason": VOID_REASON}}


def confirmation_text(command: str, state: StationState, step: int = 1) -> str:
    """Question shown before a destructive carton action, with the real count."""
    if command == "skip_label":
        return skip_label_text(state.carton_code, step)
    if command == "close_partial":
        return (
            f"Close this carton with only {state.pack_count} of {state.packs_per_carton} packs?"
            "\nThe label will show the real count."
        )
    noun = "pack" if state.pack_count == 1 else "packs"
    return f"Void this carton?\nThe {state.pack_count} {noun} counted will be discarded."


def override_confirmation_text(state: StationState, weight_g: int | None = None) -> str:
    """Question before a supervisor accepts a box outside its window, with the reading that
    goes on the label (the steady reading on screen unless weight_g is given).

    A steady reading that keeps crossing the window edge is offered inside the window too;
    then the box is at the edge, not some grams light or heavy."""
    expected = state.box["expected_g"]
    weight = state.box.get("steady_g") if weight_g is None else weight_g
    difference = round(weight - expected)
    if difference == 0 or abs(difference) <= state.box.get("tolerance_g", 0):
        verdict = "at the edge of the accepted range"
    else:
        verdict = f"{abs(difference)} g {'heavy' if difference > 0 else 'light'}"
    wanted = f"Expected {weight_text(expected)}"
    if state.box.get("is_fixed"):
        low, high = state.box["min_g"], state.box["max_g"]
        wanted = f"Accepted {weight_text(low)} - {weight_text(high)}"
        if weight < low:
            verdict = f"{round(low - weight)} g light"
        elif weight > high:
            verdict = f"{round(weight - high)} g heavy"
    return (
        f"Accept this box at {weight_text(weight)}?"
        f"\n{wanted} - the box is {verdict}."
        f"\nThe label will print {weight_text(weight)}."
    )


def allow_confirmation_text(state: StationState, weight_g: int) -> str:
    left = state.allow_left or 0
    return (
        f"Count this pack at {weight_text(weight_g)}?"
        f"\nTarget {weight_text(state.target_g)} - outside the accepted range."
        f"\n{left} allowed {'pack' if left == 1 else 'packs'} left on roll {state.roll_batch}."
    )


def supervisor_title(command: str, fields: dict, state: StationState) -> str:
    """What the supervisor is asked to confirm, in the supervisor overlay's title."""
    if command == "set_device":
        choice = describe(DeviceChoice(fields.get("kind"), fields.get("port")))
        return f"Change the {fields.get('device')} to {choice}"
    code = unbroken(state.carton_code)
    if command == "allow_weight":
        return f"Allow a pack of {weight_text(fields.get('weight_g'))}"
    if command == "accept_box":
        return f"Accept the box at {weight_text(fields.get('weight_g'))}"
    if command == "close_partial":
        return f"Close the carton early ({state.pack_count} of {state.packs_per_carton} packs)"
    if command == "void":
        noun = "pack" if state.pack_count == 1 else "packs"
        return f"Void the carton ({state.pack_count} {noun})"
    if command == "reprint":
        return f"Reprint label {code}"
    return f"Skip label {code}"  # short: a long carton code must not wrap the title to 3 lines


def skip_label_text(carton_code: str | None, step: int) -> str:
    """Two questions before a carton is left without a printed label."""
    if step == 1:
        return (
            f"The label for carton {carton_code} did not print."
            "\nSkip it only if you will label this carton by hand."
        )
    return (
        f"Are you sure?\nCarton {carton_code} will have NO label."
        "\nLabel it by hand before it leaves."
    )
