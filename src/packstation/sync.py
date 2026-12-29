"""Background sync of closed cartons to ERPNext."""

import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import requests

from packstation.config import StationConfig
from packstation.health import FIELDS as HEALTH_FIELDS
from packstation.operators import parse_operator_reply
from packstation.store import CartonRecord, CartonStore
from packstation.weighing import (
    DEFAULT_BOX_HOLD_S,
    DEFAULT_PACK_HOLD_S,
    box_settings_problem,
    settings_problem,
)

LOGGER = logging.getLogger(__name__)

INITIAL_BACKOFF_S = 5
MAXIMUM_BACKOFF_S = 300
REQUEST_TIMEOUT_S = 10
EXCERPT_LIMIT = 200
AUTH_STATUSES = (401, 403)
TRANSIENT_STATUSES = (404, 408, 425, 429)
SYNCED, STOP, QUARANTINED, MISSING = "synced", "stop", "quarantined", "missing"
METHOD_PATH = "/api/method/ob_packstation.api."
DESCRIPTION_LIMIT = 300
# Telemetry sent with each config pull for the ERP's Station Health; nothing else leaves.
TELEMETRY_TEXT_FIELDS = ("scale_state", "printer_state", "software_version")
TELEMETRY_TEXT_LIMIT = 64
CREDENTIAL_PATTERN = re.compile(
    r"(?i)(?:authorization\s*[:=]\s*)?token\s+\S+|authorization\s*[:=]\s*\S+"
)


class InvalidMasterData(ValueError):
    """The ERP sent item data the station must not weigh against."""


@dataclass(frozen=True)
class ItemConfig:
    item: str
    item_name: str
    target_g: float
    tolerance_g: float
    packs_per_carton: int
    items_per_pack: int = 1
    packing_weight_g: int = 0
    box_tolerance_g: int = 0
    pack_hold_s: int = DEFAULT_PACK_HOLD_S
    box_hold_s: int = DEFAULT_BOX_HOLD_S
    box_min_g: int = 0  # a fixed box limit, both 0 when the item has none
    box_max_g: int = 0


class SyncWorker:
    """Pushes cartons and pulls item config without ever raising on network errors."""

    def __init__(
        self,
        store: CartonStore,
        config: StationConfig,
        session: requests.Session | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], object] | None = None,
        telemetry: Callable[[], dict] | None = None,
    ):
        self._store = store
        self._config = config
        self._session = session or requests.Session()
        self._stop = threading.Event()
        self._pull_lock = threading.Lock()
        self._clock = clock
        self._sleep = sleep or self._stop.wait
        self._push_due = self._config_due = 0.0
        self.retry_delay_s = 0
        self.config_retry_delay_s = 0
        self._last_attempt_succeeded: bool | None = None
        self._label_taken: str | None = None
        self._label_endpoint_missing = False
        self._box_warned = False
        self._telemetry = telemetry

    @property
    def last_attempt_succeeded(self) -> bool | None:
        return self._last_attempt_succeeded

    @last_attempt_succeeded.setter
    def last_attempt_succeeded(self, succeeded: bool) -> None:
        self._last_attempt_succeeded = succeeded
        if succeeded:
            self._store.mark_online()

    def push_pending(self) -> int:
        """Send unsynced cartons oldest first, then later reprints; stop at a transient failure."""
        synced = 0
        for carton in self._store.unsynced_cartons():
            if self._stop.is_set():
                return synced
            outcome = self._push(carton)
            if outcome == STOP:
                return synced
            if outcome == SYNCED:
                self._store.mark_synced(carton.code, carton.reprint_count, self._label_taken)
                synced += 1
        if self.push_labels() == STOP:
            return synced
        self.push_reprints()
        self.push_loose()
        self.push_shifts()
        return synced

    def push_loose(self) -> None:
        """Send the loose counts; an ERP app without receive_loose keeps them waiting."""
        for count in self._store.unsynced_loose():
            if self._stop.is_set() or self._push_loose_count(count) != SYNCED:
                return

    def _push_loose_count(self, count: dict) -> str:
        body = {"count": {
            # The station's row number and time: the same count posted twice is stored once.
            "uid": f"{self._config.station_code}-{count['id']}-{count['counted_at']}",
            "station_code": self._config.station_code,
            "counted_at": count["counted_at"],
            "operator_id": count["operator_id"],
            "item": count["item"],
            "roll_run": count["roll_run"],
            "packs_weight_g": count["packs_g"],
            "pieces_weight_g": count["pieces_g"],
        }}
        try:
            reply = self._request("post", "receive_loose", body)
        except requests.RequestException as error:
            LOGGER.warning("Loose count not sent: %s", self._describe(error))
            return self._back_off()
        status = reply.status_code
        if status == 404:
            return MISSING
        if status >= 500 or status in AUTH_STATUSES or status in TRANSIENT_STATUSES:
            LOGGER.warning("ERP returned %s for a loose count", status)
            return self._back_off()
        if status != 200:
            LOGGER.error("ERP rejected a loose count with %s, not retried: %s",
                         status, getattr(reply, "text", "")[:EXCERPT_LIMIT])
        self._store.mark_loose_synced(count["id"])
        self.retry_delay_s = 0
        self.last_attempt_succeeded = True
        return SYNCED

    def push_shifts(self) -> None:
        """Send the closed shifts; an ERP app without receive_shift_close keeps them waiting."""
        for shift in self._store.unsynced_shifts():
            if self._stop.is_set() or self._push_shift(shift) != SYNCED:
                return

    def _push_shift(self, shift: dict) -> str:
        body = {"shift": {
            "uid": f"{self._config.station_code}-{shift['id']}-{shift['started_at']}",
            "station_code": self._config.station_code,
            "shift_name": shift["name"],
            "shift_date": shift["shift_date"],
            "started_at": shift["started_at"],
            "closed_at": shift["closed_at"],
            "closed_by_id": shift["closed_by"],
            "closed_automatically": bool(shift["auto"]),
            "boxes": shift["boxes"],
            "packs": shift["packs"],
            "pieces": shift["pieces"],
            "total_weight_grams": shift["grams"],
        }}
        try:
            reply = self._request("post", "receive_shift_close", body)
        except requests.RequestException as error:
            LOGGER.warning("Shift close not sent: %s", self._describe(error))
            return self._back_off()
        status = reply.status_code
        if status == 404:
            return MISSING
        if status >= 500 or status in AUTH_STATUSES or status in TRANSIENT_STATUSES:
            LOGGER.warning("ERP returned %s for a shift close", status)
            return self._back_off()
        if status != 200:
            LOGGER.error("ERP rejected a shift close with %s, not retried: %s",
                         status, getattr(reply, "text", "")[:EXCERPT_LIMIT])
        self._store.mark_shift_synced(shift["id"])
        self.retry_delay_s = 0
        self.last_attempt_succeeded = True
        return SYNCED

    def push_labels(self) -> str | None:
        """Tell the ERP the label outcome of cartons it already has (update_label).

        Sent once per carton; a transient failure backs off like a carton push (STOP), a refusal
        is logged and not repeated (the carton stays synced). An ERP app without update_label
        (404) keeps every label pending, is logged once, and never slows the carton pushes.
        """
        for carton in self._store.labels_to_sync():
            if self._stop.is_set():
                return STOP
            outcome = self._push_label(carton)
            if outcome == STOP:
                return STOP
            if outcome == MISSING:
                return None
        return None

    def _push_label(self, carton: CartonRecord) -> str:
        label = label_fields(carton)
        body = {
            "carton_code": carton.code,
            "label_status": label["label_status"],
            "label_printed_at": label["label_printed_at"],
            "skipped_by": label["label_skipped_by"],
            "reason": label["label_skip_reason"],
        }
        try:
            reply = self._request("post", "update_label", body)
        except requests.RequestException as error:
            LOGGER.warning("Label of %s not sent: %s", carton.code, self._describe(error))
            return self._back_off()
        status = reply.status_code
        if status == 404:
            if not self._label_endpoint_missing:
                LOGGER.warning(
                    "The ERP has no update_label (older ob_packstation app): label outcomes"
                    " stay pending on the station until it is upgraded"
                )
                self._label_endpoint_missing = True
            return MISSING
        if status >= 500 or status in AUTH_STATUSES or status in TRANSIENT_STATUSES:
            LOGGER.warning("ERP returned %s for the label of %s", status, carton.code)
            return self._back_off()
        self._label_endpoint_missing = False
        if status == 200:
            self._store.mark_label_synced(carton.code, label["label_status"])
        else:
            LOGGER.error(
                "ERP refused the label of %s with %s, not retried: %s",
                carton.code, status, getattr(reply, "text", "")[:EXCERPT_LIMIT],
            )
            self._store.mark_label_synced(carton.code, f"rejected {status}")
        self.retry_delay_s = 0
        self.last_attempt_succeeded = True
        return SYNCED

    def push_reprints(self) -> None:
        """Tell the ERP the new reprint count of cartons it already has (update_reprint).

        The ERP keeps the higher count, so sending again is harmless. A rejection that a retry
        cannot fix is logged and not repeated.
        """
        for code, count in self._store.reprints_to_sync():
            if self._stop.is_set() or self._push_reprint(code, count) == STOP:
                return

    def _push_reprint(self, code: str, count: int) -> str:
        body = {"carton_code": code, "reprint_count": count}
        try:
            reply = self._request("post", "update_reprint", body)
        except requests.RequestException as error:
            LOGGER.warning("Reprint count of %s not sent: %s", code, self._describe(error))
            return self._back_off()
        status = reply.status_code
        if status >= 500 or status in AUTH_STATUSES or status in TRANSIENT_STATUSES:
            LOGGER.warning("ERP returned %s for the reprint count of %s", status, code)
            return self._back_off()
        if status != 200:
            LOGGER.error(
                "ERP rejected the reprint count of %s with %s, not retried: %s",
                code, status, getattr(reply, "text", "")[:EXCERPT_LIMIT],
            )
        self._store.mark_reprint_synced(code, count)
        self.retry_delay_s = 0
        self.last_attempt_succeeded = True
        return SYNCED

    def pull_config(self) -> ItemConfig | None:
        """Fetch the station's item config and cache it; None when unavailable.

        One pull at a time: an operator refresh and the background timer never overlap.
        """
        with self._pull_lock:
            return self._pull_config()

    def pull_config_now(self) -> bool:
        """Operator refresh: pull the item config immediately; True when it was updated."""
        return self.pull_config() is not None

    def _pull_config(self) -> ItemConfig | None:
        """The item config, then (when the ERP answered at all) the operator list."""
        try:
            reply = self._request("get", "get_station_config", None, self._telemetry_query())
        except requests.RequestException as error:
            LOGGER.warning("Config pull failed: %s", self._describe(error))
            self.config_retry_delay_s = next_delay(self.config_retry_delay_s)
            self.last_attempt_succeeded = False
            return None
        self._pull_operators()
        try:
            item_config, items = parse_station_config(reply)
        except InvalidMasterData as error:
            LOGGER.error("Ignoring invalid master data from the ERP: %s", error)
            self.config_retry_delay_s = next_delay(self.config_retry_delay_s)
            self.last_attempt_succeeded = True
            return None
        except (requests.RequestException, ValueError, KeyError, TypeError) as error:
            LOGGER.warning("Config pull failed: %s", self._describe(error))
            self.config_retry_delay_s = next_delay(self.config_retry_delay_s)
            self.last_attempt_succeeded = False
            return None
        self.config_retry_delay_s = 0
        self.last_attempt_succeeded = True
        self._store.save_item_config(vars(item_config))
        self._store.save_item_list([vars(item) for item in items])
        self._store.save_limits(read_limits(reply.json()["message"]))
        self._store.mark_config_pulled()
        return item_config

    def _telemetry_query(self) -> dict:
        """The station's telemetry as query values of the config pull; none when it fails.

        An ERP app older than telemetry ignores the values (Frappe passes a whitelisted method
        only the arguments it names), so the pull works against either app.
        """
        if self._telemetry is None:
            return {}
        try:
            return telemetry_query(self._telemetry())
        except Exception as error:  # noqa: BLE001 - telemetry must never stop the pull
            LOGGER.warning("Telemetry not sent: %s", type(error).__name__)
            return {}

    def _pull_operators(self) -> None:
        """Cache the operators allowed at this station; any failure keeps the cached list.

        An ERP app without get_station_operators (older than operator login) is not an error
        worth more than a log line: logins then use the cache, or none is possible yet.
        """
        try:
            # POST: the reply holds hashes, and a GET could be kept by a caching proxy.
            reply = self._request("post", "get_station_operators", {})
            if reply.status_code != 200:
                raise ValueError(f"status {reply.status_code}")
            operators, hashing = parse_operator_reply(reply.json()["message"])
        except (requests.RequestException, ValueError, KeyError, TypeError) as error:
            LOGGER.warning("Operator list not pulled: %s", self._describe(error))
            return
        self._store.save_operators(operators, hashing)

    def run_forever(self, interval_s: float = 10.0) -> None:
        """Sync until stop() is called; push and config pull each keep their own timer."""
        self._push_due = self._config_due = self._clock()
        while not self._stop.is_set():
            self._run_cycle(interval_s)

    def stop(self) -> None:
        self._stop.set()

    def _run_cycle(self, interval_s: float) -> None:
        try:
            self._run_due_tasks(interval_s)
        except Exception as error:  # noqa: BLE001 - the sync thread must never die
            LOGGER.error("Sync cycle failed: %s", self._describe(error))
            earliest = self._clock() + (self.retry_delay_s or interval_s)
            self._push_due = max(self._push_due, earliest)
            self._config_due = max(self._config_due, earliest)
        self._sleep(max(min(self._push_due, self._config_due) - self._clock(), 0.0))

    def _run_due_tasks(self, interval_s: float) -> None:
        if self._clock() >= self._push_due:
            self.push_pending()
            self._push_due = self._clock() + (self.retry_delay_s or interval_s)
        if self._clock() >= self._config_due:
            self.pull_config()
            self._config_due = self._clock() + (self.config_retry_delay_s or interval_s)

    def _push(self, carton: CartonRecord) -> str:
        """Posting is safe to repeat: ERPNext dedupes on the carton code."""
        body = {"carton": carton_payload(carton, self._config)}
        self._label_taken = None
        try:
            reply = self._request("post", "receive_carton", body)
            status = reply.status_code
            if status == 200:
                message = reply.json()["message"]
                require_created(message)
                sent = body["carton"].get("label_status")
                # The ERP took the label with the carton only when its reply says so.
                if sent is not None and message.get("label_status") == sent:
                    self._label_taken = sent
                self._warn_if_box_not_stored(body["carton"], message)
                self.retry_delay_s = 0
                self.last_attempt_succeeded = True
                return SYNCED
        except (requests.RequestException, ValueError, KeyError, TypeError) as error:
            LOGGER.warning("Carton %s not sent: %s", carton.code, self._describe(error))
            return self._back_off()
        return self._handle_rejection(carton, status, getattr(reply, "text", ""))

    def _warn_if_box_not_stored(self, sent: dict, message: dict) -> None:
        if not sent.get("box_weighed") or "box_weighed" in message or self._box_warned:
            return
        self._box_warned = True
        LOGGER.warning("The ERP did not store the box weight (older ob_packstation app)")

    def _handle_rejection(self, carton: CartonRecord, status: int, text: str) -> str:
        excerpt = text[:EXCERPT_LIMIT]
        if status >= 500 or status in AUTH_STATUSES or status in TRANSIENT_STATUSES:
            level = logging.ERROR if status in AUTH_STATUSES else logging.WARNING
            LOGGER.log(level, "ERP returned %s for %s: %s", status, carton.code, excerpt)
            return self._back_off()
        LOGGER.error("ERP rejected %s with %s, quarantined: %s", carton.code, status, excerpt)
        self._store.mark_sync_failed(carton.code, status, excerpt)
        self.retry_delay_s = 0
        self.last_attempt_succeeded = True
        return QUARANTINED

    def _back_off(self) -> str:
        self.retry_delay_s = next_delay(self.retry_delay_s)
        self.last_attempt_succeeded = False
        return STOP

    def _describe(self, error: Exception) -> str:
        return describe(error, (self._config.api_key, self._config.api_secret))

    def _request(self, verb: str, method: str, body: dict | None, query: dict | None = None):
        send = getattr(self._session, verb)
        return send(
            self._config.erp_url.rstrip("/") + METHOD_PATH + method,
            headers={"Authorization": f"token {self._config.api_key}:{self._config.api_secret}"},
            timeout=REQUEST_TIMEOUT_S,
            **({"json": body} if body is not None else {}),
            **({"params": query} if query else {}),
        )


def telemetry_query(values: dict) -> dict:
    """Only the known telemetry: a whole backlog from 0, and texts cut to their cap.

    Anything else (another key, a wrong type, an empty text) is left out.
    """
    if not isinstance(values, dict):
        return {}
    query = {}
    pending = values.get("sync_pending")
    if isinstance(pending, int) and not isinstance(pending, bool) and pending >= 0:
        query["sync_pending"] = pending
    for key in TELEMETRY_TEXT_FIELDS:
        text = values.get(key)
        if isinstance(text, str) and text.strip():
            query[key] = text.strip()[:TELEMETRY_TEXT_LIMIT]
    for key in HEALTH_FIELDS:
        number = values.get(key)
        if isinstance(number, (int, float)) and not isinstance(number, bool):
            query[key] = number
    return query


def parse_station_config(reply) -> tuple[ItemConfig, list[ItemConfig]]:
    """The default item and every item the station may pack (the default first).

    Any shape problem raises ValueError/KeyError/TypeError.
    An invalid default refuses the whole reply (InvalidMasterData); an invalid or repeated
    extra item is left out and logged, so one bad row never stops the station. An ERP without
    an item list lists only its item.
    """
    if reply.status_code != 200:
        raise ValueError(f"status {reply.status_code}")
    message = reply.json()["message"]
    default = read_item_config(message)
    require_valid_master_data(default)
    rows = message.get("items", [])
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("items must be a list of objects")
    items = [default]
    for row in rows:
        item_config = read_item_config(row)
        if any(item_config.item == listed.item for listed in items):
            continue
        try:
            require_valid_master_data(item_config)
        except InvalidMasterData as error:
            LOGGER.error("Leaving out item %r: %s", item_config.item, error)
            continue
        items.append(item_config)
    return default, items


def read_limits(message: dict) -> dict:
    """The supervisor limits and the open roll; an ERP without them, or a bad value, leaves the
    feature off rather than failing the pull."""
    limits = {}
    for key in ("allow_weight_per_roll", "allow_weight_extra_g", "reprint_limit_per_shift"):
        value = message.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            limits[key] = value
    roll = message.get("roll")
    if isinstance(roll, dict) and isinstance(roll.get("name"), str):
        limits["roll"] = {"name": roll["name"], "batch_no": str(roll.get("batch_no") or "")}
        if isinstance(roll.get("job_card"), str):
            limits["roll"]["job_card"] = roll["job_card"]
    if message.get("needs_job_card") is True:
        limits["needs_job_card"] = True
    shifts = message.get("shifts")
    if isinstance(shifts, list):
        limits["shifts"] = [
            [str(shift.get("from_time")), str(shift.get("to_time"))]
            for shift in shifts if isinstance(shift, dict)
        ]
        names = [shift.get("shift_name") for shift in shifts if isinstance(shift, dict)]
        if any(names):
            limits["shift_names"] = [str(name or "") for name in names]
    return limits


def read_item_config(message: dict) -> ItemConfig:
    return ItemConfig(
        item=message["item"],
        item_name=message["item_name"],
        target_g=message["target_weight_grams"],
        tolerance_g=message["tolerance_grams"],
        packs_per_carton=message["packs_per_carton"],
        items_per_pack=message.get("items_per_pack", 1),
        packing_weight_g=message.get("packing_weight_grams", 0),
        box_tolerance_g=message.get("box_tolerance_grams", 0),
        pack_hold_s=message.get("pack_hold_seconds", DEFAULT_PACK_HOLD_S),
        box_hold_s=message.get("box_hold_seconds", DEFAULT_BOX_HOLD_S),
        box_min_g=message.get("box_min_weight_grams", 0),
        box_max_g=message.get("box_max_weight_grams", 0),
    )


def is_number(value) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def require_valid_master_data(item_config: ItemConfig) -> None:
    """Refuse values that would make the station accept wrong packs or never close a carton."""
    problems = []
    if not isinstance(item_config.item, str) or not item_config.item.strip():
        problems.append("item is empty")
    if not is_number(item_config.target_g) or item_config.target_g <= 0:
        problems.append(f"target_weight_grams {item_config.target_g!r} must be above 0")
    tolerance = settings_problem(item_config.target_g, item_config.tolerance_g)
    if tolerance and "tolerance" in tolerance:
        problems.append(tolerance)
    if not isinstance(item_config.packs_per_carton, int) or item_config.packs_per_carton <= 0:
        problems.append(
            f"packs_per_carton {item_config.packs_per_carton!r} must be a whole number above 0"
        )
    if (
        not isinstance(item_config.items_per_pack, int)
        or isinstance(item_config.items_per_pack, bool)
        or item_config.items_per_pack <= 0
    ):
        problems.append(
            f"items_per_pack {item_config.items_per_pack!r} must be a whole number above 0"
        )
    if not problems:
        box_problem = box_settings_problem(
            item_config.target_g, item_config.tolerance_g, item_config.packing_weight_g,
            item_config.box_tolerance_g, item_config.pack_hold_s, item_config.box_hold_s,
        )
        if box_problem:
            problems.append(box_problem)
        low, high = item_config.box_min_g, item_config.box_max_g
        if (low or high) and not (is_number(low) and is_number(high) and 0 < low < high):
            problems.append(f"box_min_g {low!r} and box_max_g {high!r} must both be 0 or min below max")
    if problems:
        raise InvalidMasterData("invalid master data: " + "; ".join(problems))


def require_created(message) -> None:
    """Reject a 200 reply that lacks the receive_carton result."""
    if not isinstance(message, dict) or "created" not in message:
        raise ValueError("malformed receive_carton reply")


def next_delay(current: int) -> int:
    """Double the retry delay from the initial value up to the cap."""
    return min(current * 2 or INITIAL_BACKOFF_S, MAXIMUM_BACKOFF_S)


def describe(error: Exception, secrets: tuple[str, ...] = ()) -> str:
    """Error type and message for the log, with credentials removed."""
    text = CREDENTIAL_PATTERN.sub("***", f"{type(error).__name__}: {error}")
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text[:DESCRIPTION_LIMIT]


def label_fields(carton: CartonRecord) -> dict:
    """The label outcome of a carton whose label printed or was skipped (by hand), else {}.

    A skip carries the supervisor who confirmed it and the fixed reason; its time is the skip.
    """
    if carton.printed_at is None:
        return {}
    skipped = carton.label_skipped_reason is not None
    return {
        "label_status": "Skipped" if skipped else "Printed",
        "label_printed_at": carton.label_skipped_at or carton.printed_at if skipped
        else carton.printed_at,
        "label_skipped_by": carton.label_skipped_by if skipped else None,
        "label_skip_reason": carton.label_skipped_reason if skipped else None,
    }


def box_fields(carton: CartonRecord) -> dict:
    """The box weigh result of a carton; a carton that did not weigh its box says so."""
    limits = {
        "box_min_weight_grams": round(carton.box_min_g),
        "box_max_weight_grams": round(carton.box_max_g),
    } if carton.has_fixed_box_limit else {}
    return {
        **limits,
        "box_weighed": carton.is_box_weighed,
        "packing_weight_grams": round(carton.packing_weight_g),
        "box_tolerance_grams": round(carton.box_tolerance_g),
        "expected_gross_grams": _rounded(carton.expected_gross_g),
        "gross_weight_grams": _rounded(carton.gross_weight_g),
        "box_override": carton.box_override,
        "override_reason": carton.override_reason,
        "override_supervisor": carton.override_supervisor,
    }


def _rounded(grams: float | None) -> int | None:
    return None if grams is None else round(grams)


def shift_fields(carton: CartonRecord) -> dict:
    """The station's shift and box number; empty for a box from before shifts were counted."""
    if carton.box_no is None:
        return {}
    return {"box_no": carton.box_no, "shift_name": carton.shift_name,
            "shift_date": carton.shift_date}


def pack_override_fields(pack) -> dict:
    """Why and by whom a pack outside the window was counted; empty for an ordinary pack."""
    if pack.override_reason is None:
        return {}
    return {
        "override_reason": pack.override_reason,
        "override_supervisor": pack.override_supervisor,
    }


def carton_payload(carton: CartonRecord, config: StationConfig) -> dict:
    """Build the receive_carton payload for a closed carton (with its label once done)."""
    weights = [round(pack.weight_g) for pack in carton.packs]
    return {
        **label_fields(carton),
        **shift_fields(carton),
        "carton_code": carton.code,
        "station_code": config.station_code,
        "item": carton.item,
        "item_name": carton.item_name or carton.item,
        "pack_count": len(carton.packs),
        "packs_per_carton": carton.packs_per_carton,
        "items_per_pack": carton.items_per_pack,
        "qty": carton.qty,
        "total_weight_grams": sum(weights),
        "target_weight_grams": round(carton.target_g),
        "tolerance_grams": round(carton.tolerance_g),
        "is_partial": carton.is_partial,
        "closed_at": carton.closed_at,
        "reprint_count": carton.reprint_count,
        "operator_id": carton.operator_id,
        "closed_by_id": carton.closed_by_id,
        **box_fields(carton),
        "packs": [
            {"sequence": number, "weight_grams": weight, "weighed_at": pack.weighed_at,
             **pack_override_fields(pack)}
            for number, (pack, weight) in enumerate(zip(carton.packs, weights), start=1)
        ],
    }
