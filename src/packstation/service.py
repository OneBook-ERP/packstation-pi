"""The station service: one polling step at a time, with labels and carton state in the store.

The pack count shown and stored always comes from the store. When a half-built carton is
resumed after a restart, the counter is built with only the remaining packs so that its own
count merely limits acceptance; it is rebuilt (primed with the last reading) whenever a carton
closes or is voided.
"""

import contextlib
import itertools
import json
import logging
import math
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import UTC, datetime, timedelta
from importlib.metadata import PackageNotFoundError, version

from packstation.config import StationConfig
from packstation.devices import (
    KINDS,
    PRINTER,
    SCALE,
    SCAN_SECONDS,
    SIMULATED,
    DeviceChoice,
    DeviceSetup,
    PairingTimedOut,
    describe,
    list_ports,
    make_test_label,
    printer_status,
    save_choice,
    scale_status,
    validate_choice,
)
from packstation.operators import CachedOperator, LoginManager, LoginRefused
from packstation.printing.label import LabelContent
from packstation.printing.transport import PrinterError, PrinterTransport, SimulatedPrinter
from packstation.printing.tspl import render_tspl
from packstation.printing.zpl import render_zpl
from packstation.scale.base import Scale
from packstation.scale.simulated import SimulatedScale
from packstation.shifts import shift_at, shift_start
from packstation.store import (
    BoxOverride,
    CartonRecord,
    CartonStore,
    JournalEvent,
    PackOverride,
    complete_item_config,
    config_value,
)
from packstation.weighing import (
    EMPTY_BELOW_G,
    BoxWeigher,
    PackCounter,
    State,
    Verdict,
    settings_problem,
)

LOGGER = logging.getLogger(__name__)
NO_CONFIGURATION_MESSAGE = "No station configuration yet"
PRINTER_BUSY_MESSAGE = "Printer is busy"
SKIP_REASON_LIMIT = 200
SWITCH_REFUSED_MESSAGE = "Finish the open carton first"
SWITCH_BLOCKED_BY_CARTON = "Finish the carton to switch"
PAIRING_COMMANDS = frozenset({"pairing_pin", "pairing_cancel"})
DEVICE_COMMANDS = frozenset({"devices", "test_device", "set_device", "scan_devices"}) | PAIRING_COMMANDS
LOGIN_COMMANDS = frozenset({"login", "login_badge", "logout"})
# What works on the login screen: logging in, looking at the devices, and pulling the operators.
COMMANDS_WHILE_LOCKED = LOGIN_COMMANDS | frozenset(
    {"activity", "devices", "refresh_config", "sim_weight", "dismiss_shift"}
)
# Checked in the service (spec 4.4): a logged-in supervisor, or a supervisor's PIN or badge sent
# with the command. A reprint of a printed label is checked too (see _needs_supervisor).
SUPERVISOR_COMMANDS = frozenset({"close_partial", "void", "accept_box", "skip_label", "allow_weight",
                                 "scan_devices", "test_device", "set_device", "pairing_pin",
                                 "pairing_cancel"})
OVERRIDE_REASONS = ("Different carton or cover used", "Box damaged or wet",
                    "Packs re-checked by hand", "Other - supervisor will explain")
PACK_REASONS = ("Material variation", "Foil thickness differs", "Packs checked by hand",
                "Other - supervisor will explain")
NO_ROLL = "No roll is open on this machine"
NO_ALLOWED_PACKS = "No allowed packs left on this roll"
PACK_NOT_OFFERED = "The pack is not steady, or too far outside the range"
LOOSE_MESSAGE = "Weighing loose stock - packs are not counted"
FORGOTTEN_SHIFT = timedelta(hours=1)  # past its end, the next login closes a shift
NO_BOXES_IN_SHIFT = "No boxes in this shift yet"
PRINT_RETRY_S = 10.0  # between tries of a label that waits for the printer
LOOSE_TIMEOUT_S = 300.0
LOOSE_LIMIT_G = 1_000_000
NO_JOB_CARD = "No job card is running on this machine - start a roll on the Roll Desk"
BOX_NOT_WAITING = "No box is waiting to be weighed"
BOX_NOT_STEADY = "The box is not steady on the scale - wait, then try again"
BOX_CHANGED = "The weight changed - check the box and confirm again"
OVERRIDE_NEEDS_REASON = "A reason is required to accept the box"
OVERRIDE_REASON_TOO_LONG = "The reason is too long (at most 200 characters)"
LOGIN_OFF_NOTICE = "Login is off: supervisor actions need no confirmation"
LOG_IN_FIRST = "Log in first"
LOGIN_MESSAGE = "Log in to start packing - packs are not counted"
LOGIN_BOX_MESSAGE = "Log in to weigh the box - the carton is kept"
NO_OPERATORS_MESSAGE = "No operators loaded - connect to ERP once"
NO_OPERATORS_HERE_MESSAGE = "No operators are set up for this station in ERPNext"
SUPERVISOR_NEEDED = "A supervisor must confirm this"
SIMULATION_ONLY = "Only on a station started in simulation mode"
VOID_REASON = "Voided at the station"
NO_SCALE_READING = "No reading from the scale"
PIN_TIMEOUT_S = 60.0
PIN_PATTERNS = {"pin": (re.compile(r"[0-9]{1,16}"), "A PIN is 1 to 16 digits"),
                "passkey": (re.compile(r"[0-9]{1,6}"), "A passkey is 1 to 6 digits")}
NO_PIN_REQUEST = "No device is asking for a PIN"
PAIRING_TIMED_OUT = "No PIN entered in time - pairing cancelled"
LABEL_PRINTING, LABEL_PRINTED, LABEL_FAILED, LABEL_SKIPPED = "printing", "printed", "failed", "skipped"
LABEL_NOT_MADE = "The label could not be made"
LABEL_NOT_SENT = "The label could not be sent"
LABEL_NOT_RECORDED = "The label print could not be recorded"
PRINT_DEADLINE_S = 15.0  # a printer without its own write deadline
BOX_SNAPSHOT_FIELDS = (
    "packing_weight_g", "box_tolerance_g", "pack_hold_s", "box_hold_s", "box_min_g", "box_max_g",
)
BOX_WAITING_MESSAGE = "The box is being weighed - the label prints when it is accepted"
CounterFactory = Callable[[float, float, int, int], PackCounter]  # target, tolerance, packs, hold
BoxFactory = Callable[[int, int, int], BoxWeigher]  # expected, box tolerance, hold_ms


def installed_version() -> str | None:
    """The version of the installed packstation package, if it is installed."""
    try:
        return version("packstation")
    except PackageNotFoundError:
        return None


SOFTWARE_VERSION = installed_version()


def default_counter_factory(
    target_g: float, tolerance_g: float, packs_per_carton: int, hold_ms: int
) -> PackCounter:
    return PackCounter(round(target_g), round(tolerance_g), packs_per_carton, hold_ms=hold_ms)


def from_limit(verdict: Verdict, carton: CartonRecord, weight_g: int | None) -> Verdict:
    """With a fixed box limit, "too light by" counts from the limit, not from its middle."""
    if not carton.has_fixed_box_limit or weight_g is None:
        return verdict
    if verdict.state == State.BOX_TOO_LIGHT:
        return replace(verdict, delta_g=round(carton.box_min_g - weight_g))
    if verdict.state == State.BOX_TOO_HEAVY:
        return replace(verdict, delta_g=round(carton.box_max_g - weight_g))
    return verdict


def default_box_factory(expected_g: int, tolerance_g: int, hold_ms: int) -> BoxWeigher:
    return BoxWeigher(expected_g, tolerance_g, hold_ms)


def start_daemon_thread(job: Callable[[], None]) -> None:
    """Run a label print beside the polling loop, so a slow printer never holds a tick."""

    def run() -> None:
        try:
            job()
        except Exception:
            LOGGER.exception("Printing the label failed")

    threading.Thread(target=run, name="label-print", daemon=True).start()


@dataclass(frozen=True)
class RuntimeOptions:
    label_language: str = "zpl"
    allow_simulation: bool = False
    # Devices that may be switched to the simulated kind: those the service was started to
    # simulate (--simulate, --simulate-scale, --simulate-printer). Never on a production station.
    simulated_devices: frozenset = frozenset()


@dataclass(frozen=True)
class StationState:
    """Snapshot the operator interface renders.

    is_carton_closed shows the closed screen: from the close until the platform changes between
    empty and loaded, and while its label is being sent. can_reprint holds from the close
    until the next carton gets its first pack. is_label_unprinted holds while a closed carton
    has no label and nothing is being printed; only then may a supervisor skip the label.
    pack_weights_g lists the accepted packs of the open carton, or of the closed carton while
    the closed screen shows; config_age_s is the time since the item config last came from
    the ERP (None if it never did). items_per_pack belongs to the listed carton (snapshotted
    when it opened) or, with none listed, to the item config; qty is the pieces of the listed
    packs (packs times items per pack).

    items lists every item the operator may switch to (item config fields, the default first);
    active_item is the item new cartons are opened with. item_switch_blocked says why a switch
    is not possible now (a carton is open or a label is waiting), None when it is.
    item_notice says why the station changed the active item on its own.

    devices holds one status per device (scale, printer): kind, port, state (connected,
    searching, not_found, error or simulated) and the reason when it is not connected.
    pairing is set while a Bluetooth device being paired asks for a PIN or passkey: device,
    address, kind (pin or passkey) and seconds_left; it never holds the PIN itself.

    label_job describes the latest carton label print, for the close/print animation: id (new
    for every print), kind (close: printed as the carton closed; print: an unprinted label
    printed again; reprint: a printed label printed again, reprint is its number), phase
    (printing, printed, failed or skipped), error, and what the label shows (code, item_name,
    pack_count, qty, items_per_pack, total_weight_g, closed_at in local time, is_partial).
    It is None until a carton label is printed, and after a restart unless a label is unprinted.
    It only describes. A waiting label never stops packing; labels_queued counts them. reduce_motion asks the
    screen for still pictures instead of movement (station config).

    Operator login (login_required): operator is who is logged in (id, name, role), None when
    nobody is; locked holds while login is required and nobody is logged in, and then no pack is
    counted. operators lists the login tiles (id, name, supervisor; never a hash); lockouts gives
    the seconds left for each operator locked out after wrong PINs; login_message says why
    nobody can log in (no operators cached yet). carton_operator is who opened the open carton
    (it stays theirs across a lock until another operator takes it over).

    hold_total_ms is the length of the hold running now (the item's pack hold, or the carton's
    box hold in the box step), for the hold bar. box is set while the carton waits for its closed
    box: expected_g (net + packing), tolerance_g, net_g, packing_g, steady_g (a steady reading
    outside the window, offered for a supervisor override, else None), waiting_since (local
    HH:MM the box step began) and is_partial.
    """

    verdict: str
    delta_g: int
    hold_remaining_ms: int
    weight_g: int | None
    pack_count: int
    packs_per_carton: int
    carton_code: str | None
    item_name: str
    target_g: float | None
    tolerance_g: float | None
    is_carton_closed: bool
    sync_pending: int
    sync_failed: int
    is_online: bool
    printer_error: str | None
    message: str | None
    can_reprint: bool = False
    is_label_unprinted: bool = False
    labels_queued: int = 0  # closed cartons whose label waits for the printer
    shift: dict | None = None  # the running shift: name, boxes, packs, pieces, grams, overdue
    shift_closed: dict | None = None  # the summary of the shift just closed
    pack_weights_g: list[int] = field(default_factory=list)
    total_weight_g: int = 0
    config_age_s: int | None = None
    offline_since: str | None = None  # local HH:MM, with the date when not today
    offline_s: int | None = None
    allow_left: int | None = None  # out-of-range packs left on the roll; None: feature off
    allow_weight_g: int | None = None  # the steady out-of-range reading that may be accepted
    roll_batch: str | None = None
    reprints_left: int | None = None  # label reprints left this shift; None: no limit
    loose_active: bool = False  # loose stock is being weighed
    opening_loose: dict | None = None  # packs_g, pieces_g, at: the previous shift's loose stock
    job_card: str | None = None
    remove_pack: bool = False  # the pack just counted is still on the scale
    items_per_pack: int = 1
    qty: int = 0
    items: list[dict] = field(default_factory=list)
    active_item: str = ""
    item_switch_blocked: str | None = None
    item_notice: str | None = None
    devices: list[dict] = field(default_factory=list)
    label_job: dict | None = None
    reduce_motion: bool = False
    login_required: bool = False
    operator: dict | None = None
    locked: bool = False
    operators: list[dict] = field(default_factory=list)
    lockouts: dict = field(default_factory=dict)
    login_message: str | None = None
    carton_operator: dict | None = None
    pairing: dict | None = None
    hold_total_ms: int = 0
    box: dict | None = None

    @classmethod
    def blank(cls) -> "StationState":
        """Placeholder used when nothing has been polled successfully yet."""
        return cls(str(State.SCALE_UNAVAILABLE), 0, 0, None, 0, 0, None, "", None, None,
                   False, 0, 0, True, None, None)

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, text: str) -> "StationState":
        """Keys this version does not know (from a newer service) are ignored."""
        values = json.loads(text)
        if not isinstance(values, dict):
            raise TypeError("A state line is a JSON object")
        known = {item.name for item in fields(cls)}
        return cls(**{key: value for key, value in values.items() if key in known})


class StationService:
    """Polls the scale, records accepted packs, closes cartons and prints labels."""

    def __init__(
        self,
        config: StationConfig,
        scale: Scale,
        printer: PrinterTransport,
        store: CartonStore,
        counter_factory: CounterFactory = default_counter_factory,
        options: RuntimeOptions = RuntimeOptions(),
        online_probe: Callable[[], bool] = lambda: False,
        config_refresher: Callable[[], bool] | None = None,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        devices: DeviceSetup | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        box_factory: BoxFactory = default_box_factory,
        print_runner: Callable[[Callable[[], None]], None] = start_daemon_thread,
    ):
        self._config = config
        self._scale = scale
        self._printer = printer
        self._store = store
        self._counter_factory = counter_factory
        self._box_factory = box_factory
        self._print_runner = print_runner
        self._options = options
        self._online_probe = online_probe
        self._config_refresher = config_refresher
        self._wall_clock = wall_clock
        self._lock = threading.RLock()
        self._print_lock = threading.Lock()
        self._is_printing = False
        self._is_queue_print = False  # the running print is a waiting label, sent behind the work
        self._next_retry = 0.0  # when to try the oldest waiting label again
        self._shift_closed: dict | None = None  # the summary shown until the next login
        self._open = store.current_open_carton()
        self._last_closed = store.last_closed_carton()
        self._printer_error: str | None = None
        self._pending = store.oldest_unprinted_carton()
        self._counter: PackCounter | None = None
        self._counter_key: tuple | None = None
        self._monotonic = monotonic
        self._loose_until: float | None = None
        self._box: BoxWeigher | None = None
        self._box_key: tuple | None = None
        self._box_steady: tuple[tuple | None, int | None] = (None, None)  # (box key, steady_g)
        self._last_weight: int | None = None
        self._last_is_stable = True
        self._reset_weight: tuple[int | None] | None = None
        self._last_state: StationState | None = None
        self._closed_platform_loaded: bool | None = None if self._last_closed is None else True
        self._items: list[dict] = []
        self._item_notice = store.get_item_notice()
        self._devices = devices or default_device_setup(scale, printer)
        self._allow_simulation = options.allow_simulation
        self._logged_settings_problem: str | None = None
        self._printer_fault: str | None = None
        self._printer_ok: bool | None = None
        self._job_prefix = uuid.uuid4().hex[:8]
        self._job_numbers = itertools.count(1)
        self._label_job: dict | None = None
        self._pairing: dict | None = None
        self._pairing_answer: str | None = None
        self._pairing_event = threading.Event()
        self.pin_timeout_s = PIN_TIMEOUT_S
        self._login = LoginManager(
            store,
            required=config.login_required,
            auto_lock_s=config.auto_lock_minutes * 60,
            wall_clock=wall_clock,
            monotonic=monotonic,
        )
        if self._pending is not None:
            self._label_job = self._new_job(
                self._pending, "print", LABEL_FAILED, f"Label not printed for {self._pending.code}"
            )
        if not config.login_required:
            LOGGER.warning(LOGIN_OFF_NOTICE)

    def _unprinted_error(self) -> str | None:
        if self._pending is None or self._is_printing:
            return None
        return f"Label not printed for {self._pending.code}"

    def _refresh_pending(self) -> None:
        """Track the oldest unprinted carton; weighing restarts clean once none remains."""
        was_blocked = self._pending is not None
        self._pending = self._store.oldest_unprinted_carton()
        if was_blocked and self._pending is None:
            self._reset_weight = (self._last_weight,)
            self._counter_key = None

    def _blocked_state(self, item_config: dict | None) -> StationState:
        """Nothing is counted for the few seconds a carton's label is being sent."""
        message = f"Printing the label for {self._pending.code}..."
        return self._state(self._idle_verdict(), item_config, message)

    def _is_holding_for_print(self) -> bool:
        return self._is_printing and not self._is_queue_print and self._pending is not None

    def _retry_queued_label(self) -> None:
        """Try the oldest waiting label again, off the polling thread."""
        if self._pending is None or self._is_printing or self._monotonic() < self._next_retry:
            return
        carton = self._pending
        if not self._print_lock.acquire(blocking=False):
            return
        self._is_printing = self._is_queue_print = True
        try:
            data = self._render(carton)
            self._print_runner(lambda: self._complete_print(carton, data))
        except Exception:
            LOGGER.exception("The waiting label for %s could not be printed", carton.code)
            self._next_retry = self._monotonic() + PRINT_RETRY_S
            self._end_print()

    def tick(self) -> StationState:
        """One polling step; a failing step yields an error state instead of raising."""
        with self._lock:
            try:
                self._last_state = self._poll()
            except Exception as error:  # noqa: BLE001 - weighing must keep reporting
                self._last_state = self._error_state(error)
            return self._last_state

    def _poll(self) -> StationState:
        self._login.reload()
        self._login.lock_if_idle()
        reading = self._scale.read()
        self._last_weight = reading.weight_g if reading else None
        self._last_is_stable = reading.is_stable if reading else True
        self._update_closed_screen()
        item_config = self._active_item_config()
        self._retry_queued_label()
        if self._is_holding_for_print():
            return self._blocked_state(item_config)
        if self._login.is_locked:
            # The weight is shown, but nothing is counted or judged until someone logs in.
            if self._is_weighing():
                self._box_key = None  # after the login the box is lifted and weighed afresh
                return self._state(self._idle_verdict(), item_config, LOGIN_BOX_MESSAGE)
            return self._state(self._idle_verdict(), item_config, LOGIN_MESSAGE)
        if self._loose_until is not None:
            if self._monotonic() < self._loose_until:
                return self._state(self._idle_verdict(), item_config, LOOSE_MESSAGE)
            self._end_loose()
        if self._is_weighing():
            return self._weigh_box(item_config)
        problem = self._settings_problem(item_config)
        if problem is not None:
            return self._state(self._idle_verdict(), item_config, problem)
        if self._open is None and self._is_missing_job_card():
            self._counter_key = None  # a pack already on the scale must be lifted first
            return self._state(self._idle_verdict(), item_config, NO_JOB_CARD)
        counter = self._counter_for(item_config)
        if counter is None:
            return self._state(self._idle_verdict(), item_config, NO_CONFIGURATION_MESSAGE)
        verdict = counter.feed(self._last_weight, self._last_is_stable)
        if verdict.state == State.ACCEPTED:
            self._record_pack(verdict.accepted_weight_g, item_config)
        return self._state(verdict, item_config, self._scale_lost_message(verdict))

    def _is_weighing(self) -> bool:
        """The carton being built is closed and waits for its box on the scale."""
        return self._open is not None and self._open.status == "weighing"

    def _weigh_box(self, item_config: dict | None) -> StationState:
        """Judge the closed box; an accepted box closes the carton and its label prints."""
        verdict = self._box_weigher(self._open).feed(self._last_weight, self._last_is_stable)
        self._box_steady = (self._box_key, verdict.steady_g)
        verdict = from_limit(verdict, self._open, self._last_weight)
        if verdict.state == State.BOX_ACCEPTED and verdict.accepted_weight_g is not None:
            self._close_weighed(verdict.accepted_weight_g)
        return self._state(verdict, item_config, self._scale_lost_message(verdict))

    def _box_weigher(self, carton: CartonRecord) -> BoxWeigher:
        """The weigher for this carton's box, new (empty first) when the carton or its box
        settings change, after a restart, a lock, an error or a scale change."""
        centre_g, half_g = carton.box_window_g
        key = (carton.id, centre_g, half_g, carton.box_hold_s)
        if key != self._box_key:
            self._box = self._box_factory(
                centre_g, half_g, carton.box_hold_s * 1000,
            )
            self._box.set_stable_band(self._config.scale_stable_band_g)
            self._box_key = key
        return self._box

    def _close_weighed(self, gross_weight_g: int) -> None:
        """Store the accepted box in one write, then hand the label to the print runner.

        A runner that cannot even start (no thread) frees the printer at once: the carton stays
        closed with its label unprinted, so Print label works instead of "Printer is busy"."""
        self._login.touch()
        self._running_shift()
        closed = self._store.close_weighed_carton(
            self._open.id, gross_weight_g, self._operator_id()
        )
        self._after_close(closed)
        data = self._begin_print(closed, "close")
        try:
            self._print_runner(lambda: self._complete_print(closed, data))
        except Exception:
            LOGGER.exception("The label print for %s could not be started", closed.code)
            if data is not None:
                self._label_job = {**self._label_job, "phase": LABEL_FAILED,
                                   "error": LABEL_NOT_SENT}
                self._printer_error = LABEL_NOT_SENT
                self._end_print()

    def accept_box(
        self, reason: str | None, weight_g: object, supervisor_id: str | None
    ) -> CartonRecord:
        """Supervisor override: close the waiting carton at the service's own steady reading.

        weight_g is the reading the supervisor confirmed; it must still match the steady reading
        (within the steady band). The override is journalled and the label prints as on a close.
        """
        with self._lock:
            if not self._is_weighing():
                raise ValueError(BOX_NOT_WAITING)
            reason = _override_reason(reason)
            steady_g = self._current_steady_g()
            if steady_g is None:
                raise ValueError(BOX_NOT_STEADY)
            if not _is_number(weight_g) or abs(steady_g - weight_g) > self._box.stable_band_g:
                raise ValueError(BOX_CHANGED)
            carton = self._open
            self._login.touch()
            event = JournalEvent(
                "box_override", supervisor_id,
                f"reading {steady_g} g, expected {round(carton.box_window_g[0])} g"
                f" (+-{round(carton.box_window_g[1])} g): {reason}",
            )
            self._running_shift()
            closed = self._store.close_weighed_carton(
                carton.id, steady_g, self._operator_id(), BoxOverride(reason, supervisor_id),
                event=event,
            )
            LOGGER.warning("Box of %s accepted at %s g by supervisor %s: %s", carton.code,
                           steady_g, supervisor_id or "(login off)", reason)
            self._after_close(closed)
            data = self._begin_print(closed, "close")
        self._complete_print(closed, data)
        with self._lock:
            return self._last_closed

    def _current_steady_g(self) -> int | None:
        """The steady out-of-window reading of the box weigher running now, if any."""
        key, steady_g = self._box_steady
        if key is None or key != self._box_key:
            return None
        return steady_g

    def _after_close(self, closed: CartonRecord) -> None:
        # The fallback notice stays through the first carton of the new item.
        self._set_item_notice(None)
        self._finish_open_carton()
        self._last_closed = closed
        self._begin_closed_screen()
        self._refresh_pending()

    def _scale_lost_message(self, verdict: Verdict) -> str | None:
        """While the scale is away the open carton stays as it is; nothing is counted."""
        if verdict.state != State.SCALE_UNAVAILABLE or self._open is None:
            return None
        count = len(self._open.packs)
        packs = "1 pack" if count == 1 else f"{count} packs"
        if self._is_weighing():
            return f"box weigh waits for the scale - carton kept with {packs}"
        return f"carton kept with {packs} - packing resumes when the scale is back"

    def _settings_problem(self, item_config: dict | None) -> str | None:
        """Refuse to weigh against a tolerance ERPNext would not accept (0, or not below the
        target), e.g. one cached by an older station; logged once per setting."""
        values = self._carton_values(self._open) if self._open else self._config_values(item_config)
        if values is None:
            return None
        target_g, tolerance_g, _packs = values
        problem = settings_problem(target_g, tolerance_g)
        if problem is None:
            return None
        if problem != self._logged_settings_problem:
            LOGGER.error("Refusing the item settings: %s", problem)
            self._logged_settings_problem = problem
        return (
            f"Tolerance {tolerance_g:g} g must be above 0 and below the target {target_g:g} g"
            " - fix the item in ERPNext, then Refresh"
        )

    def _begin_closed_screen(self) -> None:
        """Show the closed screen until the platform changes between empty and loaded."""
        weight_g = self._last_weight
        self._closed_platform_loaded = weight_g is None or weight_g >= EMPTY_BELOW_G

    def _update_closed_screen(self) -> None:
        if self._closed_platform_loaded is None or self._last_weight is None:
            return
        if (self._last_weight >= EMPTY_BELOW_G) != self._closed_platform_loaded:
            self._closed_platform_loaded = None

    def _is_closed_screen(self) -> bool:
        """The closed screen also stays while any closed carton still lacks its label."""
        if self._open is not None or self._last_closed is None:
            return False
        return self._is_holding_for_print() or self._closed_platform_loaded is not None

    def _error_state(self, error: Exception) -> StationState:
        """Block acceptance, make the counter agree with the store again, and report."""
        self._reset_weight = (self._last_weight,)
        self._last_weight = None
        self._counter_key = None
        self._box_key = None
        with contextlib.suppress(Exception):
            self._open = self._store.current_open_carton()
        base = self._last_state or StationState.blank()
        login_fields = {}
        with contextlib.suppress(Exception):
            login_fields = self._login_fields()  # never keep a logged-out operator on screen
        return replace(
            base,
            verdict=str(State.SCALE_UNAVAILABLE),
            weight_g=None,
            message=f"Station error: {type(error).__name__}",
            **login_fields,
        )

    def close_carton(
        self, partial: bool = False, event: JournalEvent | None = None
    ) -> CartonRecord:
        """Close the open carton and print its label.

        A carton whose item weighs its box is not closed here: it moves to the box weigh step
        (the label prints when the box is accepted) and that carton is returned.
        A PrinterError never reopens or loses the carton: it is reported through
        printer_error (the command still replies ok) and the label can be reprinted. The
        carton counts as unprinted from the moment it closes, so no pack is accepted
        while the printer works. The event is journalled in the same write as the close.
        """
        with self._lock:
            carton = self._require_open()
            if self._is_weighing():
                raise ValueError(BOX_WAITING_MESSAGE)
            is_partial = partial and len(carton.packs) < carton.packs_per_carton
            if carton.weighs_box:
                self._open = self._store.start_box_weigh(carton.id, is_partial, event)
                return self._open
            self._running_shift()
            closed = self._store.close_carton(
                carton.id, is_partial, self._operator_id(), event
            )
            self._after_close(closed)
            data = self._begin_print(closed, "close")
        self._complete_print(closed, data)
        with self._lock:
            return self._last_closed

    def close_partial(self, supervisor_id: str | None = None) -> CartonRecord:
        """Explicitly close the carton early; the label shows the real pack count.

        Journalled with the supervisor who confirmed it (None when login is off)."""
        with self._lock:
            carton = self._require_open()
            detail = self._for_operator(_packs(len(carton.packs)), supervisor_id)
        # Outside the lock: close_carton prints without holding it.
        return self.close_carton(
            partial=True, event=JournalEvent("close_partial", supervisor_id, detail)
        )

    def _for_operator(self, detail: str, supervisor_id: str | None) -> str:
        """Name the operator a supervisor acted for, when that is someone else."""
        current = self._operator_id()
        if current not in (None, supervisor_id):
            return f"{detail} (for {current})"
        return detail

    def void_carton(self, reason: str | None = None, supervisor_id: str | None = None) -> None:
        """Cancel the open carton so it is never synced; journalled with who, how many packs
        and why (packs weighed but discarded is what a dispute asks about)."""
        reason = (reason.strip()[:SKIP_REASON_LIMIT] if isinstance(reason, str) else "") or VOID_REASON
        with self._lock:
            carton = self._require_open()
            self._store.void_carton(carton.id)
            count = len(carton.packs)
            by = supervisor_id or self._operator_id()
            self._store.add_event(
                "void", by, carton.code, self._for_operator(f"{_packs(count)}: {reason}", by)
            )
            LOGGER.warning("Carton %s voided (%s packs) by %s: %s", carton.code, count,
                           by or "(login off)", reason)
            self._finish_open_carton()

    def reprint_last(self, supervisor_id: str | None = None) -> None:
        """Print the last closed carton again with the same code and log the reprint (with the
        supervisor who confirmed it, else the operator logged in)."""
        with self._lock:
            target = self._reprint_target()
            if target is None:
                raise ValueError("No closed carton to reprint")
            # Checked again here: the label may have printed since the dispatch looked.
            if target.printed_at is not None and self._login.required and supervisor_id is None:
                raise LoginRefused(SUPERVISOR_NEEDED, supervisor_needed=True)
            if target.printed_at is not None and self._reprints_left() == 0:
                limit = self._store.limits()["reprint_limit_per_shift"]
                raise ValueError(f"Reprint limit reached: {limit} per shift")
            operator_id = supervisor_id or self._operator_id()
        self._print_label(target, operator_id)
        with self._lock:
            if self._printer_error is not None:
                raise PrinterError(self._printer_error)

    def _reprint_target(self) -> CartonRecord | None:
        """The oldest unprinted label, else the last closed carton."""
        self._last_closed = self._last_closed or self._store.last_closed_carton()
        return self._pending or self._last_closed

    def skip_label(self, reason: str | None, skipped_by: str | None = None) -> None:
        """Supervisor action: count the oldest unprinted carton as labelled by hand.

        skipped_by is the supervisor who confirmed it (None when login is off)."""
        reason = (reason or "").strip()[:SKIP_REASON_LIMIT]
        if not reason:
            raise ValueError("A reason is required to skip a label")
        with self._lock:
            if self._is_printing:
                raise ValueError(PRINTER_BUSY_MESSAGE)
            if self._pending is None:
                raise ValueError("No unprinted label to skip")
            self._store.skip_label(self._pending.id, reason, skipped_by)
            if skipped_by is not None:
                self._store.add_event("skip_label", skipped_by, self._pending.code, reason)
            LOGGER.warning(
                "Label for %s skipped by supervisor %s: %s",
                self._pending.code, skipped_by or "(login off)", reason,
            )
            if self._label_job is not None and self._label_job["code"] == self._pending.code:
                self._label_job = {**self._label_job, "phase": LABEL_SKIPPED}
            self._printer_error = None
            self._last_closed = self._store.last_closed_carton()
            self._refresh_pending()

    def select_item(self, item: str | None, switched_by: str | None = None) -> None:
        """Make another listed item active; only between cartons, never with a label waiting.

        switched_by is who switched: the operator logged in (None when login is off)."""
        with self._lock:
            if self._open is not None:
                raise ValueError(SWITCH_REFUSED_MESSAGE)
            items = self._item_list(self._store.get_item_config())
            chosen = next((entry for entry in items if entry["item"] == item), None)
            if chosen is None:
                raise ValueError(f"Item {item} is not set up for this station")
            self._set_item_notice(None)
            self._make_active(chosen, switched_by)

    def _make_active(self, item_config: dict, switched_by: str | None = None) -> None:
        """Persist and log the active item; a new item rebuilds the counter for its target."""
        previous = self._store.get_active_item()
        if previous == item_config:
            return
        self._store.set_active_item(item_config, switched_by)
        old_item = previous["item"] if previous else None
        if old_item == item_config["item"]:
            return
        if switched_by is not None:
            current = self._operator_id()
            detail = f"{old_item} -> {item_config['item']}"
            if current not in (None, switched_by):
                detail += f" (for {current})"
            self._store.add_event("item_switch", switched_by, None, detail)
        LOGGER.info("Active item changed from %s to %s", old_item, item_config["item"])
        self._reset_weight = (self._last_weight,)
        self._counter_key = None

    def _item_list(self, default: dict | None) -> list[dict]:
        """The cached items, with the default item's own config taking its place (or first)."""
        items = self._store.get_item_list()
        if default is None:
            return items
        default = complete_item_config(default)
        if not any(entry["item"] == default["item"] for entry in items):
            return [default, *items]
        return [default if entry["item"] == default["item"] else entry for entry in items]

    def _active_item_config(self) -> dict | None:
        """The item to weigh against, refreshed with its latest settings.

        A config refresh never changes the chosen item. An item no longer listed stays active
        while a carton is open or a label waits; at the next carton boundary the default takes
        over and item_notice says so.
        """
        default = self._store.get_item_config()
        self._items = self._item_list(default)
        active = self._store.get_active_item()
        if active is None:
            if default is not None:
                self._make_active(complete_item_config(default))
            return default
        listed = next((entry for entry in self._items if entry["item"] == active["item"]), None)
        if listed is not None:
            self._make_active(listed)
            return listed
        if default is None or self._open is not None or self._pending is not None:
            return active
        default = complete_item_config(default)
        self._set_item_notice(
            f"{active['item_name']} is no longer set up - now packing {default['item_name']}"
        )
        LOGGER.warning("Item %s is no longer listed for this station", active["item"])
        self._make_active(default)
        return default

    def dismiss_notice(self) -> None:
        """The operator has read the fallback notice (tapped it)."""
        with self._lock:
            self._set_item_notice(None)

    def _set_item_notice(self, text: str | None) -> None:
        if text != self._item_notice:
            self._store.set_item_notice(text)
            self._item_notice = text

    def _switch_blocked_reason(self) -> str | None:
        if self._open is not None:
            return SWITCH_BLOCKED_BY_CARTON
        return None

    def handle_command(self, request: dict) -> dict:
        """Run one interface command and return the reply line.

        Replies to device commands name the command (and device), so the Devices dialog can
        tell them apart; those commands are answered out of order by the socket server.
        """
        name = request.get("cmd")
        echo = {}
        if name in DEVICE_COMMANDS or name in LOGIN_COMMANDS:
            echo = {"cmd": name}
            if "device" in request:
                echo["device"] = request["device"]
        try:
            extra = self._dispatch(name, request)
        except LoginRefused as error:
            return {"ok": False, **echo, "error": str(error), **error.details}
        except (ValueError, PrinterError) as error:
            return {"ok": False, "error": str(error), **echo}
        return {"ok": True, **echo, **(extra or {})}

    def retry_failed(self) -> dict:
        """Return every quarantined carton to the sync queue."""
        with self._lock:
            failed = self._store.failed_cartons()
            for carton in failed:
                self._store.retry_failed(carton.code)
            return {"retried": len(failed)}

    def refresh_config(self) -> dict:
        """Pull the item config from the ERP now; a failure keeps the cached config.

        Runs outside the service lock so a slow ERP never delays weighing.
        """
        if self._config_refresher is None:
            return {"refreshed": False}
        try:
            refreshed = bool(self._config_refresher())
        except Exception as error:  # noqa: BLE001 - a refresh must never break the station
            LOGGER.warning("Config refresh failed: %s", type(error).__name__)
            refreshed = False
        return {"refreshed": refreshed}

    def _dispatch(self, name: str | None, request: dict) -> dict | None:
        if self._login.is_locked and name not in COMMANDS_WHILE_LOCKED:
            raise ValueError(LOG_IN_FIRST)
        self._login.touch()
        if name in LOGIN_COMMANDS or name == "activity":
            return self._dispatch_login(name, request)
        supervisor_id = None
        if self._needs_supervisor(name):
            supervisor_id = self._authorize_supervisor(request)
        commands = {
            "close_carton": self.close_carton,
            "dismiss_notice": self.dismiss_notice,
            "retry_failed": self.retry_failed,
            "loose_begin": self.begin_loose,
            "loose_cancel": self.cancel_loose,
            "close_shift": self.close_shift,
            "dismiss_shift": self.dismiss_shift,
            "refresh_config": self.refresh_config,
        }
        if name in commands:
            result = commands[name]()
            return result if isinstance(result, dict) else None
        if name == "close_partial":
            self.close_partial(supervisor_id)
            return None
        if name == "reprint":
            self.reprint_last(supervisor_id)
            return None
        if name == "void":
            self.void_carton(request.get("reason"), supervisor_id)
            return None
        if name == "accept_box":
            self.accept_box(request.get("reason"), request.get("weight_g"), supervisor_id)
            return None
        if name == "save_loose":
            self.save_loose(request.get("packs_g"), request.get("pieces_g"))
            return None
        if name == "allow_weight":
            self.allow_weight(request.get("reason"), request.get("weight_g"), supervisor_id)
            return None
        if name == "skip_label":
            self.skip_label(request.get("reason"), supervisor_id)
            return None
        if name == "select_item":
            self.select_item(request.get("item"), self._operator_id())
            return None
        if name == "devices":
            return self.device_overview()
        if name == "test_device":
            return self.test_device(request.get("device"))
        if name == "set_device":
            return self._set_device_command(request)
        if name == "scan_devices":
            return self.scan_devices(request.get("bluetooth", True))
        if name == "pairing_pin":
            self.answer_pairing(request.get("pin"))
            return None
        if name == "pairing_cancel":
            self.answer_pairing(None, cancel=True)
            return None
        if name == "sim_weight" and self._allow_simulation:
            self._scale.set_weight(int(request["grams"]))
            return None
        raise ValueError(f"Unknown command: {name}")

    def _needs_supervisor(self, name: str | None) -> bool:
        """Supervisor-only commands, and a reprint of a label that already printed. set_device
        asks for itself, after refusing a choice the station never takes."""
        if name == "set_device":
            return False
        if name == "reprint":
            with self._lock:
                target = self._reprint_target()
            return target is not None and target.printed_at is not None
        return name in SUPERVISOR_COMMANDS

    # --- operator login ------------------------------------------------------------------------

    def _dispatch_login(self, name: str, request: dict) -> None:
        """Log in, out, or note a touch; a PIN is checked outside the service lock."""
        before = self._login.current
        if name == "login":
            self._after_login(before, self._login.login(request.get("operator_id"), request.get("pin")))
        elif name == "login_badge":
            self._after_login(before, self._login.login_badge(request.get("code")))
        elif name == "logout":
            self._login.logout()

    def _after_login(self, before: CachedOperator | None, operator: CachedOperator) -> None:
        """A pack already on the scale must be lifted first; taking over an open carton is journalled.

        The operator already logged in scanning their badge (or typing their PIN) again changes
        nothing: the pack going on the scale still counts.
        """
        with self._lock:
            self._shift_closed = None
            self._close_forgotten_shift()
        if before is not None and before.operator_id == operator.operator_id:
            return
        with self._lock:
            self._reset_weight = (self._last_weight,)
            self._counter_key = None
            carton = self._open
            if carton is not None and carton.operator_id != operator.operator_id:
                self._store.add_event(
                    "handover", operator.operator_id, carton.code,
                    f"from {carton.operator_id or 'nobody'}",
                )
                LOGGER.info("Carton %s taken over by %s", carton.code, operator.operator_id)

    def _authorize_supervisor(self, request: dict) -> str | None:
        """Who confirms a supervisor action: the logged-in supervisor, or a supervisor's PIN or
        badge sent with the command. None when login is off (the action works as before)."""
        if not self._login.required:
            return None
        current = self._login.current
        if current is not None and current.is_supervisor:
            return current.operator_id
        supervisor_id, pin = request.get("supervisor_id"), request.get("supervisor_pin")
        badge = request.get("supervisor_badge")
        if not badge and not (supervisor_id and pin):
            raise LoginRefused(SUPERVISOR_NEEDED, supervisor_needed=True)
        return self._login.confirm_supervisor(supervisor_id, pin, badge).operator_id

    def _operator_id(self) -> str | None:
        current = self._login.current
        return current.operator_id if current else None

    def _login_message(self) -> str | None:
        if not self._login.required or self._login.has_operators:
            return None
        if self._store.operators_pulled_at() is None:
            return NO_OPERATORS_MESSAGE
        return NO_OPERATORS_HERE_MESSAGE

    def _carton_operator(self) -> dict | None:
        carton = self._open
        if carton is None or carton.operator_id is None:
            return None
        return {"id": carton.operator_id, "name": carton.operator_name or carton.operator_id}

    # --- telemetry -----------------------------------------------------------------------------

    def telemetry(self) -> dict:
        """The sync backlog, device states and software version, for the ERP's Station Health.

        Read from the last polled state without the service lock, so the sync thread never
        waits for weighing. Only the state words of the Devices screen leave the station: no
        port, reason or operator. A state not polled yet is left out.
        """
        state = self._last_state
        telemetry = {"sync_pending": self._store.count_unsynced()}
        for entry in state.devices if state else []:
            if entry.get("device") in (SCALE, PRINTER) and entry.get("state"):
                telemetry[f"{entry['device']}_state"] = entry["state"]
        if SOFTWARE_VERSION:
            telemetry["software_version"] = SOFTWARE_VERSION
        return telemetry

    # --- devices -------------------------------------------------------------------------------

    def device_overview(self) -> dict:
        """Status of both devices, the ports that could be chosen and whether Bluetooth works."""
        with self._lock:
            statuses = self._device_statuses()
        bluetooth = self._devices.bluetooth
        problem = (
            {"reason": "Bluetooth is not set up for this station", "command": None}
            if bluetooth is None
            else bluetooth.problem()
        )
        return {
            "devices": statuses,
            "ports": self._devices.list_ports(),
            "bluetooth": {
                "available": problem is None,
                "reason": problem["reason"] if problem else None,
                "command": problem["command"] if problem else None,
            },
            "kinds": {device: list(kinds) for device, kinds in KINDS.items()},
            "unavailable_kinds": {
                device: {} if device in self._options.simulated_devices
                else {SIMULATED: SIMULATION_ONLY}
                for device in KINDS
            },
        }

    def scan_devices(self, with_bluetooth: bool = True) -> dict:
        """Ports, and named Bluetooth devices nearby; nothing is paired by a scan."""
        result = {"ports": self._devices.list_ports(), "bluetooth": [],
                  "bluetooth_error": None, "bluetooth_command": None}
        if not with_bluetooth:
            return result
        bluetooth = self._devices.bluetooth
        problem = (
            {"reason": "Bluetooth is not set up for this station", "command": None}
            if bluetooth is None
            else bluetooth.problem()
        )
        if problem:
            result["bluetooth_error"] = problem["reason"]
            result["bluetooth_command"] = problem["command"]
            return result
        try:
            result["bluetooth"] = bluetooth.scan(SCAN_SECONDS)
        except ValueError as error:
            result["bluetooth_error"] = str(error)
        return result

    def test_device(self, device: str | None) -> dict:
        """Scale: the reading now. Printer: a test label through the real label path."""
        if device == SCALE:
            with self._lock:
                reading = self._scale.read()
            if reading is None:
                raise ValueError(NO_SCALE_READING)
            return {"device": SCALE, "weight_g": reading.weight_g, "is_stable": reading.is_stable}
        if device == PRINTER:
            self.print_test_label()
            return {"device": PRINTER, "printed": True,
                    "simulated": self._devices.printer.is_simulated}
        raise ValueError(f"Unknown device: {device}")

    def print_test_label(self) -> None:
        """Print a label marked TEST; it is not a carton, so nothing is stored or counted.

        It goes through the same renderer, label size and printer transport as a carton label,
        and is refused while a carton label waits or another label is printing.
        """
        with self._lock:
            if self._pending is not None:
                raise ValueError(f"Print the label for {self._pending.code} first")
            if not self._print_lock.acquire(blocking=False):
                raise ValueError(PRINTER_BUSY_MESSAGE)
            self._is_printing = True
            try:
                content = make_test_label(
                    self._config.station_code, self._wall_clock().astimezone()
                )
                data = self._render_content(content)
            except Exception:
                self._end_print()
                raise
        try:
            error = self._send_label(data)
        finally:
            self._end_print()
        with self._lock:
            self._note_printer_result(error)
        if error is not None:
            raise PrinterError(error)
        LOGGER.info("Test label printed on %s", describe(self._devices.printer))

    def _set_device_command(self, request: dict) -> dict:
        """set_device from the interface: needs a supervisor when login is on, also to reconnect
        the same device (which is not journalled as a change). A choice the station refuses
        anyway (a simulated device on a production station) is refused before a supervisor is
        asked.
        """
        device, kind, port = request.get("device"), request.get("kind"), request.get("port")
        choice = validate_choice(device, kind, port)
        self._require_allowed_kind(device, choice)
        changed_by = self._authorize_supervisor(request)
        return self.set_device(device, kind, port, changed_by=changed_by)

    def _device_choice(self, device: str) -> DeviceChoice:
        return self._devices.scale if device == SCALE else self._devices.printer

    def _require_allowed_kind(self, device: str, choice: DeviceChoice) -> None:
        """A simulated device only on a station started to simulate it, whatever asks."""
        if choice.is_simulated and device not in self._options.simulated_devices:
            raise ValueError(
                f"A simulated {device} is not allowed: {SIMULATION_ONLY.lower()}"
                f" (--simulate or --simulate-{device})"
            )

    def set_device(
        self, device: object, kind: object, port: object, changed_by: str | None = None
    ) -> dict:
        """Check, save and apply a device choice; the station keeps running throughout.

        The choice is written to the config file first (atomically), then the new transport
        replaces the old one. A scale of another kind waits for the open carton; a change
        between a real and a simulated printer waits for unprinted labels (as at start-up).
        A Bluetooth address is paired first (only that device). A simulated device is refused
        unless the service was started to simulate it. Every change is journalled with
        changed_by (the confirming supervisor, else the operator logged in) and the old and
        new kind.
        """
        choice = validate_choice(device, kind, port)
        self._require_allowed_kind(device, choice)
        setup = self._devices
        if setup.config_path is None or setup.build_scale is None or setup.build_printer is None:
            raise ValueError("Device changes need the station config file")
        with self._lock:
            self._check_device_change(device, choice)
        if choice.is_address and setup.bluetooth is not None:
            setup.bluetooth.pair(
                choice.port, ask_pin=lambda kind: self._ask_pairing_pin(device, choice.port, kind)
            )
        built = setup.build_scale(choice) if device == SCALE else setup.build_printer(choice)
        try:
            with self._lock:
                self._check_device_change(device, choice)
                try:
                    save_choice(setup.config_path, device, choice)
                except (OSError, ValueError) as error:
                    raise ValueError(f"Could not save the device setting: {error}") from error
                previous = self._device_choice(device)
                replaced = self._apply_device(device, choice, built)
                if choice != previous:
                    self._store.add_event(
                        "device_change", changed_by, None,
                        f"{device}: {previous.kind} -> {choice.kind}"
                        f" ({previous.port or '-'} -> {choice.port or '-'})",
                    )
        except Exception:
            _close(built)
            raise
        _close(replaced)
        LOGGER.info("%s set to %s by %s", device.capitalize(), describe(choice),
                    changed_by or "(login off)")
        return {"device": device, "kind": choice.kind, "port": choice.port}

    def _ask_pairing_pin(self, device: str, address: str, kind: str) -> str | None:
        """Show the PIN request and wait for the keypad (called by the pairing agent).

        Returns the PIN, None when the operator cancels, and raises PairingTimedOut when nobody
        answers in time. The PIN
        passes straight to the agent; it is never logged, stored or shown in the state.
        """
        with self._lock:
            if self._pairing is not None:
                return None
            self._pairing_answer = None
            self._pairing_event.clear()
            self._pairing = {"device": device, "address": address,
                             "kind": kind if kind in PIN_PATTERNS else "pin",
                             "deadline": time.monotonic() + self.pin_timeout_s}
        answered = self._pairing_event.wait(self.pin_timeout_s)
        with self._lock:
            pin = self._pairing_answer if answered else None
            self._pairing = None
            self._pairing_answer = None
        if not answered:
            LOGGER.info("No PIN entered for %s in %g s", address, self.pin_timeout_s)
            raise PairingTimedOut(PAIRING_TIMED_OUT)
        return pin

    def answer_pairing(self, pin: object, cancel: bool = False) -> None:
        """The keypad's answer to the PIN request: its digits, or cancel."""
        with self._lock:
            if self._pairing is None:
                raise ValueError(NO_PIN_REQUEST)
            if cancel:
                pin = None
            else:
                pattern, message = PIN_PATTERNS[self._pairing["kind"]]
                if not isinstance(pin, str) or not pattern.fullmatch(pin):
                    raise ValueError(message)
            self._pairing_answer = pin
            self._pairing_event.set()

    def _pairing_view(self) -> dict | None:
        request = self._pairing
        if request is None:
            return None
        left = max(0, round(request["deadline"] - time.monotonic()))
        return {"device": request["device"], "address": request["address"],
                "kind": request["kind"], "seconds_left": left}

    def _check_device_change(self, device: str, choice: DeviceChoice) -> None:
        if device == SCALE:
            # A weighing carton keeps its packs; its box weigh restarts from empty on the new
            # scale, so a scale that died in the box step can be replaced.
            is_packing = self._open is not None and not self._is_weighing()
            if choice.kind != self._devices.scale.kind and is_packing:
                raise ValueError(SWITCH_REFUSED_MESSAGE)
            return
        if self._is_printing:
            raise ValueError(PRINTER_BUSY_MESSAGE)
        is_mode_change = choice.is_simulated != self._devices.printer.is_simulated
        if is_mode_change and self._store.oldest_unprinted_carton() is not None:
            mode = "simulated" if choice.is_simulated else "real"
            raise ValueError(
                f"Refusing to change to a {mode} printer: carton labels are still unprinted."
                " Print or skip those labels first."
            )

    def _apply_device(self, device: str, choice: DeviceChoice, built: object) -> object:
        """Swap in the new transport and return the old one."""
        if device == SCALE:
            replaced, self._scale = self._scale, built
            self._devices.scale = choice
            self._allow_simulation = choice.is_simulated
            self._reset_weight = (EMPTY_BELOW_G,)
            self._counter_key = None
            self._box_key = None
            return replaced
        replaced, self._printer = self._printer, built
        self._devices.printer = choice
        self._printer_fault = None
        self._printer_ok = None
        self._store.set_metadata("printer_mode", "simulated" if choice.is_simulated else "real")
        return replaced

    def _note_printer_result(self, error: str | None) -> None:
        self._printer_fault = error
        self._printer_ok = error is None

    def _device_statuses(self) -> list[dict]:
        setup = self._devices
        return [
            scale_status(
                setup.scale, self._last_weight, getattr(self._scale, "last_error", None),
                exists=setup.exists, link_state=getattr(self._scale, "link_state", None),
            ),
            printer_status(
                setup.printer, self._printer_fault, self._printer_ok,
                exists=setup.exists, writable=setup.writable,
            ),
        ]

    def _require_open(self) -> CartonRecord:
        if self._open is None:
            raise ValueError("No open carton")
        return self._open

    def _finish_open_carton(self) -> None:
        self._open = None
        self._reset_weight = (self._last_weight,)
        self._counter_key = None
        self._box_key = None

    def _counter_for(self, item_config: dict | None) -> PackCounter | None:
        """The counter for the open carton, or for the configured item when none is open; the
        pack hold comes from the carton's snapshot, else from the item."""
        values = self._carton_values(self._open) if self._open else self._config_values(item_config)
        if values is None:
            return None
        key = (*values, self._pack_hold_ms(item_config))
        if key != self._counter_key:
            self._counter = self._new_counter(key)
            self._counter_key = key
        return self._counter

    def _pack_hold_ms(self, item_config: dict) -> int:
        if self._open is not None:
            return self._open.pack_hold_s * 1000
        return config_value(item_config, "pack_hold_s") * 1000

    def _new_counter(self, key: tuple) -> PackCounter:
        target_g, tolerance_g, packs_per_carton, hold_ms = key
        packs_done = len(self._open.packs) if self._open else 0
        counter = self._counter_factory(
            target_g, tolerance_g, packs_per_carton - packs_done, hold_ms
        )
        counter.set_stable_band(self._config.scale_stable_band_g)
        self._require_empty_platform(counter)
        return counter

    def _require_empty_platform(self, counter: PackCounter) -> None:
        """A pack on the platform when the counter was reset must be removed first."""
        weight_g = self._reset_weight[0] if self._reset_weight else self._last_weight
        self._reset_weight = None
        if weight_g is not None:
            counter.feed(weight_g)
            counter.reset()

    @staticmethod
    def _carton_values(carton: CartonRecord) -> tuple:
        return carton.target_g, carton.tolerance_g, carton.packs_per_carton

    @staticmethod
    def _config_values(item_config: dict | None) -> tuple | None:
        if item_config is None:
            return None
        return item_config["target_g"], item_config["tolerance_g"], item_config["packs_per_carton"]

    def _record_pack(
        self, weight_g: int, item_config: dict, override: PackOverride | None = None
    ) -> None:
        self._login.touch()
        if self._open is None:
            current = self._login.current
            self._open = self._store.open_carton(
                item_config["item"],
                item_config["target_g"],
                item_config["tolerance_g"],
                item_config["packs_per_carton"],
                item_config["item_name"],
                item_config.get("items_per_pack", 1),
                operator_id=current.operator_id if current else None,
                operator_name=current.full_name if current else None,
                **{name: config_value(item_config, name) for name in BOX_SNAPSHOT_FIELDS},
            )
        self._store.add_pack(self._open.id, weight_g, override=override)
        self._open = self._store.current_open_carton()

    def _print_label(self, carton: CartonRecord, operator_id: str | None = None) -> None:
        with self._lock:
            data = self._begin_print(carton, "print" if carton.printed_at is None else "reprint")
        self._complete_print(carton, data, operator_id)

    def _begin_print(self, carton: CartonRecord, kind: str) -> bytes | None:
        """Mark the printer busy and render; None when another print is already running.

        A refused print never replaces the label job of a print that is still running.
        """
        if not self._print_lock.acquire(blocking=False):
            self._printer_error = PRINTER_BUSY_MESSAGE
            if self._label_job is None or self._label_job["phase"] != LABEL_PRINTING:
                self._label_job = self._new_job(carton, kind, LABEL_FAILED, PRINTER_BUSY_MESSAGE)
            return None
        self._is_printing = True
        try:
            data = self._render(carton)
        except Exception:
            self._label_job = self._new_job(carton, kind, LABEL_FAILED, LABEL_NOT_MADE)
            self._end_print()
            raise
        self._label_job = self._new_job(carton, kind, LABEL_PRINTING)
        return data

    def _new_job(
        self, carton: CartonRecord, kind: str, phase: str, error: str | None = None
    ) -> dict:
        """What the screen shows about one label print; the label preview comes from the carton."""
        return {
            "id": f"{self._job_prefix}-{next(self._job_numbers)}",
            "kind": kind,
            "phase": phase,
            "error": error,
            "code": carton.code,
            "box_no": carton.box_no,
            "item_name": carton.item_name or carton.item,
            "pack_count": len(carton.packs),
            "qty": carton.qty,
            "items_per_pack": carton.items_per_pack,
            "total_weight_g": carton.label_weight_g,
            "closed_at": _local_time(carton.closed_at),
            "reprint": carton.reprint_count + 1 if kind == "reprint" else 0,
            "is_partial": bool(carton.is_partial),
            "box_weighed": carton.is_box_weighed,
            "deadline_s": self._print_deadline_s(),
        }

    def _print_deadline_s(self) -> float:
        """Longest a print may take: the transport deadline covers the write and the drain."""
        timeout = getattr(self._printer, "timeout_seconds", None)
        return PRINT_DEADLINE_S if timeout is None else 2 * timeout

    def _complete_print(
        self, carton: CartonRecord, data: bytes | None, operator_id: str | None = None
    ) -> None:
        """Send the label without holding the service lock, so a hung printer blocks nothing.

        Whatever happens, the job ends (never left "printing") and the printer is freed in the
        same locked step, so no state shows a failed job while the label is still "printing".
        """
        if data is None:
            return
        error = LABEL_NOT_SENT
        try:
            error = self._send_label(data)
        finally:
            with self._lock:
                try:
                    self._record_print_result(carton, error, operator_id)
                finally:
                    if self._label_job is not None and self._label_job["phase"] == LABEL_PRINTING:
                        self._label_job = {**self._label_job, "phase": LABEL_FAILED,
                                           "error": error or LABEL_NOT_RECORDED}
                        self._printer_error = self._printer_error or LABEL_NOT_RECORDED
                    self._end_print()

    def _end_print(self) -> None:
        self._is_printing = self._is_queue_print = False
        self._print_lock.release()

    def _send_label(self, data: bytes) -> str | None:
        try:
            self._printer.send(data)
        except PrinterError as error:
            return str(error)
        except Exception as error:
            LOGGER.exception("Printer transport failed")
            return f"{LABEL_NOT_SENT} ({type(error).__name__}: {error})"
        return None

    def _record_print_result(
        self, carton: CartonRecord, error: str | None, operator_id: str | None = None
    ) -> None:
        self._printer_error = error
        self._note_printer_result(error)
        # Until the store has it, never send this label by itself again: it may be on paper.
        self._next_retry = self._monotonic() + PRINT_RETRY_S if error is not None else math.inf
        # A waiting label prints behind the work: the screen keeps showing what it showed.
        is_shown = not self._is_queue_print
        if error is not None:
            if is_shown and self._label_job is not None:
                self._label_job = {**self._label_job, "phase": LABEL_FAILED, "error": error}
            return
        if carton.printed_at is None:
            self._store.mark_printed(carton.id)
        else:
            self._store.mark_reprinted(carton.id, operator_id)
        self._next_retry = 0.0
        # The screen may still be saying that this very label waits.
        is_shown = is_shown or bool(
            self._label_job and self._label_job["code"] == carton.code
        )
        if is_shown and self._label_job is not None:
            self._label_job = {**self._label_job, "phase": LABEL_PRINTED, "error": None}
        self._last_closed = self._store.last_closed_carton()
        self._refresh_pending()

    def _render(self, carton: CartonRecord) -> bytes:
        return self._render_content(self._label_content(carton))

    def _render_content(self, content: LabelContent) -> bytes:
        render = render_tspl if self._options.label_language == "tspl" else render_zpl
        return render(content, self._config.label_size)

    def _label_content(self, carton: CartonRecord) -> LabelContent:
        return LabelContent(
            carton_code=carton.code,
            box_no=carton.box_no,
            shift_name=carton.shift_name,
            item_name=carton.item_name or carton.item,
            pack_count=len(carton.packs),
            total_weight_g=carton.label_weight_g,
            closed_at=datetime.fromisoformat(carton.closed_at).astimezone(),
            station_code=self._config.station_code,
            is_partial=carton.is_partial,
            items_per_pack=carton.items_per_pack,
            qty=carton.qty,
            operator_name=carton.operator_name if self._config.label_show_operator else None,
        )

    def _idle_verdict(self) -> Verdict:
        return Verdict(State.SCALE_UNAVAILABLE if self._last_weight is None else State.EMPTY)

    def _state(
        self, verdict: Verdict, item_config: dict | None, message: str | None = None
    ) -> StationState:
        shown = self._open or self._pending or self._last_closed
        is_closed_screen = self._is_closed_screen()
        listed = self._open or (shown if is_closed_screen else None)
        packs = listed.packs if listed else []
        values = self._carton_values(self._open) if self._open else self._config_values(item_config)
        target_g, tolerance_g, packs_per_carton = values or (None, None, 0)
        items_per_pack = listed.items_per_pack if listed else (item_config or {}).get("items_per_pack", 1)
        return StationState(
            verdict=str(verdict.state),
            delta_g=verdict.delta_g,
            hold_remaining_ms=verdict.hold_remaining_ms,
            weight_g=self._last_weight,
            pack_count=len(self._open.packs) if self._open else 0,
            packs_per_carton=packs_per_carton,
            carton_code=shown.code if shown else None,
            item_name=self._shown_item_name(item_config),
            target_g=target_g,
            tolerance_g=tolerance_g,
            is_carton_closed=is_closed_screen,
            sync_pending=self._store.count_unsynced(),
            sync_failed=self._store.count_failed(),
            is_online=self._online_probe(),
            **self._offline_fields(),
            **self._allow_fields(),
            reprints_left=self._reprints_left(),
            loose_active=self._loose_until is not None,
            opening_loose=self._opening_loose(),
            job_card=(self._store.limits().get("roll") or {}).get("job_card"),
            remove_pack=self._open is not None and not self._is_weighing()
            and self._counter is not None and self._counter.is_counted_pack_loaded,
            printer_error=self._visible_printer_error(),
            message=message,
            can_reprint=self._open is None and self._last_closed is not None,
            is_label_unprinted=self._pending is not None and not self._is_holding_for_print(),
            labels_queued=self._store.count_unprinted() - int(self._is_holding_for_print()),
            shift=self._shift_view(),
            shift_closed=self._shift_closed,
            pack_weights_g=[round(pack.weight_g) for pack in packs],
            total_weight_g=round(sum(pack.weight_g for pack in packs)),
            config_age_s=self._config_age_s(),
            items_per_pack=items_per_pack,
            qty=listed.qty if listed else 0,
            items=self._items,
            active_item=(item_config or {}).get("item", ""),
            item_switch_blocked=self._switch_blocked_reason(),
            item_notice=self._item_notice,
            devices=self._device_statuses(),
            label_job=self._label_job,
            reduce_motion=self._config.reduce_motion,
            pairing=self._pairing_view(),
            hold_total_ms=verdict.hold_total_ms,
            box=self._box_view(verdict),
            **self._login_fields(),
        )

    def _box_view(self, verdict: Verdict) -> dict | None:
        """What the box step shows: the expected box and its window, while the box waits."""
        if not self._is_weighing():
            return None
        carton = self._open
        centre_g, half_g = carton.box_window_g
        return {
            "expected_g": round(centre_g),
            "tolerance_g": round(half_g),
            "min_g": round(centre_g - half_g),
            "max_g": round(centre_g + half_g),
            "is_fixed": carton.has_fixed_box_limit,
            "net_g": carton.net_weight_g,
            "packing_g": round(carton.packing_weight_g),
            "steady_g": verdict.steady_g,
            "waiting_since": _local_clock(carton.weigh_started_at),
            "is_partial": bool(carton.is_partial),
        }

    def _login_fields(self) -> dict:
        current = self._login.current
        return {
            "login_required": self._login.required,
            "operator": current.public() if current else None,
            "locked": self._login.is_locked,
            "operators": self._login.tiles() if self._login.required else [],
            "lockouts": self._login.lockouts() if self._login.required else {},
            "login_message": self._login_message(),
            "carton_operator": self._carton_operator(),
        }

    def _shown_item_name(self, item_config: dict | None) -> str:
        """The open carton's own item name, otherwise the active item's."""
        if self._open is not None:
            return self._open.item_name or self._open.item
        return (item_config or {}).get("item_name", "")

    def _config_age_s(self) -> int | None:
        pulled_at = self._store.config_pulled_at()
        if pulled_at is None:
            return None
        return max(0, round((self._wall_clock() - pulled_at).total_seconds()))

    def begin_loose(self) -> None:
        """Stop counting packs while loose stock is on the scale."""
        with self._lock:
            if self._is_weighing():
                raise ValueError("Finish the box on the scale first")
            self._loose_until = self._monotonic() + LOOSE_TIMEOUT_S

    def cancel_loose(self) -> None:
        with self._lock:
            self._end_loose()

    def save_loose(self, packs_g: object, pieces_g: object) -> None:
        """Keep the loose packs and pieces left at shift end: the next shift's opening balance."""
        for value in (packs_g, pieces_g):
            if type(value) is not int or not 0 <= value <= LOOSE_LIMIT_G:
                raise ValueError("A loose weight must be whole grams, zero or more")
        with self._lock:
            roll = self._store.limits().get("roll")
            item_config = self._active_item_config()
            self._store.add_loose(
                packs_g, pieces_g, self._operator_id(), (item_config or {}).get("item"),
                roll["name"] if roll else None,
            )
            self._end_loose()

    def _end_loose(self) -> None:
        if self._loose_until is not None:
            self._loose_until = None
            self._counter_key = None  # whatever is still on the scale must be lifted first

    # --- shift count ---------------------------------------------------------------------------

    def _upcoming_shift(self) -> dict:
        """The shift a new count belongs to: the one covering now, or the next one when that
        one has already been closed."""
        limits = self._store.limits()
        shifts, names = limits.get("shifts", []), limits.get("shift_names")
        shift = shift_at(self._wall_clock().astimezone(), shifts, names)
        last = self._store.last_closed_shift()
        if last and (last["name"], last["shift_date"]) == (shift["name"], shift["date"]):
            shift = shift_at(shift["ends_at"] + timedelta(minutes=1), shifts, names)
        return shift

    def _running_shift(self) -> dict:
        """The running count, started if there is none. With login off a forgotten one is
        closed here, as there is no login to do it."""
        if not self._login.required:
            self._close_forgotten_shift()
        current = self._store.current_shift()
        if current is None:
            upcoming = self._upcoming_shift()
            current = self._store.start_shift(upcoming["name"], upcoming["date"], upcoming["ends_at"])
        return current

    def _close_forgotten_shift(self) -> None:
        current = self._store.current_shift()
        if current is None:
            return
        ends_at = datetime.fromisoformat(current["ends_at"])
        if self._wall_clock() >= ends_at + FORGOTTEN_SHIFT:
            totals = self._shift_totals(current["id"])
            if totals["boxes"]:
                self._store.close_shift(current["id"], None, None, True, totals)
                LOGGER.warning("%s shift of %s was not closed; closed automatically",
                               current["name"], current["shift_date"])

    def _shift_totals(self, shift_id: int) -> dict:
        return {
            **self._store.shift_totals(shift_id),
            "queued": self._store.count_unprinted(),
            "open_packs": len(self._open.packs) if self._open else 0,
        }

    def close_shift(self) -> None:
        """End the count: the next box is number 1 of the next shift. The operator logs out."""
        with self._lock:
            if self._is_holding_for_print():
                raise ValueError(PRINTER_BUSY)
            if self._loose_until is not None:
                raise ValueError(LOOSE_MESSAGE)
            current = self._store.current_shift()
            totals = self._shift_totals(current["id"]) if current else {"boxes": 0}
            if not totals["boxes"]:
                raise ValueError(NO_BOXES_IN_SHIFT)
            operator = self._login.current
            self._store.close_shift(
                current["id"], self._operator_id(), operator.full_name if operator else None,
                False, totals,
            )
            self._shift_closed = {"name": current["name"], "date": current["shift_date"], **totals}
            self._login.logout()

    def dismiss_shift(self) -> None:
        with self._lock:
            self._shift_closed = None

    def _shift_view(self) -> dict:
        current = self._store.current_shift()
        if current is None:
            upcoming = self._upcoming_shift()
            return {"name": upcoming["name"], "boxes": 0, "packs": 0, "pieces": 0, "grams": 0,
                    "queued": 0, "open_packs": 0, "overdue": False}
        ends_at = datetime.fromisoformat(current["ends_at"])
        return {"name": current["name"], **self._shift_totals(current["id"]),
                "overdue": self._wall_clock() >= ends_at}

    def _shift_start(self) -> datetime:
        """Per-shift counts (reprints, loose) start at the clock's shift, or at a later close."""
        shifts = self._store.limits().get("shifts", [])
        start = shift_start(self._wall_clock().astimezone(), shifts)
        last = self._store.last_closed_shift()
        if last:
            start = max(start, datetime.fromisoformat(last["closed_at"]).astimezone())
        return start

    def _opening_loose(self) -> dict | None:
        """The last count of an earlier shift, until the first box of this one is closed."""
        last = self._store.last_loose()
        if last is None or not (last["packs_g"] or last["pieces_g"]):
            return None
        counted = datetime.fromisoformat(last["counted_at"]).astimezone()
        start = self._shift_start()
        if counted >= start or self._store.count_cartons_closed_since(start):
            return None
        return {"packs_g": last["packs_g"], "pieces_g": last["pieces_g"],
                "at": counted.strftime("%d %b %H:%M")}

    def _is_missing_job_card(self) -> bool:
        limits = self._store.limits()
        return bool(limits.get("needs_job_card")) and not (limits.get("roll") or {}).get("job_card")

    def _reprints_left(self) -> int | None:
        limits = self._store.limits()
        limit = limits.get("reprint_limit_per_shift")
        if not limit:
            return None
        return max(0, limit - self._store.count_reprints_since(self._shift_start()))

    def _allow_fields(self) -> dict:
        limits = self._store.limits()
        per_roll = limits.get("allow_weight_per_roll")
        if not per_roll:
            return {}
        roll = limits.get("roll")
        if roll is None:
            return {"allow_left": per_roll}
        left = max(0, per_roll - self._store.count_allowed_packs(roll["name"]))
        return {
            "allow_left": left,
            "allow_weight_g": self._offered_weight_g(limits) if left else None,
            "roll_batch": roll["batch_no"],
        }

    def _offered_weight_g(self, limits: dict) -> int | None:
        """The counter's steady out-of-range reading, when it is within the allowed extra."""
        item_config = self._active_item_config()
        if (self._pending is not None or self._is_weighing() or self._login.is_locked
                or self._settings_problem(item_config) is not None or self._last_weight is None):
            return None
        counter = self._counter_for(item_config)
        steady_g = counter.steady_outside_g() if counter else None
        if steady_g is None:
            return None
        values = self._carton_values(self._open) if self._open else self._config_values(item_config)
        target_g, tolerance_g, _packs = values
        limit_g = tolerance_g + limits.get("allow_weight_extra_g", 0)
        return steady_g if abs(steady_g - target_g) <= limit_g else None

    def allow_weight(self, reason: str | None, weight_g: object, supervisor_id: str | None) -> None:
        """Supervisor override: count the steady out-of-range pack on the platform.

        weight_g is the reading the supervisor confirmed; it must still be the steady one.
        """
        with self._lock:
            reason = _override_reason(reason)
            limits = self._store.limits()
            roll = limits.get("roll")
            if roll is None:
                raise ValueError(NO_ROLL)
            used = self._store.count_allowed_packs(roll["name"])
            if used >= (limits.get("allow_weight_per_roll") or 0):
                raise ValueError(NO_ALLOWED_PACKS)
            steady_g = self._offered_weight_g(limits)
            if steady_g is None or not _is_number(weight_g):
                raise ValueError(PACK_NOT_OFFERED)
            if abs(steady_g - weight_g) > self._config.scale_stable_band_g:
                raise ValueError(BOX_CHANGED)
            item_config = self._active_item_config()
            counter = self._counter_for(item_config)
            self._record_pack(steady_g, item_config, PackOverride(reason, supervisor_id, roll["name"]))
            counter.accept_outside(steady_g)
            LOGGER.warning("Pack of %s g allowed on roll %s by supervisor %s: %s", steady_g,
                           roll["batch_no"], supervisor_id or "(login off)", reason)

    def _offline_fields(self) -> dict:
        """Since when the ERP has not answered; empty while online or before the first answer."""
        last = None if self._online_probe() else self._store.last_online_at()
        if last is None:
            return {}
        now = self._wall_clock().astimezone()
        local = last.astimezone()
        since = local.strftime("%H:%M" if local.date() == now.date() else "%d %b %H:%M")
        return {"offline_since": since, "offline_s": max(0, round((now - local).total_seconds()))}

    def _visible_printer_error(self) -> str | None:
        if self._is_holding_for_print():
            return None
        return self._printer_error or self._unprinted_error()


def default_device_setup(scale: Scale, printer: PrinterTransport) -> DeviceSetup:
    """Device choices guessed from the transports when the service was given none (tests, tools).

    Without a config file and builders, device changes are refused.
    """
    scale_choice = (
        DeviceChoice("simulated")
        if isinstance(scale, SimulatedScale)
        else DeviceChoice("serial", getattr(scale, "_port", None))
    )
    printer_port = getattr(printer, "path", None) or getattr(printer, "port", None)
    printer_choice = (
        DeviceChoice("simulated")
        if isinstance(printer, SimulatedPrinter)
        else DeviceChoice("usb", printer_port)
    )
    return DeviceSetup(scale=scale_choice, printer=printer_choice, list_ports=list_ports)


def _packs(count: int) -> str:
    return f"{count} {'pack' if count == 1 else 'packs'}"


def _is_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return math.isfinite(value)


def _override_reason(reason: object) -> str:
    """The stripped reason of a box override, 1 to 200 characters."""
    text = reason.strip() if isinstance(reason, str) else ""
    if not text:
        raise ValueError(OVERRIDE_NEEDS_REASON)
    if len(text) > SKIP_REASON_LIMIT:
        raise ValueError(OVERRIDE_REASON_TOO_LONG)
    return text


def _local_time(closed_at: str | None) -> str | None:
    if closed_at is None:
        return None
    return datetime.fromisoformat(closed_at).astimezone().isoformat(timespec="seconds")


def _local_clock(at: str | None) -> str | None:
    """A stored UTC time as local HH:MM."""
    if at is None:
        return None
    return datetime.fromisoformat(at).astimezone().strftime("%H:%M")


def _close(transport: object) -> None:
    close = getattr(transport, "close", None)
    if close is not None:
        try:
            close()
        except Exception:
            LOGGER.exception("Closing the replaced device failed")
