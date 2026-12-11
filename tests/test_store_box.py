import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from packstation.store import BoxOverride, CartonStore, JournalEvent

NOON = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)

# The carton schema as it stood before the box weigh (SCHEMA plus every ADDED_COLUMNS entry).
BEFORE_BOX_WEIGH_SCHEMA = """
CREATE TABLE cartons (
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
    synced INTEGER NOT NULL DEFAULT 0,
    sync_failed_status INTEGER,
    sync_failed_body TEXT,
    item_name TEXT,
    label_skipped_reason TEXT,
    label_skipped_at TEXT,
    reprint_synced_count INTEGER,
    items_per_pack INTEGER NOT NULL DEFAULT 1,
    operator_id TEXT,
    operator_name TEXT,
    closed_by_id TEXT,
    label_skipped_by TEXT,
    label_synced TEXT
);
CREATE TABLE packs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    carton_id INTEGER NOT NULL REFERENCES cartons(id),
    weight_g REAL NOT NULL,
    weighed_at TEXT NOT NULL
);
CREATE TABLE reprints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    carton_id INTEGER NOT NULL REFERENCES cartons(id),
    reprinted_at TEXT NOT NULL,
    operator_id TEXT
);
CREATE TABLE item_switches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    switched_at TEXT NOT NULL,
    old_item TEXT,
    new_item TEXT NOT NULL,
    operator_id TEXT
);
INSERT INTO cartons (code, item, target_g, tolerance_g, packs_per_carton, status, opened_at,
    closed_at, printed_at) VALUES ('OLD-1', 'RICE', 1000, 20, 2, 'closed', 'then', 'then', 'then');
INSERT INTO packs (carton_id, weight_g, weighed_at) VALUES (1, 1000, 'then');
INSERT INTO packs (carton_id, weight_g, weighed_at) VALUES (1, 1000, 'then');
"""


@pytest.fixture
def store(tmp_path):
    carton_store = CartonStore(tmp_path / "station.db", station_code="STN1", clock=lambda: NOON)
    yield carton_store
    carton_store._connection.close()


def open_box_carton(store, packs_per_carton=2, box_tolerance_g=50):
    return store.open_carton(
        "RICE", 1000.0, 20.0, packs_per_carton,
        packing_weight_g=350, box_tolerance_g=box_tolerance_g, pack_hold_s=10, box_hold_s=3,
    )


def add_packs(store, carton, count):
    for index in range(count):
        store.add_pack(carton.id, 1000.0, NOON + timedelta(seconds=index))


def weighing_carton(store):
    carton = open_box_carton(store)
    add_packs(store, carton, 2)
    return carton


def test_a_database_from_before_the_upgrade_gains_the_box_columns_and_keeps_its_cartons(
    tmp_path,
):
    path = tmp_path / "before.db"
    connection = sqlite3.connect(path)
    connection.executescript(BEFORE_BOX_WEIGH_SCHEMA)
    connection.commit()
    connection.close()

    upgraded = CartonStore(path)
    carton = upgraded.last_closed_carton()
    assert carton.code == "OLD-1"
    assert carton.gross_weight_g is None
    assert carton.label_weight_g == 2000
    assert carton.box_override is False
    assert (carton.packing_weight_g, carton.box_tolerance_g) == (0, 0)
    assert (carton.pack_hold_s, carton.box_hold_s) == (10, 3)
    assert carton.weighs_box is False
    assert [record.code for record in upgraded.unsynced_cartons()] == ["OLD-1"]
    upgraded._connection.close()


def test_the_last_pack_of_a_box_weighed_carton_starts_the_box_weigh_in_the_same_write(store):
    carton = open_box_carton(store)
    add_packs(store, carton, 1)
    assert store.current_open_carton().status == "open"
    store.add_pack(carton.id, 1000.0, NOON + timedelta(seconds=5))
    current = store.current_open_carton()
    assert current.status == "weighing"
    assert current.expected_gross_g == 2350
    assert current.weigh_started_at == (NOON + timedelta(seconds=5)).isoformat()
    assert current.is_partial is False


def test_a_carton_without_box_weigh_stays_open_when_full(store):
    carton = open_box_carton(store, box_tolerance_g=0)
    add_packs(store, carton, 2)
    current = store.current_open_carton()
    assert current.status == "open"
    assert current.expected_gross_g is None
    assert current.weigh_started_at is None


def test_a_weighing_carton_refuses_more_packs(store):
    carton = weighing_carton(store)
    with pytest.raises(ValueError):
        store.add_pack(carton.id, 1000.0)
    assert len(store.current_open_carton().packs) == 2


def test_a_weighing_carton_is_the_current_carton_after_reopening_the_store(tmp_path):
    path = tmp_path / "station.db"
    first = CartonStore(path, station_code="STN1")
    carton = weighing_carton(first)
    first._connection.close()
    resumed = CartonStore(path, station_code="STN1").current_open_carton()
    assert (resumed.code, resumed.status) == (carton.code, "weighing")
    assert len(resumed.packs) == 2
    assert resumed.expected_gross_g == 2350


def test_a_weighing_carton_is_never_synced_or_printed(store):
    weighing_carton(store)
    assert store.unsynced_cartons() == []
    assert store.count_unsynced() == 0
    assert store.oldest_unprinted_carton() is None
    assert store.last_closed_carton() is None


def test_open_carton_is_refused_while_one_is_weighing(store):
    weighing_carton(store)
    with pytest.raises(ValueError):
        open_box_carton(store)


def test_partial_start_box_weigh_uses_packs_so_far_plus_packing(store):
    carton = open_box_carton(store, packs_per_carton=10)
    add_packs(store, carton, 3)
    started = store.start_box_weigh(carton.id, is_partial=True)
    assert started.status == "weighing"
    assert started.expected_gross_g == 3350
    assert started.is_partial is True
    assert started.weigh_started_at == NOON.isoformat()


def test_start_box_weigh_refuses_an_empty_or_unweighed_or_short_carton(store):
    carton = open_box_carton(store, packs_per_carton=10)
    with pytest.raises(ValueError):
        store.start_box_weigh(carton.id, is_partial=True)
    add_packs(store, carton, 3)
    with pytest.raises(ValueError):
        store.start_box_weigh(carton.id, is_partial=False)
    store.void_carton(carton.id)
    plain = open_box_carton(store, packs_per_carton=10, box_tolerance_g=0)
    add_packs(store, plain, 3)
    with pytest.raises(ValueError):
        store.start_box_weigh(plain.id, is_partial=True)


def test_closing_a_weighed_carton_stores_gross_time_and_closer_in_one_write(store):
    carton = weighing_carton(store)
    closed = store.close_weighed_carton(carton.id, 10362, "OP1")
    assert closed.status == "closed"
    assert closed.gross_weight_g == 10362
    assert closed.box_weighed_at == closed.closed_at == NOON.isoformat()
    assert closed.closed_by_id == "OP1"
    assert closed.is_box_weighed is True
    assert closed.box_override is False
    assert closed.override_reason is None
    assert [record.code for record in store.unsynced_cartons()] == [carton.code]


def test_an_override_stores_reason_and_supervisor(store):
    carton = weighing_carton(store)
    closed = store.close_weighed_carton(
        carton.id, 2500, "SUP1", override=BoxOverride("Heavier carton stock", "SUP1")
    )
    assert closed.box_override is True
    assert closed.override_reason == "Heavier carton stock"
    assert closed.override_supervisor == "SUP1"


def test_the_override_journal_line_is_written_with_the_close(store):
    carton = weighing_carton(store)
    store.close_weighed_carton(
        carton.id, 2500, "SUP1", override=BoxOverride("Heavier carton stock", "SUP1"),
        event=JournalEvent("box_override", "SUP1", "reading 2500 g"),
    )
    assert store.events() == [
        (NOON.isoformat(), "box_override", "SUP1", carton.code, "reading 2500 g")
    ]


def drop_the_journal(store):
    """A journal write that fails, as a power cut between two writes would lose it."""
    store._connection.execute("DROP TABLE operator_events")
    store._connection.commit()


def test_a_close_whose_journal_line_cannot_be_written_is_not_closed(store):
    carton = weighing_carton(store)
    drop_the_journal(store)
    with pytest.raises(sqlite3.OperationalError):
        store.close_weighed_carton(
            carton.id, 2500, "SUP1", override=BoxOverride("Heavier carton stock", "SUP1"),
            event=JournalEvent("box_override", "SUP1", "reading 2500 g"),
        )
    current = store.current_open_carton()
    assert (current.status, current.gross_weight_g, current.box_override) == (
        "weighing", None, False
    )


def test_an_early_close_into_the_box_step_is_journalled_in_the_same_write(store):
    carton = open_box_carton(store, packs_per_carton=10)
    add_packs(store, carton, 3)
    store.start_box_weigh(carton.id, True, event=JournalEvent("close_partial", "SUP1", "3 packs"))
    assert store.events() == [(NOON.isoformat(), "close_partial", "SUP1", carton.code, "3 packs")]


def test_an_early_close_whose_journal_line_cannot_be_written_stays_open(store):
    carton = open_box_carton(store, packs_per_carton=10)
    add_packs(store, carton, 3)
    drop_the_journal(store)
    with pytest.raises(sqlite3.OperationalError):
        store.start_box_weigh(
            carton.id, True, event=JournalEvent("close_partial", "SUP1", "3 packs")
        )
    assert store.current_open_carton().status == "open"


def test_an_early_close_without_box_weigh_is_journalled_in_the_same_write(store):
    plain = store.open_carton("RICE", 1000.0, 20.0, 10)
    store.add_pack(plain.id, 1000.0)
    drop_the_journal(store)
    with pytest.raises(sqlite3.OperationalError):
        store.close_carton(
            plain.id, is_partial=True, event=JournalEvent("close_partial", None, "1 pack")
        )
    assert store.current_open_carton().status == "open"


def test_an_override_needs_a_reason(store):
    carton = weighing_carton(store)
    with pytest.raises(ValueError):
        store.close_weighed_carton(carton.id, 2500, "SUP1", override=BoxOverride("  ", "SUP1"))
    assert store.current_open_carton().status == "weighing"


def test_close_weighed_carton_refuses_an_open_or_closed_carton(store):
    carton = open_box_carton(store)
    add_packs(store, carton, 1)
    with pytest.raises(ValueError):
        store.close_weighed_carton(carton.id, 1350, None)
    store.add_pack(carton.id, 1000.0)
    store.close_weighed_carton(carton.id, 2350, None)
    with pytest.raises(ValueError):
        store.close_weighed_carton(carton.id, 2350, None)


def test_a_box_weighed_carton_cannot_be_closed_without_its_gross(store):
    carton = open_box_carton(store, packs_per_carton=10)
    add_packs(store, carton, 3)
    with pytest.raises(ValueError):
        store.close_carton(carton.id, is_partial=True)


def test_void_refuses_a_closed_carton(store):
    carton = weighing_carton(store)
    store.close_weighed_carton(carton.id, 2350, None)
    with pytest.raises(ValueError):
        store.void_carton(carton.id)
    assert store.last_closed_carton().status == "closed"


def test_a_weighing_carton_can_be_voided(store):
    carton = weighing_carton(store)
    store.void_carton(carton.id)
    assert store.current_open_carton() is None


def test_label_weight_is_gross_when_weighed_else_net(store):
    plain = store.open_carton("RICE", 1000.0, 20.0, 2)
    store.add_pack(plain.id, 1000.4)
    store.add_pack(plain.id, 999.6)
    closed_plain = store.close_carton(plain.id, is_partial=False)
    assert closed_plain.net_weight_g == 2000
    assert closed_plain.is_box_weighed is False
    assert closed_plain.label_weight_g == 2000

    carton = weighing_carton(store)
    closed = store.close_weighed_carton(carton.id, 2361.6, None)
    assert closed.net_weight_g == 2000
    assert closed.label_weight_g == 2362


def test_the_box_settings_are_snapshotted_at_open(store):
    carton = open_box_carton(store)
    assert (carton.packing_weight_g, carton.box_tolerance_g) == (350, 50)
    assert (carton.pack_hold_s, carton.box_hold_s) == (10, 3)
    assert carton.weighs_box is True
