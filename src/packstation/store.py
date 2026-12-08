"""SQLite store that owns all carton state."""

import json
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from packstation.codes import generate_carton_code

SYNC_EXCERPT_LIMIT = 200
CONFIG_PULLED_AT = "config_pulled_at"
ITEM_LIST = "item_list"
ACTIVE_ITEM = "active_item"
ITEM_NOTICE = "item_notice"
ITEM_CONFIG_FIELDS = (
    "item", "item_name", "target_g", "tolerance_g", "packs_per_carton", "items_per_pack"
)
# Values for fields an older cache or an older ERPNext app does not have.
ITEM_CONFIG_DEFAULTS = {"items_per_pack": 1}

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
"""
ADDED_COLUMNS = (
    ("sync_failed_status", "INTEGER"),
    ("sync_failed_body", "TEXT"),
    ("item_name", "TEXT"),
    ("label_skipped_reason", "TEXT"),
    ("label_skipped_at", "TEXT"),
    ("reprint_synced_count", "INTEGER"),
    ("items_per_pack", "INTEGER NOT NULL DEFAULT 1"),
)
PACKS_INDEX = "CREATE INDEX IF NOT EXISTS packs_by_carton ON packs (carton_id)"
METADATA_UPSERT = (
    "INSERT INTO metadata (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value"
)
UNSYNCED_FILTER = "status = 'closed' AND synced = 0 AND sync_failed_status IS NULL"


@dataclass(frozen=True)
class PackRecord:
    weight_g: float
    weighed_at: str


@dataclass(frozen=True)
class FailedCarton:
    code: str
    http_status: int
    body_excerpt: str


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

    @property
    def qty(self) -> int:
        """Pieces in the carton: packs times the items per pack snapshotted at open."""
        return len(self.packs) * self.items_per_pack


def config_value(item_config: dict, name: str):
    """A field of the item config; fields with a default may be missing."""
    if name in ITEM_CONFIG_DEFAULTS:
        return item_config.get(name, ITEM_CONFIG_DEFAULTS[name])
    return item_config[name]


def complete_item_config(item_config: dict) -> dict:
    """The item config fields in their fixed order, defaults filled in."""
    return {name: config_value(item_config, name) for name in ITEM_CONFIG_FIELDS}


def utc_now() -> datetime:
    return datetime.now(UTC)


class CartonStore:
    """Durable carton storage: WAL with full synchronous writes."""

    def __init__(
        self,
        db_path: Path,
        station_code: str = "STATION",
        clock: Callable[[], datetime] = utc_now,
    ):
        self._station_code = station_code
        self._clock = clock
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(db_path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA synchronous=FULL")
        with self._connection:
            self._connection.executescript(SCHEMA)
            self._upgrade_schema()

    def open_carton(
        self,
        item: str,
        target_g: float,
        tolerance_g: float,
        packs_per_carton: int,
        item_name: str | None = None,
        items_per_pack: int = 1,
    ) -> CartonRecord:
        """Start a new carton with a fresh code; only one may be open.

        The item and its settings, items per pack included, are snapshotted on the carton.
        """
        with self._lock, self._connection:
            if self.current_open_carton() is not None:
                raise ValueError("A carton is already open")
            cursor = self._connection.execute(
                "INSERT INTO cartons (code, item, target_g, tolerance_g, packs_per_carton,"
                " opened_at, item_name, items_per_pack) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (generate_carton_code(self._station_code), item, target_g, tolerance_g,
                 packs_per_carton, self._timestamp(), item_name, items_per_pack),
            )
            return self._load(cursor.lastrowid)

    def add_pack(self, carton_id: int, weight_g: float, at: datetime | None = None) -> None:
        """Record an accepted pack on an open carton."""
        with self._lock, self._connection:
            carton = self._load(carton_id)
            if carton.status != "open":
                raise ValueError("Carton is not open")
            if len(carton.packs) >= carton.packs_per_carton:
                raise ValueError("Carton is already full")
            self._connection.execute(
                "INSERT INTO packs (carton_id, weight_g, weighed_at) VALUES (?, ?, ?)",
                (carton_id, weight_g, self._timestamp(at)),
            )

    def current_open_carton(self) -> CartonRecord | None:
        """Return the half-built carton to resume, if any."""
        with self._lock:
            row = self._connection.execute(
                "SELECT id FROM cartons WHERE status = 'open'"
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

    def close_carton(self, carton_id: int, is_partial: bool) -> CartonRecord:
        """Close a carton; fewer packs than planned requires is_partial."""
        with self._lock, self._connection:
            carton = self._load(carton_id)
            self._check_can_close(carton, is_partial)
            self._connection.execute(
                "UPDATE cartons SET status = 'closed', is_partial = ?, closed_at = ?"
                " WHERE id = ?",
                (int(is_partial), self._timestamp(), carton_id),
            )
            return self._load(carton_id)

    def void_carton(self, carton_id: int) -> None:
        """Cancel a carton so it is never synced."""
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE cartons SET status = 'voided' WHERE id = ?", (carton_id,)
            )

    def mark_printed(self, carton_id: int) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE cartons SET printed_at = ? WHERE id = ?",
                (self._timestamp(), carton_id),
            )

    def skip_label(self, carton_id: int, reason: str) -> None:
        """Count a carton as printed because a supervisor handled the label by hand."""
        with self._lock, self._connection:
            now = self._timestamp()
            self._connection.execute(
                "UPDATE cartons SET printed_at = ?, label_skipped_reason = ?,"
                " label_skipped_at = ? WHERE id = ?",
                (now, reason, now, carton_id),
            )

    def mark_reprinted(self, carton_id: int) -> int:
        """Log a reprint of the same code and return the new reprint count."""
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO reprints (carton_id, reprinted_at) VALUES (?, ?)",
                (carton_id, self._timestamp()),
            )
            self._connection.execute(
                "UPDATE cartons SET reprint_count = reprint_count + 1 WHERE id = ?",
                (carton_id,),
            )
            return self._load(carton_id).reprint_count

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

    def mark_synced(self, code: str, reprint_count: int | None = None) -> None:
        """The ERP has the carton; reprint_count is the count its payload carried."""
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE cartons SET synced = 1,"
                " reprint_synced_count = COALESCE(?, reprint_synced_count) WHERE code = ?",
                (reprint_count, code),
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
        return {
            name: json.loads(stored[name]) if name in stored else ITEM_CONFIG_DEFAULTS[name]
            for name in ITEM_CONFIG_FIELDS
        }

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

    def set_active_item(self, item_config: dict) -> None:
        """Make an item active; a change of item (not of its settings) is logged with the time."""
        with self._lock, self._connection:
            previous = self.get_active_item()
            old_item = previous["item"] if previous else None
            self._connection.execute(
                METADATA_UPSERT, (ACTIVE_ITEM, json.dumps(complete_item_config(item_config)))
            )
            if old_item != item_config["item"]:
                self._connection.execute(
                    "INSERT INTO item_switches (switched_at, old_item, new_item) VALUES (?, ?, ?)",
                    (self._timestamp(), old_item, item_config["item"]),
                )

    def item_switches(self) -> list[tuple[str, str | None, str]]:
        """Every change of the active item as (time, old item, new item), oldest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT switched_at, old_item, new_item FROM item_switches ORDER BY id"
            ).fetchall()
        return [(row[0], row[1], row[2]) for row in rows]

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
        existing = {row["name"] for row in self._connection.execute("PRAGMA table_info(cartons)")}
        for name, kind in ADDED_COLUMNS:
            if name not in existing:
                self._connection.execute(f"ALTER TABLE cartons ADD COLUMN {name} {kind}")
        self._connection.execute(PACKS_INDEX)

    def _check_can_close(self, carton: CartonRecord, is_partial: bool) -> None:
        if carton.status != "open":
            raise ValueError("Carton is not open")
        if not carton.packs:
            raise ValueError("Cannot close a carton with no packs")
        if not is_partial and len(carton.packs) < carton.packs_per_carton:
            raise ValueError("Carton is not full; close it as partial")

    def _timestamp(self, at: datetime | None = None) -> str:
        return (at or self._clock()).astimezone(UTC).isoformat()

    def _load(self, carton_id: int) -> CartonRecord:
        row = self._connection.execute(
            "SELECT * FROM cartons WHERE id = ?", (carton_id,)
        ).fetchone()
        pack_rows = self._connection.execute(
            "SELECT weight_g, weighed_at FROM packs WHERE carton_id = ? ORDER BY id",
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
            packs=[PackRecord(pack["weight_g"], pack["weighed_at"]) for pack in pack_rows],
            printed_at=row["printed_at"],
            item_name=row["item_name"],
            label_skipped_reason=row["label_skipped_reason"],
            label_skipped_at=row["label_skipped_at"],
            items_per_pack=row["items_per_pack"],
        )

