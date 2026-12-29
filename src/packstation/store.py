"""SQLite store that owns all carton state."""

import contextlib
import json
import os
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from packstation.codes import generate_carton_code
from packstation.operators import BadgeHashing, CachedOperator
from packstation.weighing import DEFAULT_BOX_HOLD_S, DEFAULT_PACK_HOLD_S

SYNC_EXCERPT_LIMIT = 200
CONFIG_PULLED_AT = "config_pulled_at"
LAST_ONLINE_AT = "last_online_at"
LIMITS = "limits"
ITEM_LIST = "item_list"
ACTIVE_ITEM = "active_item"
ITEM_NOTICE = "item_notice"
BADGE_HASHING = "badge_hashing"
OPERATORS_PULLED_AT = "operators_pulled_at"
BADGE_ATTEMPTS = "badge_attempts"
OPERATOR_COLUMNS = (
    "operator_id", "full_name", "role", "pin_salt", "pin_iterations", "pin_hash", "badge_hash"
)
ITEM_CONFIG_FIELDS = (
    "item", "item_name", "target_g", "tolerance_g", "packs_per_carton", "items_per_pack",
    "packing_weight_g", "box_tolerance_g", "pack_hold_s", "box_hold_s", "box_min_g", "box_max_g",
)
# Values for fields an older cache or an older ERPNext app does not have.
ITEM_CONFIG_DEFAULTS = {
    "items_per_pack": 1,
    "packing_weight_g": 0,
    "box_tolerance_g": 0,
    "box_min_g": 0,
    "box_max_g": 0,
    "pack_hold_s": DEFAULT_PACK_HOLD_S,
    "box_hold_s": DEFAULT_BOX_HOLD_S,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS cartons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    item TEXT NOT NULL,
    target_g REAL NOT NULL,
    tolerance_g REAL NOT NULL,
    packs_per_carton INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    is_partial INTEGER NOT NULL DEFAULT 0,
    opened_at TEXT NOT NULL,
    closed_at TEXT,
    printed_at TEXT,
    reprint_count INTEGER NOT NULL DEFAULT 0,
    synced INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS packs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    carton_id INTEGER NOT NULL REFERENCES cartons(id),
    weight_g REAL NOT NULL,
    weighed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reprints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    carton_id INTEGER NOT NULL REFERENCES cartons(id),
    reprinted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS loose_counts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    counted_at TEXT NOT NULL,
    packs_g INTEGER NOT NULL,
    pieces_g INTEGER NOT NULL,
    operator_id TEXT,
    item TEXT,
    roll_run TEXT,
    synced INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS shift_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    shift_date TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    closed_at TEXT,
    closed_by TEXT,
    closed_by_name TEXT,
    auto INTEGER NOT NULL DEFAULT 0,
    totals TEXT,
    synced INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS item_config (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS item_switches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    switched_at TEXT NOT NULL,
    old_item TEXT,
    new_item TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS operators (
    operator_id TEXT PRIMARY KEY,
    position INTEGER NOT NULL,
    full_name TEXT NOT NULL,
    role TEXT NOT NULL,
    pin_salt TEXT,
    pin_iterations INTEGER,
    pin_hash TEXT,
    badge_hash TEXT
);
CREATE TABLE IF NOT EXISTS operator_lockouts (
    operator_id TEXT PRIMARY KEY,
    failures INTEGER NOT NULL,
    locked_until TEXT
);
CREATE TABLE IF NOT EXISTS operator_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    operator_id TEXT,
    carton_code TEXT,
    detail TEXT
);
"""
ADDED_COLUMNS = {
    "cartons": (
        ("sync_failed_status", "INTEGER"),
        ("sync_failed_body", "TEXT"),
        ("item_name", "TEXT"),
        ("label_skipped_reason", "TEXT"),
        ("label_skipped_at", "TEXT"),
        ("reprint_synced_count", "INTEGER"),
        ("items_per_pack", "INTEGER NOT NULL DEFAULT 1"),
        ("operator_id", "TEXT"),
        ("operator_name", "TEXT"),
        ("closed_by_id", "TEXT"),
        ("label_skipped_by", "TEXT"),
        ("shift_id", "INTEGER"),
        ("box_no", "INTEGER"),
        ("shift_name", "TEXT"),
        ("shift_date", "TEXT"),
        # The label outcome the ERP acknowledged (Printed / Skipped), or "rejected <status>";
        # NULL while the ERP has not heard it.
        ("label_synced", "TEXT"),
        # Box weigh (snapshots at open; NULL on legacy rows reads as off / the default holds).
        ("packing_weight_g", "REAL"),
        ("box_tolerance_g", "REAL"),
        ("pack_hold_s", "INTEGER"),
        ("box_hold_s", "INTEGER"),
        ("expected_gross_g", "REAL"),
        ("weigh_started_at", "TEXT"),
        ("gross_weight_g", "REAL"),
        ("box_weighed_at", "TEXT"),
        ("box_override", "INTEGER NOT NULL DEFAULT 0"),
        ("override_reason", "TEXT"),
        ("override_supervisor", "TEXT"),
        # A fixed box limit (min to max gross); NULL or 0 means packs + packing +- tolerance.
        ("box_min_g", "REAL"),
        ("box_max_g", "REAL"),
    ),
    "packs": (
        ("override_reason", "TEXT"),
        ("override_supervisor", "TEXT"),
        ("override_run", "TEXT"),
    ),
    "reprints": (("operator_id", "TEXT"),),
    "item_switches": (("operator_id", "TEXT"),),
}
PACKS_INDEX = "CREATE INDEX IF NOT EXISTS packs_by_carton ON packs (carton_id)"
METADATA_UPSERT = (
    "INSERT INTO metadata (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value"
)
UNSYNCED_FILTER = "status = 'closed' AND synced = 0 AND sync_failed_status IS NULL"
# The carton being built: packs going in ('open') or the closed box on the scale ('weighing').
CURRENT_STATUSES = ("open", "weighing")


@dataclass(frozen=True)
class PackRecord:
    weight_g: float
    weighed_at: str
    override_reason: str | None = None  # set on a pack accepted outside the window
    override_supervisor: str | None = None


@dataclass(frozen=True)
class PackOverride:
    """A supervisor accepting a pack outside its window, counted against a roll."""

    reason: str
    supervisor_id: str | None
    run: str


@dataclass(frozen=True)
class FailedCarton:
    code: str
    http_status: int
    body_excerpt: str


@dataclass(frozen=True)
class BoxOverride:
    """A supervisor accepting a box whose weight is outside its tolerance."""

    reason: str
    supervisor_id: str | None


@dataclass(frozen=True)
class JournalEvent:
    """A journal line written in the same transaction as the carton change it records."""

    kind: str
    operator_id: str | None
    detail: str | None = None


@dataclass(frozen=True)
class CartonRecord:
    id: int
    code: str
    item: str
    target_g: float
    tolerance_g: float
    packs_per_carton: int
    status: str
    is_partial: bool
    closed_at: str | None
    reprint_count: int
    packs: list[PackRecord] = field(default_factory=list)
    printed_at: str | None = None
    item_name: str | None = None
    label_skipped_reason: str | None = None
    label_skipped_at: str | None = None
    items_per_pack: int = 1
    operator_id: str | None = None
    operator_name: str | None = None
    closed_by_id: str | None = None
    label_skipped_by: str | None = None
    packing_weight_g: float = 0
    box_tolerance_g: float = 0
    pack_hold_s: int = DEFAULT_PACK_HOLD_S
    box_hold_s: int = DEFAULT_BOX_HOLD_S
    expected_gross_g: float | None = None
    weigh_started_at: str | None = None
    gross_weight_g: float | None = None
    box_weighed_at: str | None = None
    box_override: bool = False
    override_reason: str | None = None
    override_supervisor: str | None = None
    box_min_g: float = 0
    box_max_g: float = 0
    box_no: int | None = None  # the box number within its shift
    shift_name: str | None = None
    shift_date: str | None = None

    @property
    def qty(self) -> int:
        """Pieces in the carton: packs times the items per pack snapshotted at open."""
        return len(self.packs) * self.items_per_pack

    @property
    def net_weight_g(self) -> int:
        """The sum of the rounded pack weights (the ERP's total_weight_grams)."""
        return sum(round(pack.weight_g) for pack in self.packs)

    @property
    def weighs_box(self) -> bool:
        """The item snapshotted at open has its closed box weighed."""
        return self.box_tolerance_g > 0 or self.has_fixed_box_limit

    @property
    def has_fixed_box_limit(self) -> bool:
        return self.box_max_g > 0

    @property
    def box_window_g(self) -> tuple[float, float]:
        """The centre and half width of the accepted gross weight."""
        if self.has_fixed_box_limit:
            return (self.box_min_g + self.box_max_g) / 2, (self.box_max_g - self.box_min_g) / 2
        return self.expected_gross_g, self.box_tolerance_g

    @property
    def is_box_weighed(self) -> bool:
        return self.gross_weight_g is not None

    @property
    def label_weight_g(self) -> int:
        """What the label prints: the box reading when weighed, else the net."""
        return round(self.gross_weight_g) if self.is_box_weighed else self.net_weight_g


def config_value(item_config: dict, name: str):
    """A field of the item config; fields with a default may be missing."""
    if name in ITEM_CONFIG_DEFAULTS:
        return item_config.get(name, ITEM_CONFIG_DEFAULTS[name])
    return item_config[name]


def complete_item_config(item_config: dict) -> dict:
    """The item config fields in their fixed order, defaults filled in."""
    complete = {name: config_value(item_config, name) for name in ITEM_CONFIG_FIELDS}
    # A fixed box limit is only there for an item that has one.
    return {name: value for name, value in complete.items()
            if value or name not in ("box_min_g", "box_max_g")}


def utc_now() -> datetime:
    return datetime.now(UTC)


class CartonStore:
    """Durable carton storage: WAL with full synchronous writes.

    The database also caches the operators' PIN and badge hashes, so it is made readable by its
    owner only.
    """

    def __init__(
        self,
        db_path: Path,
        station_code: str = "STATION",
        clock: Callable[[], datetime] = utc_now,
    ):
        self._station_code = station_code
        self._clock = clock
        self._lock = threading.RLock()
        self.operators_version = 0
        self._connection = sqlite3.connect(db_path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA synchronous=FULL")
        with self._connection:
            self._connection.executescript(SCHEMA)
            self._upgrade_schema()
        _make_private(Path(db_path))

    def open_carton(
        self,
        item: str,
        target_g: float,
        tolerance_g: float,
        packs_per_carton: int,
        item_name: str | None = None,
        items_per_pack: int = 1,
        operator_id: str | None = None,
        operator_name: str | None = None,
        packing_weight_g: float = 0,
        box_tolerance_g: float = 0,
        pack_hold_s: int = DEFAULT_PACK_HOLD_S,
        box_hold_s: int = DEFAULT_BOX_HOLD_S,
        box_min_g: float = 0,
        box_max_g: float = 0,
    ) -> CartonRecord:
        """Start a new carton with a fresh code; only one may be open or weighing.

        The item and its settings, items per pack and the box weigh settings included, are
        snapshotted on the carton (a later config change applies from the next carton), and so
        is the operator logged in (who packs it).
        """
        with self._lock, self._connection:
            if self.current_open_carton() is not None:
                raise ValueError("A carton is already open")
            cursor = self._connection.execute(
                "INSERT INTO cartons (code, item, target_g, tolerance_g, packs_per_carton,"
                " opened_at, item_name, items_per_pack, operator_id, operator_name,"
                " packing_weight_g, box_tolerance_g, pack_hold_s, box_hold_s, box_min_g, box_max_g)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (generate_carton_code(self._station_code), item, target_g, tolerance_g,
                 packs_per_carton, self._timestamp(), item_name, items_per_pack, operator_id,
                 operator_name, packing_weight_g, box_tolerance_g, pack_hold_s, box_hold_s,
                 box_min_g, box_max_g),
            )
            return self._load(cursor.lastrowid)

    def add_pack(
        self,
        carton_id: int,
        weight_g: float,
        at: datetime | None = None,
        override: PackOverride | None = None,
    ) -> None:
        """Record an accepted pack on an open carton.

        The pack that fills a carton that weighs its box also starts the box weigh, in the
        same transaction: after a power cut the carton is either open without the pack or
        weighing with it.
        """
        with self._lock, self._connection:
            carton = self._load(carton_id)
            if carton.status != "open":
                raise ValueError("Carton is not open")
            if len(carton.packs) >= carton.packs_per_carton:
                raise ValueError("Carton is already full")
            self._connection.execute(
                "INSERT INTO packs (carton_id, weight_g, weighed_at, override_reason,"
                " override_supervisor, override_run) VALUES (?, ?, ?, ?, ?, ?)",
                (carton_id, weight_g, self._timestamp(at),
                 override and override.reason, override and override.supervisor_id,
                 override and override.run),
            )
            if carton.weighs_box and len(carton.packs) + 1 == carton.packs_per_carton:
                self._begin_weighing(self._load(carton_id), is_partial=False, at=at)

    def start_box_weigh(
        self, carton_id: int, is_partial: bool, event: JournalEvent | None = None
    ) -> CartonRecord:
        """Close an open carton early (or a full one) into the box weigh step; the event is
        journalled in the same transaction."""
        with self._lock, self._connection:
            carton = self._load(carton_id)
            self._check_can_close(carton, is_partial)
            if not carton.weighs_box:
                raise ValueError("Carton does not weigh its box")
            self._begin_weighing(carton, is_partial)
            self._journal(event, carton.code)
            return self._load(carton_id)

    def close_weighed_carton(
        self,
        carton_id: int,
        gross_weight_g: float,
        closed_by_id: str | None,
        override: BoxOverride | None = None,
        event: JournalEvent | None = None,
    ) -> CartonRecord:
        """Accept the box: status, gross, acceptance time, closer, any override and the event
        journalling it in one write."""
        if override is not None and not override.reason.strip():
            raise ValueError("A box override needs a reason")
        with self._lock, self._connection:
            carton = self._load(carton_id)
            if carton.status != "weighing":
                raise ValueError("Carton is not weighing")
            now = self._timestamp()
            self._connection.execute(
                "UPDATE cartons SET status = 'closed', closed_at = ?, closed_by_id = ?,"
                " gross_weight_g = ?, box_weighed_at = ?, box_override = ?,"
                " override_reason = ?, override_supervisor = ? WHERE id = ?",
                (now, closed_by_id, gross_weight_g, now, int(override is not None),
                 override.reason.strip() if override else None,
                 override.supervisor_id if override else None, carton_id),
            )
            self._number_box(carton_id)
            self._journal(event, carton.code)
            return self._load(carton_id)

    def _number_box(self, carton_id: int) -> None:
        """The next box number of the running shift (inside the caller's write)."""
        shift = self.current_shift()
        if shift is None:
            return
        self._connection.execute(
            "UPDATE cartons SET shift_id = ?, shift_name = ?, shift_date = ?, box_no ="
            " (SELECT COUNT(*) + 1 FROM cartons WHERE shift_id = ?) WHERE id = ?",
            (shift["id"], shift["name"], shift["shift_date"], shift["id"], carton_id),
        )

    def current_shift(self) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM shift_sessions WHERE closed_at IS NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def last_closed_shift(self) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM shift_sessions WHERE closed_at IS NOT NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def start_shift(self, name: str, shift_date: str, ends_at: datetime) -> dict:
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO shift_sessions (name, shift_date, started_at, ends_at)"
                " VALUES (?, ?, ?, ?)",
                (name, shift_date, self._timestamp(), self._timestamp(ends_at)),
            )
        return self.current_shift()

    def shift_totals(self, shift_id: int) -> dict:
        with self._lock:
            boxes = self._connection.execute(
                "SELECT COUNT(*), MIN(box_no), MAX(box_no) FROM cartons WHERE shift_id = ?",
                (shift_id,),
            ).fetchone()
            packs = self._connection.execute(
                "SELECT COUNT(*), COALESCE(SUM(ROUND(weight_g)), 0),"
                " COALESCE(SUM(items_per_pack), 0) FROM packs JOIN cartons ON"
                " cartons.id = packs.carton_id WHERE shift_id = ?",
                (shift_id,),
            ).fetchone()
        return {"boxes": boxes[0], "first_box": boxes[1], "last_box": boxes[2],
                "packs": packs[0], "grams": round(packs[1]), "pieces": packs[2]}

    def close_shift(self, shift_id: int, closed_by: str | None, closed_by_name: str | None,
                    auto: bool, totals: dict) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE shift_sessions SET closed_at = ?, closed_by = ?, closed_by_name = ?,"
                " auto = ?, totals = ? WHERE id = ?",
                (self._timestamp(), closed_by, closed_by_name, int(auto), json.dumps(totals),
                 shift_id),
            )

    def unsynced_shifts(self) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM shift_sessions WHERE closed_at IS NOT NULL AND synced = 0 ORDER BY id"
            ).fetchall()
        return [{**dict(row), **json.loads(row["totals"])} for row in rows]

    def mark_shift_synced(self, shift_id: int) -> None:
        with self._lock, self._connection:
            self._connection.execute("UPDATE shift_sessions SET synced = 1 WHERE id = ?", (shift_id,))

    def current_open_carton(self) -> CartonRecord | None:
        """Return the carton being built to resume (open or weighing its box), if any."""
        with self._lock:
            row = self._connection.execute(
                "SELECT id FROM cartons WHERE status IN (?, ?)", CURRENT_STATUSES
            ).fetchone()
            return self._load(row["id"]) if row else None

    def last_closed_carton(self) -> CartonRecord | None:
        """The most recently closed carton, printed or not."""
        with self._lock:
            row = self._connection.execute(
                "SELECT id FROM cartons WHERE status = 'closed' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return self._load(row["id"]) if row else None

    def oldest_unprinted_carton(self) -> CartonRecord | None:
        """The earliest closed carton whose label has not been printed."""
        with self._lock:
            row = self._connection.execute(
                "SELECT id FROM cartons WHERE status = 'closed' AND printed_at IS NULL"
                " ORDER BY id LIMIT 1"
            ).fetchone()
            return self._load(row["id"]) if row else None

    def count_unprinted(self) -> int:
        """Closed cartons whose label still waits for the printer."""
        with self._lock:
            return self._connection.execute(
                "SELECT COUNT(*) FROM cartons WHERE status = 'closed' AND printed_at IS NULL"
            ).fetchone()[0]

    def close_carton(
        self,
        carton_id: int,
        is_partial: bool,
        closed_by_id: str | None = None,
        event: JournalEvent | None = None,
    ) -> CartonRecord:
        """Close a carton; fewer packs than planned requires is_partial. A carton that weighs
        its box closes only through start_box_weigh and close_weighed_carton. The event is
        journalled in the same transaction."""
        with self._lock, self._connection:
            carton = self._load(carton_id)
            self._check_can_close(carton, is_partial)
            if carton.weighs_box:
                raise ValueError("Carton weighs its box; start the box weigh")
            self._connection.execute(
                "UPDATE cartons SET status = 'closed', is_partial = ?, closed_at = ?,"
                " closed_by_id = ? WHERE id = ?",
                (int(is_partial), self._timestamp(), closed_by_id, carton_id),
            )
            self._number_box(carton_id)
            self._journal(event, carton.code)
            return self._load(carton_id)

    def void_carton(self, carton_id: int) -> None:
        """Cancel the carton being built (open or weighing) so it is never synced."""
        with self._lock, self._connection:
            if self._load(carton_id).status not in CURRENT_STATUSES:
                raise ValueError("Only an open or weighing carton can be voided")
            self._connection.execute(
                "UPDATE cartons SET status = 'voided' WHERE id = ?", (carton_id,)
            )

    def mark_printed(self, carton_id: int) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE cartons SET printed_at = ? WHERE id = ?",
                (self._timestamp(), carton_id),
            )

    def skip_label(self, carton_id: int, reason: str, skipped_by: str | None = None) -> None:
        """Count a carton as printed because a supervisor handled the label by hand."""
        with self._lock, self._connection:
            now = self._timestamp()
            self._connection.execute(
                "UPDATE cartons SET printed_at = ?, label_skipped_reason = ?,"
                " label_skipped_at = ?, label_skipped_by = ? WHERE id = ?",
                (now, reason, now, skipped_by, carton_id),
            )

    def mark_reprinted(self, carton_id: int, operator_id: str | None = None) -> int:
        """Log a reprint of the same code (and who asked) and return the new reprint count."""
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO reprints (carton_id, reprinted_at, operator_id) VALUES (?, ?, ?)",
                (carton_id, self._timestamp(), operator_id),
            )
            self._connection.execute(
                "UPDATE cartons SET reprint_count = reprint_count + 1 WHERE id = ?",
                (carton_id,),
            )
            return self._load(carton_id).reprint_count

    def count_reprints_since(self, start: datetime) -> int:
        with self._lock:
            return self._connection.execute(
                "SELECT COUNT(*) FROM reprints WHERE reprinted_at >= ?", (self._timestamp(start),)
            ).fetchone()[0]

    def add_loose(self, packs_g: int, pieces_g: int, operator_id: str | None,
                  item: str | None, roll_run: str | None) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO loose_counts (counted_at, packs_g, pieces_g, operator_id, item,"
                " roll_run) VALUES (?, ?, ?, ?, ?, ?)",
                (self._timestamp(), packs_g, pieces_g, operator_id, item, roll_run),
            )

    def last_loose(self) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM loose_counts ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def unsynced_loose(self) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM loose_counts WHERE synced = 0 ORDER BY id"
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_loose_synced(self, count_id: int) -> None:
        with self._lock, self._connection:
            self._connection.execute("UPDATE loose_counts SET synced = 1 WHERE id = ?", (count_id,))

    def count_cartons_closed_since(self, start: datetime) -> int:
        with self._lock:
            return self._connection.execute(
                "SELECT COUNT(*) FROM cartons WHERE closed_at >= ?", (self._timestamp(start),)
            ).fetchone()[0]

    def reprint_log(self, carton_id: int) -> list[tuple[str | None]]:
        """Who asked for each reprint of a carton, oldest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT operator_id FROM reprints WHERE carton_id = ? ORDER BY id", (carton_id,)
            ).fetchall()
        return [(row[0],) for row in rows]

    def unsynced_cartons(self) -> list[CartonRecord]:
        """Closed cartons not yet confirmed by the ERP, oldest first."""
        with self._lock:
            rows = self._connection.execute(
                f"SELECT id FROM cartons WHERE {UNSYNCED_FILTER} ORDER BY id"
            ).fetchall()
            return [self._load(row["id"]) for row in rows]

    def count_unsynced(self) -> int:
        """How many closed cartons still wait for the ERP, without loading them."""
        with self._lock:
            sql = f"SELECT COUNT(*) FROM cartons WHERE {UNSYNCED_FILTER}"
            return self._connection.execute(sql).fetchone()[0]

    def count_failed(self) -> int:
        """How many cartons the ERP rejected, without loading them."""
        with self._lock:
            sql = "SELECT COUNT(*) FROM cartons WHERE sync_failed_status IS NOT NULL"
            return self._connection.execute(sql).fetchone()[0]

    def mark_synced(
        self, code: str, reprint_count: int | None = None, label_synced: str | None = None
    ) -> None:
        """The ERP has the carton; reprint_count is the count its payload carried and
        label_synced the label outcome the ERP took with it (None: it still needs sending)."""
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE cartons SET synced = 1,"
                " reprint_synced_count = COALESCE(?, reprint_synced_count),"
                " label_synced = COALESCE(?, label_synced) WHERE code = ?",
                (reprint_count, label_synced, code),
            )

    def labels_to_sync(self) -> list[CartonRecord]:
        """Synced cartons whose label was printed or skipped since, oldest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT id FROM cartons WHERE status = 'closed' AND synced = 1"
                " AND printed_at IS NOT NULL AND label_synced IS NULL ORDER BY id"
            ).fetchall()
            return [self._load(row["id"]) for row in rows]

    def mark_label_synced(self, code: str, outcome: str) -> None:
        """The ERP has the label outcome (or refused it for good: "rejected <status>")."""
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE cartons SET label_synced = ? WHERE code = ?", (outcome, code)
            )

    def reprints_to_sync(self) -> list[tuple[str, int]]:
        """Synced cartons reprinted since the ERP last heard their reprint count, oldest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT code, reprint_count FROM cartons WHERE status = 'closed' AND synced = 1"
                " AND reprint_count > COALESCE(reprint_synced_count, 0) ORDER BY id"
            ).fetchall()
        return [(row[0], row[1]) for row in rows]

    def mark_reprint_synced(self, code: str, reprint_count: int) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE cartons SET reprint_synced_count = MAX(COALESCE(reprint_synced_count, 0), ?)"
                " WHERE code = ?",
                (reprint_count, code),
            )

    def mark_sync_failed(self, code: str, http_status: int, body_excerpt: str) -> None:
        """Quarantine a carton the ERP rejected so it stops blocking the queue."""
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE cartons SET sync_failed_status = ?, sync_failed_body = ?"
                " WHERE code = ?",
                (http_status, body_excerpt[:SYNC_EXCERPT_LIMIT], code),
            )

    def failed_cartons(self) -> list[FailedCarton]:
        """Quarantined cartons with the rejection reason, oldest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT code, sync_failed_status, sync_failed_body FROM cartons"
                " WHERE sync_failed_status IS NOT NULL ORDER BY id"
            ).fetchall()
        return [FailedCarton(row[0], row[1], row[2]) for row in rows]

    def retry_failed(self, code: str) -> None:
        """Return a quarantined carton to the sync queue."""
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE cartons SET sync_failed_status = NULL, sync_failed_body = NULL"
                " WHERE code = ?",
                (code,),
            )

    def save_item_config(self, item_config: dict) -> None:
        """Cache the master data pulled from the ERP."""
        with self._lock, self._connection:
            self._connection.executemany(
                "INSERT INTO item_config (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                [(name, json.dumps(config_value(item_config, name))) for name in ITEM_CONFIG_FIELDS],
            )

    def get_item_config(self) -> dict | None:
        """Return the cached master data, or None before the first sync."""
        with self._lock:
            rows = self._connection.execute("SELECT key, value FROM item_config").fetchall()
        stored = {row["key"]: row["value"] for row in rows}
        if not stored:
            return None
        return complete_item_config({name: json.loads(value) for name, value in stored.items()})

    def save_item_list(self, items: list[dict]) -> None:
        """Cache every item the station may pack, in the ERP's order (the default first)."""
        self.set_metadata(ITEM_LIST, json.dumps([complete_item_config(item) for item in items]))

    def get_item_list(self) -> list[dict]:
        """The cached items the operator may switch to; empty before the first pull."""
        value = self.get_metadata(ITEM_LIST)
        return [complete_item_config(item) for item in json.loads(value)] if value else []

    def get_active_item(self) -> dict | None:
        """The item config new cartons are opened with; None until one is chosen."""
        value = self.get_metadata(ACTIVE_ITEM)
        return complete_item_config(json.loads(value)) if value else None

    def set_active_item(self, item_config: dict, operator_id: str | None = None) -> None:
        """Make an item active; a change of item (not of its settings) is logged with the time
        and who switched (None when the station switched on its own or login is off)."""
        with self._lock, self._connection:
            previous = self.get_active_item()
            old_item = previous["item"] if previous else None
            self._connection.execute(
                METADATA_UPSERT, (ACTIVE_ITEM, json.dumps(complete_item_config(item_config)))
            )
            if old_item != item_config["item"]:
                self._connection.execute(
                    "INSERT INTO item_switches (switched_at, old_item, new_item, operator_id)"
                    " VALUES (?, ?, ?, ?)",
                    (self._timestamp(), old_item, item_config["item"], operator_id),
                )

    def item_switches(self) -> list[tuple[str, str | None, str]]:
        """Every change of the active item as (time, old item, new item), oldest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT switched_at, old_item, new_item FROM item_switches ORDER BY id"
            ).fetchall()
        return [(row[0], row[1], row[2]) for row in rows]

    def item_switch_log(self) -> list[tuple[str, str | None, str, str | None]]:
        """Every change of the active item with who switched, oldest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT switched_at, old_item, new_item, operator_id FROM item_switches ORDER BY id"
            ).fetchall()
        return [tuple(row) for row in rows]

    # --- operators ------------------------------------------------------------------------------

    def save_operators(self, operators: list[CachedOperator], hashing: BadgeHashing | None) -> None:
        """Replace the cached operators with a pull from the ERP; an unchanged list is not rewritten."""
        with self._lock, self._connection:
            unchanged = operators == self.get_operators() and hashing == self.get_badge_hashing()
            self._connection.execute(METADATA_UPSERT, (OPERATORS_PULLED_AT, self._timestamp()))
            if unchanged:
                return
            self._connection.execute("DELETE FROM operators")
            self._connection.executemany(
                f"INSERT INTO operators (position, {', '.join(OPERATOR_COLUMNS)})"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(index, *(getattr(operator, name) for name in OPERATOR_COLUMNS))
                 for index, operator in enumerate(operators)],
            )
            value = json.dumps(vars(hashing)) if hashing else ""
            self._connection.execute(METADATA_UPSERT, (BADGE_HASHING, value))
            self.operators_version += 1

    def get_operators(self) -> list[CachedOperator]:
        with self._lock:
            rows = self._connection.execute(
                f"SELECT {', '.join(OPERATOR_COLUMNS)} FROM operators ORDER BY position"
            ).fetchall()
        return [CachedOperator(*row) for row in rows]

    def get_badge_hashing(self) -> BadgeHashing | None:
        value = self.get_metadata(BADGE_HASHING)
        return BadgeHashing(**json.loads(value)) if value else None

    def operators_pulled_at(self) -> datetime | None:
        """When the operator list last came from the ERP; None if it never did."""
        value = self.get_metadata(OPERATORS_PULLED_AT)
        return datetime.fromisoformat(value) if value else None

    def get_lockouts(self) -> dict[str, tuple[int, datetime | None]]:
        """Wrong-PIN counts and lockout ends, by operator."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT operator_id, failures, locked_until FROM operator_lockouts"
            ).fetchall()
        return {row[0]: (row[1], datetime.fromisoformat(row[2]) if row[2] else None) for row in rows}

    def set_lockout(self, operator_id: str, failures: int, locked_until: datetime | None) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO operator_lockouts (operator_id, failures, locked_until) VALUES (?, ?, ?)"
                " ON CONFLICT(operator_id) DO UPDATE SET failures = excluded.failures,"
                " locked_until = excluded.locked_until",
                (operator_id, failures, self._timestamp(locked_until) if locked_until else None),
            )

    def clear_lockout(self, operator_id: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "DELETE FROM operator_lockouts WHERE operator_id = ?", (operator_id,)
            )

    def get_badge_attempts(self) -> tuple[int, datetime | None, datetime | None]:
        """Unknown badges in the current window: (count, window start, cooldown end)."""
        value = self.get_metadata(BADGE_ATTEMPTS)
        if not value:
            return 0, None, None
        data = json.loads(value)
        since, until = data.get("since"), data.get("until")
        return (
            int(data.get("failures", 0)),
            datetime.fromisoformat(since) if since else None,
            datetime.fromisoformat(until) if until else None,
        )

    def set_badge_attempts(
        self, failures: int, since: datetime | None, until: datetime | None
    ) -> None:
        self.set_metadata(BADGE_ATTEMPTS, json.dumps({
            "failures": failures,
            "since": self._timestamp(since) if since else None,
            "until": self._timestamp(until) if until else None,
        }))

    def add_event(
        self,
        kind: str,
        operator_id: str | None,
        carton_code: str | None = None,
        detail: str | None = None,
    ) -> None:
        """Journal of logins, logouts, locks, handovers and supervisor actions (never a PIN)."""
        with self._lock, self._connection:
            self._insert_event(kind, operator_id, carton_code, detail)

    def _journal(self, event: JournalEvent | None, carton_code: str) -> None:
        """Journal a carton change inside the caller's transaction."""
        if event is not None:
            self._insert_event(event.kind, event.operator_id, carton_code, event.detail)

    def _insert_event(
        self, kind: str, operator_id: str | None, carton_code: str | None, detail: str | None
    ) -> None:
        self._connection.execute(
            "INSERT INTO operator_events (at, kind, operator_id, carton_code, detail)"
            " VALUES (?, ?, ?, ?, ?)",
            (self._timestamp(), kind, operator_id, carton_code, detail),
        )

    def events(self) -> list[tuple]:
        """The journal as (at, kind, operator_id, carton_code, detail), oldest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT at, kind, operator_id, carton_code, detail FROM operator_events ORDER BY id"
            ).fetchall()
        return [tuple(row) for row in rows]

    def get_item_notice(self) -> str | None:
        """Why the station changed the active item on its own, until the operator moves on."""
        return self.get_metadata(ITEM_NOTICE) or None

    def set_item_notice(self, text: str | None) -> None:
        self.set_metadata(ITEM_NOTICE, text or "")

    def mark_config_pulled(self) -> None:
        """Remember when the item config last came from the ERP."""
        self.set_metadata(CONFIG_PULLED_AT, self._timestamp())

    def config_pulled_at(self) -> datetime | None:
        """When the item config last came from the ERP; None if it never did."""
        value = self.get_metadata(CONFIG_PULLED_AT)
        return datetime.fromisoformat(value) if value else None

    def mark_online(self) -> None:
        """Remember when the ERP last answered."""
        self.set_metadata(LAST_ONLINE_AT, self._timestamp())

    def last_online_at(self) -> datetime | None:
        value = self.get_metadata(LAST_ONLINE_AT)
        return datetime.fromisoformat(value) if value else None

    def save_limits(self, limits: dict) -> None:
        """The ERP's limits and the open roll, as last pulled."""
        self.set_metadata(LIMITS, json.dumps(limits))

    def limits(self) -> dict:
        value = self.get_metadata(LIMITS)
        return json.loads(value) if value else {}

    def count_allowed_packs(self, run: str) -> int:
        """Packs accepted outside the window on a roll, voided cartons included."""
        with self._lock:
            return self._connection.execute(
                "SELECT COUNT(*) FROM packs WHERE override_run = ?", (run,)
            ).fetchone()[0]

    def get_metadata(self, key: str) -> str | None:
        """A station-level setting such as the printer mode, or None when never set."""
        with self._lock:
            row = self._connection.execute(
                "SELECT value FROM metadata WHERE key = ?", (key,)
            ).fetchone()
        return row["value"] if row else None

    def set_metadata(self, key: str, value: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(METADATA_UPSERT, (key, value))

    def _upgrade_schema(self) -> None:
        """Additive migration: add whatever an older database lacks, then the indexes."""
        for table, columns in ADDED_COLUMNS.items():
            existing = {row["name"] for row in self._connection.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns:
                if name not in existing:
                    self._connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        self._connection.execute(PACKS_INDEX)

    def _check_can_close(self, carton: CartonRecord, is_partial: bool) -> None:
        if carton.status != "open":
            raise ValueError("Carton is not open")
        if not carton.packs:
            raise ValueError("Cannot close a carton with no packs")
        if not is_partial and len(carton.packs) < carton.packs_per_carton:
            raise ValueError("Carton is not full; close it as partial")

    def _begin_weighing(
        self, carton: CartonRecord, is_partial: bool, at: datetime | None = None
    ) -> None:
        """Move a carton to 'weighing' with its expected gross (inside the caller's write)."""
        self._connection.execute(
            "UPDATE cartons SET status = 'weighing', is_partial = ?, expected_gross_g = ?,"
            " weigh_started_at = ? WHERE id = ?",
            (int(is_partial), carton.net_weight_g + carton.packing_weight_g,
             self._timestamp(at), carton.id),
        )

    def _timestamp(self, at: datetime | None = None) -> str:
        return (at or self._clock()).astimezone(UTC).isoformat()

    def _load(self, carton_id: int) -> CartonRecord:
        row = self._connection.execute(
            "SELECT * FROM cartons WHERE id = ?", (carton_id,)
        ).fetchone()
        pack_rows = self._connection.execute(
            "SELECT weight_g, weighed_at, override_reason, override_supervisor FROM packs"
            " WHERE carton_id = ? ORDER BY id",
            (carton_id,),
        ).fetchall()
        return CartonRecord(
            id=row["id"],
            code=row["code"],
            item=row["item"],
            target_g=row["target_g"],
            tolerance_g=row["tolerance_g"],
            packs_per_carton=row["packs_per_carton"],
            status=row["status"],
            is_partial=bool(row["is_partial"]),
            closed_at=row["closed_at"],
            reprint_count=row["reprint_count"],
            packs=[PackRecord(**dict(pack)) for pack in pack_rows],
            printed_at=row["printed_at"],
            item_name=row["item_name"],
            label_skipped_reason=row["label_skipped_reason"],
            label_skipped_at=row["label_skipped_at"],
            items_per_pack=row["items_per_pack"],
            operator_id=row["operator_id"],
            operator_name=row["operator_name"],
            closed_by_id=row["closed_by_id"],
            label_skipped_by=row["label_skipped_by"],
            box_no=row["box_no"],
            shift_name=row["shift_name"],
            shift_date=row["shift_date"],
            **_box_fields(row),
        )


def _box_fields(row: sqlite3.Row) -> dict:
    """The box weigh columns of a carton row; NULL on a legacy row reads as off / the defaults."""
    return {
        "packing_weight_g": row["packing_weight_g"] or 0,
        "box_tolerance_g": row["box_tolerance_g"] or 0,
        "pack_hold_s": row["pack_hold_s"] or DEFAULT_PACK_HOLD_S,
        "box_hold_s": row["box_hold_s"] or DEFAULT_BOX_HOLD_S,
        "expected_gross_g": row["expected_gross_g"],
        "weigh_started_at": row["weigh_started_at"],
        "gross_weight_g": row["gross_weight_g"],
        "box_weighed_at": row["box_weighed_at"],
        "box_override": bool(row["box_override"]),
        "override_reason": row["override_reason"],
        "override_supervisor": row["override_supervisor"],
        "box_min_g": row["box_min_g"] or 0,
        "box_max_g": row["box_max_g"] or 0,
    }


def _make_private(path: Path) -> None:
    """Owner-only access to the database and its WAL files (they hold operator hashes)."""
    for candidate in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        with contextlib.suppress(OSError):
            if candidate.exists():
                os.chmod(candidate, 0o600)

