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
import threading
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import UTC, datetime

from packstation.config import StationConfig
from packstation.devices import (
    KINDS,
    PRINTER,
    SCALE,
    SCAN_SECONDS,
    DeviceChoice,
    DeviceSetup,
    describe,
    list_ports,
    make_test_label,
    printer_status,
    save_choice,
    scale_status,
    validate_choice,
)
from packstation.printing.label import LabelContent
from packstation.printing.transport import PrinterError, PrinterTransport, SimulatedPrinter
from packstation.printing.tspl import render_tspl
from packstation.printing.zpl import render_zpl
from packstation.scale.base import Scale
from packstation.scale.simulated import SimulatedScale
from packstation.store import CartonRecord, CartonStore, complete_item_config
from packstation.weighing import EMPTY_BELOW_G, PackCounter, State, Verdict

LOGGER = logging.getLogger(__name__)
NO_CONFIGURATION_MESSAGE = "No station configuration yet"
PRINTER_BUSY_MESSAGE = "Printer is busy"
SKIP_REASON_LIMIT = 200
SWITCH_REFUSED_MESSAGE = "Finish the open carton first"
SWITCH_BLOCKED_BY_CARTON = "Finish the carton to switch"
SWITCH_BLOCKED_BY_LABEL = "Print the label to switch"
DEVICE_COMMANDS = frozenset({"devices", "test_device", "set_device", "scan_devices"})
NO_SCALE_READING = "No reading from the scale"
LABEL_PRINTING, LABEL_PRINTED, LABEL_FAILED, LABEL_SKIPPED = "printing", "printed", "failed", "skipped"
LABEL_NOT_MADE = "The label could not be made"
LABEL_NOT_SENT = "The label could not be sent"
LABEL_NOT_RECORDED = "The label print could not be recorded"
PRINT_DEADLINE_S = 15.0  # a printer without its own write deadline
CounterFactory = Callable[[float, float, int], PackCounter]


def default_counter_factory(
    target_g: float, tolerance_g: float, packs_per_carton: int
) -> PackCounter:
    return PackCounter(round(target_g), round(tolerance_g), packs_per_carton)


@dataclass(frozen=True)
class RuntimeOptions:
    label_language: str = "zpl"
    allow_simulation: bool = False


@dataclass(frozen=True)
class StationState:
    """Snapshot the operator interface renders.

    is_carton_closed shows the closed screen: from the close until the platform changes between
    empty and loaded, and always while a label is unprinted. can_reprint holds from the close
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

    label_job describes the latest carton label print, for the close/print animation: id (new
    for every print), kind (close: printed as the carton closed; print: an unprinted label
    printed again; reprint: a printed label printed again, reprint is its number), phase
    (printing, printed, failed or skipped), error, and what the label shows (code, item_name,
    pack_count, qty, items_per_pack, total_weight_g, closed_at in local time, is_partial).
    It is None until a carton label is printed, and after a restart unless a label is unprinted.
    It only describes; is_label_unprinted stays what blocks packing. reduce_motion asks the
    screen for still pictures instead of movement (station config).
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
    pack_weights_g: list[int] = field(default_factory=list)
    total_weight_g: int = 0
    config_age_s: int | None = None
    items_per_pack: int = 1
    qty: int = 0
    items: list[dict] = field(default_factory=list)
    active_item: str = ""
    item_switch_blocked: str | None = None
    item_notice: str | None = None
    devices: list[dict] = field(default_factory=list)
    label_job: dict | None = None
    reduce_motion: bool = False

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
    ):
        self._config = config
        self._scale = scale
        self._printer = printer
        self._store = store
        self._counter_factory = counter_factory
        self._options = options
        self._online_probe = online_probe
        self._config_refresher = config_refresher
        self._wall_clock = wall_clock
        self._lock = threading.RLock()
        self._print_lock = threading.Lock()
        self._is_printing = False
        self._open = store.current_open_carton()
        self._last_closed = store.last_closed_carton()
        self._printer_error: str | None = None
        self._pending = store.oldest_unprinted_carton()
        self._counter: PackCounter | None = None
        self._counter_key: tuple | None = None
        self._last_weight: int | None = None
        self._last_is_stable = True
        self._reset_weight: tuple[int | None] | None = None
        self._last_state: StationState | None = None
        self._closed_platform_loaded: bool | None = None if self._last_closed is None else True
        self._items: list[dict] = []
        self._item_notice = store.get_item_notice()
        self._devices = devices or default_device_setup(scale, printer)
        self._allow_simulation = options.allow_simulation
        self._printer_fault: str | None = None
        self._printer_ok: bool | None = None
        self._job_prefix = uuid.uuid4().hex[:8]
        self._job_numbers = itertools.count(1)
        self._label_job: dict | None = None
        if self._pending is not None:
            self._label_job = self._new_job(
                self._pending, "print", LABEL_FAILED, f"Label not printed for {self._pending.code}"
            )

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
        """Packs are refused until the oldest unprinted label has been printed."""
        if self._is_printing:
            message = f"Printing the label for {self._pending.code}..."
        else:
            message = f"Print the label for {self._pending.code} first"
        return self._state(self._idle_verdict(), item_config, message)

    def tick(self) -> StationState:
        """One polling step; a failing step yields an error state instead of raising."""
        with self._lock:
            try:
                self._last_state = self._poll()
            except Exception as error:  # noqa: BLE001 - weighing must keep reporting
                self._last_state = self._error_state(error)
            return self._last_state

    def _poll(self) -> StationState:
        reading = self._scale.read()
        self._last_weight = reading.weight_g if reading else None
        self._last_is_stable = reading.is_stable if reading else True
        self._update_closed_screen()
        item_config = self._active_item_config()
        if self._pending is not None:
            return self._blocked_state(item_config)
        counter = self._counter_for(item_config)
        if counter is None:
            return self._state(self._idle_verdict(), item_config, NO_CONFIGURATION_MESSAGE)
        verdict = counter.feed(self._last_weight, self._last_is_stable)
        if verdict.state == State.ACCEPTED:
            self._record_pack(verdict.accepted_weight_g, item_config)
        return self._state(verdict, item_config)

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
        return self._pending is not None or self._closed_platform_loaded is not None

    def _error_state(self, error: Exception) -> StationState:
        """Block acceptance, make the counter agree with the store again, and report."""
        self._reset_weight = (self._last_weight,)
        self._last_weight = None
        self._counter_key = None
        with contextlib.suppress(Exception):
            self._open = self._store.current_open_carton()
        base = self._last_state or StationState.blank()
        return replace(
            base,
            verdict=str(State.SCALE_UNAVAILABLE),
            weight_g=None,
            message=f"Station error: {type(error).__name__}",
        )

    def close_carton(self, partial: bool = False) -> CartonRecord:
        """Close the open carton and print its label.

        A PrinterError never reopens or loses the carton: it is reported through
        printer_error (the command still replies ok) and the label can be reprinted. The
        carton counts as unprinted from the moment it closes, so no pack is accepted
        while the printer works.
        """
        with self._lock:
            carton = self._require_open()
            is_partial = partial and len(carton.packs) < carton.packs_per_carton
            closed = self._store.close_carton(carton.id, is_partial)
            self._finish_open_carton()
            self._last_closed = closed
            self._begin_closed_screen()
            self._refresh_pending()
            data = self._begin_print(closed, "close")
        self._complete_print(closed, data)
        with self._lock:
            return self._last_closed

    def close_partial(self) -> CartonRecord:
        """Explicitly close the carton early; the label shows the real pack count."""
        return self.close_carton(partial=True)

    def void_carton(self) -> None:
        """Cancel the open carton so it is never synced."""
        with self._lock:
            carton = self._require_open()
            self._store.void_carton(carton.id)
            self._finish_open_carton()

    def reprint_last(self) -> None:
        """Print the last closed carton again with the same code and log the reprint."""
        with self._lock:
            self._last_closed = self._last_closed or self._store.last_closed_carton()
            target = self._pending or self._last_closed
            if target is None:
                raise ValueError("No closed carton to reprint")
        self._print_label(target)
        with self._lock:
            if self._printer_error is not None:
                raise PrinterError(self._printer_error)

    def skip_label(self, reason: str | None) -> None:
        """Supervisor action: count the oldest unprinted carton as labelled by hand."""
        reason = (reason or "").strip()[:SKIP_REASON_LIMIT]
        if not reason:
            raise ValueError("A reason is required to skip a label")
        with self._lock:
            if self._is_printing:
                raise ValueError(PRINTER_BUSY_MESSAGE)
            if self._pending is None:
                raise ValueError("No unprinted label to skip")
            self._store.skip_label(self._pending.id, reason)
            LOGGER.warning("Label for %s skipped by a supervisor: %s", self._pending.code, reason)
            if self._label_job is not None and self._label_job["code"] == self._pending.code:
                self._label_job = {**self._label_job, "phase": LABEL_SKIPPED}
            self._printer_error = None
            self._last_closed = self._store.last_closed_carton()
            self._refresh_pending()

    def select_item(self, item: str | None) -> None:
        """Make another listed item active; only between cartons, never with a label waiting."""
        with self._lock:
            if self._open is not None:
                raise ValueError(SWITCH_REFUSED_MESSAGE)
            if self._pending is not None:
                raise ValueError(f"Print the label for {self._pending.code} first")
            items = self._item_list(self._store.get_item_config())
            chosen = next((entry for entry in items if entry["item"] == item), None)
            if chosen is None:
                raise ValueError(f"Item {item} is not set up for this station")
            self._set_item_notice(None)
            self._make_active(chosen)

    def _make_active(self, item_config: dict) -> None:
        """Persist and log the active item; a new item rebuilds the counter for its target."""
        previous = self._store.get_active_item()
        if previous == item_config:
            return
        self._store.set_active_item(item_config)
        old_item = previous["item"] if previous else None
        if old_item == item_config["item"]:
            return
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

    def _set_item_notice(self, text: str | None) -> None:
        if text != self._item_notice:
            self._store.set_item_notice(text)
            self._item_notice = text

    def _switch_blocked_reason(self) -> str | None:
        if self._open is not None:
            return SWITCH_BLOCKED_BY_CARTON
        if self._pending is not None:
            return SWITCH_BLOCKED_BY_LABEL
        return None

    def handle_command(self, request: dict) -> dict:
        """Run one interface command and return the reply line.

        Replies to device commands name the command (and device), so the Devices dialog can
        tell them apart; those commands are answered out of order by the socket server.
        """
        name = request.get("cmd")
        echo = {}
        if name in DEVICE_COMMANDS:
            echo = {"cmd": name}
            if "device" in request:
                echo["device"] = request["device"]
        try:
            extra = self._dispatch(name, request)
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
        commands = {
            "close_carton": self.close_carton,
            "close_partial": self.close_partial,
            "void": self.void_carton,
            "reprint": self.reprint_last,
            "retry_failed": self.retry_failed,
            "refresh_config": self.refresh_config,
        }
        if name in commands:
            result = commands[name]()
            return result if isinstance(result, dict) else None
        if name == "skip_label":
            self.skip_label(request.get("reason"))
            return None
        if name == "select_item":
            self.select_item(request.get("item"))
            return None
        if name == "devices":
            return self.device_overview()
        if name == "test_device":
            return self.test_device(request.get("device"))
        if name == "set_device":
            return self.set_device(request.get("device"), request.get("kind"), request.get("port"))
        if name == "scan_devices":
            return self.scan_devices(request.get("bluetooth", True))
        if name == "sim_weight" and self._allow_simulation:
            self._scale.set_weight(int(request["grams"]))
            return None
        raise ValueError(f"Unknown command: {name}")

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

    def set_device(self, device: object, kind: object, port: object) -> dict:
        """Check, save and apply a device choice; the station keeps running throughout.

        The choice is written to the config file first (atomically), then the new transport
        replaces the old one. A scale of another kind waits for the open carton; a change
        between a real and a simulated printer waits for unprinted labels (as at start-up).
        A Bluetooth address is paired first (only that device).
        """
        choice = validate_choice(device, kind, port)
        setup = self._devices
        if setup.config_path is None or setup.build_scale is None or setup.build_printer is None:
            raise ValueError("Device changes need the station config file")
        with self._lock:
            self._check_device_change(device, choice)
        if choice.is_address and setup.bluetooth is not None:
            setup.bluetooth.pair(choice.port)
        built = setup.build_scale(choice) if device == SCALE else setup.build_printer(choice)
        try:
            with self._lock:
                self._check_device_change(device, choice)
                try:
                    save_choice(setup.config_path, device, choice)
                except (OSError, ValueError) as error:
                    raise ValueError(f"Could not save the device setting: {error}") from error
                replaced = self._apply_device(device, choice, built)
        except Exception:
            _close(built)
            raise
        _close(replaced)
        LOGGER.info("%s set to %s", device.capitalize(), describe(choice))
        return {"device": device, "kind": choice.kind, "port": choice.port}

    def _check_device_change(self, device: str, choice: DeviceChoice) -> None:
        if device == SCALE:
            if choice.kind != self._devices.scale.kind and self._open is not None:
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
                exists=setup.exists,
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

    def _counter_for(self, item_config: dict | None) -> PackCounter | None:
        """The counter for the open carton, or for the configured item when none is open."""
        values = self._carton_values(self._open) if self._open else self._config_values(item_config)
        if values is None:
            return None
        if values != self._counter_key:
            self._counter = self._new_counter(values)
            self._counter_key = values
        return self._counter

    def _new_counter(self, values: tuple) -> PackCounter:
        target_g, tolerance_g, packs_per_carton = values
        packs_done = len(self._open.packs) if self._open else 0
        counter = self._counter_factory(target_g, tolerance_g, packs_per_carton - packs_done)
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

    def _record_pack(self, weight_g: int, item_config: dict) -> None:
        if self._open is None:
            self._open = self._store.open_carton(
                item_config["item"],
                item_config["target_g"],
                item_config["tolerance_g"],
                item_config["packs_per_carton"],
                item_config["item_name"],
                item_config.get("items_per_pack", 1),
            )
            self._set_item_notice(None)
        self._store.add_pack(self._open.id, weight_g)
        self._open = self._store.current_open_carton()

    def _print_label(self, carton: CartonRecord) -> None:
        with self._lock:
            data = self._begin_print(carton, "print" if carton.printed_at is None else "reprint")
        self._complete_print(carton, data)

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
            "item_name": carton.item_name or carton.item,
            "pack_count": len(carton.packs),
            "qty": carton.qty,
            "items_per_pack": carton.items_per_pack,
            "total_weight_g": round(sum(pack.weight_g for pack in carton.packs)),
            "closed_at": _local_time(carton.closed_at),
            "reprint": carton.reprint_count + 1 if kind == "reprint" else 0,
            "is_partial": bool(carton.is_partial),
            "deadline_s": self._print_deadline_s(),
        }

    def _print_deadline_s(self) -> float:
        """Longest a print may take: the transport deadline covers the write and the drain."""
        timeout = getattr(self._printer, "timeout_seconds", None)
        return PRINT_DEADLINE_S if timeout is None else 2 * timeout

    def _complete_print(self, carton: CartonRecord, data: bytes | None) -> None:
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
                    self._record_print_result(carton, error)
                finally:
                    if self._label_job is not None and self._label_job["phase"] == LABEL_PRINTING:
                        self._label_job = {**self._label_job, "phase": LABEL_FAILED,
                                           "error": error or LABEL_NOT_RECORDED}
                        self._printer_error = self._printer_error or LABEL_NOT_RECORDED
                    self._end_print()

    def _end_print(self) -> None:
        self._is_printing = False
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

    def _record_print_result(self, carton: CartonRecord, error: str | None) -> None:
        self._printer_error = error
        self._note_printer_result(error)
        if error is not None:
            if self._label_job is not None:
                self._label_job = {**self._label_job, "phase": LABEL_FAILED, "error": error}
            return
        if carton.printed_at is None:
            self._store.mark_printed(carton.id)
        else:
            self._store.mark_reprinted(carton.id)
        if self._label_job is not None:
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
            item_name=carton.item_name or carton.item,
            pack_count=len(carton.packs),
            total_weight_g=round(sum(pack.weight_g for pack in carton.packs)),
            closed_at=datetime.fromisoformat(carton.closed_at).astimezone(),
            station_code=self._config.station_code,
            is_partial=carton.is_partial,
            items_per_pack=carton.items_per_pack,
            qty=carton.qty,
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
            printer_error=self._visible_printer_error(),
            message=message,
            can_reprint=self._open is None and self._last_closed is not None,
            is_label_unprinted=self._pending is not None and not self._is_printing,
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
        )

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

    def _visible_printer_error(self) -> str | None:
        if self._is_printing:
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


def _local_time(closed_at: str | None) -> str | None:
    if closed_at is None:
        return None
    return datetime.fromisoformat(closed_at).astimezone().isoformat(timespec="seconds")


def _close(transport: object) -> None:
    close = getattr(transport, "close", None)
    if close is not None:
        try:
            close()
        except Exception:
            LOGGER.exception("Closing the replaced device failed")
