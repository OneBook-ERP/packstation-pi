"""SQLite store that owns all carton state."""

import json
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from packstation.codes import generate_carton_code

ITEM_CONFIG_FIELDS = ("item", "item_name", "target_g", "tolerance_g", "packs_per_carton")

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
"""


@dataclass(frozen=True)
class PackRecord:
    weight_g: float
    weighed_at: str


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

    def open_carton(
        self, item: str, target_g: float, tolerance_g: float, packs_per_carton: int
    ) -> CartonRecord:
        """Start a new carton with a fresh code; only one may be open."""
        with self._lock, self._connection:
            if self.current_open_carton() is not None:
                raise ValueError("A carton is already open")
            cursor = self._connection.execute(
                "INSERT INTO cartons (code, item, target_g, tolerance_g, packs_per_carton,"
                " opened_at) VALUES (?, ?, ?, ?, ?, ?)",
                (generate_carton_code(self._station_code), item, target_g, tolerance_g,
                 packs_per_carton, self._timestamp()),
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
                "SELECT id FROM cartons WHERE status = 'closed' AND synced = 0 ORDER BY id"
            ).fetchall()
            return [self._load(row["id"]) for row in rows]

    def mark_synced(self, code: str) -> None:
        with self._lock, self._connection:
            self._connection.execute("UPDATE cartons SET synced = 1 WHERE code = ?", (code,))

    def save_item_config(self, item_config: dict) -> None:
        """Cache the master data pulled from the ERP."""
        with self._lock, self._connection:
            self._connection.executemany(
                "INSERT INTO item_config (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                [(name, json.dumps(item_config[name])) for name in ITEM_CONFIG_FIELDS],
            )

    def get_item_config(self) -> dict | None:
        """Return the cached master data, or None before the first sync."""
        with self._lock:
            rows = self._connection.execute("SELECT key, value FROM item_config").fetchall()
        stored = {row["key"]: row["value"] for row in rows}
        if not stored:
            return None
        return {name: json.loads(stored[name]) for name in ITEM_CONFIG_FIELDS}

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
        )

