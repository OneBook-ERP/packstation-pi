import json
from datetime import UTC, datetime, timedelta

import pytest

from packstation.config import StationConfig
from packstation.store import CartonStore

NOON = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


@pytest.fixture
def store(tmp_path):
    carton_store = CartonStore(tmp_path / "station.db", station_code="STN1")
    yield carton_store
    carton_store._connection.close()


def open_carton(store, packs_per_carton=4):
    return store.open_carton("ITEM-1", 500.0, 5.0, packs_per_carton)


def fill(store, carton, count):
    for index in range(count):
        store.add_pack(carton.id, 500.0 + index, NOON + timedelta(seconds=index))


def test_open_carton_stores_target_and_tolerance(store):
    carton = open_carton(store)
    assert carton.code.startswith("STN1-")
    assert (carton.item, carton.target_g, carton.tolerance_g) == ("ITEM-1", 500.0, 5.0)
    assert carton.status == "open"
    assert carton.packs == []


def test_open_carton_survives_reopen(tmp_path):
    path = tmp_path / "station.db"
    first = CartonStore(path, station_code="STN1")
    carton = open_carton(first)
    fill(first, carton, 3)
    resumed = CartonStore(path, station_code="STN1").current_open_carton()
    assert resumed.code == carton.code
    assert [pack.weight_g for pack in resumed.packs] == [500.0, 501.0, 502.0]


def test_wal_with_full_synchronous(store):
    cursor = store._connection.cursor()
    assert cursor.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert cursor.execute("PRAGMA synchronous").fetchone()[0] == 2


def test_pack_timestamps_are_iso_utc(store):
    carton = open_carton(store)
    store.add_pack(carton.id, 500.0, NOON)
    assert store.current_open_carton().packs[0].weighed_at == "2026-12-08T12:00:00+00:00"


def test_only_one_open_carton_at_a_time(store):
    open_carton(store)
    with pytest.raises(ValueError):
        open_carton(store)


def test_full_close_requires_every_pack(store):
    carton = open_carton(store)
    fill(store, carton, 2)
    with pytest.raises(ValueError):
        store.close_carton(carton.id, is_partial=False)


def test_full_close_succeeds_and_clears_open_carton(store):
    carton = open_carton(store)
    fill(store, carton, 4)
    closed = store.close_carton(carton.id, is_partial=False)
    assert closed.status == "closed" and not closed.is_partial
    assert closed.closed_at is not None
    assert store.current_open_carton() is None


def test_partial_close_records_real_count(store):
    carton = open_carton(store)
    fill(store, carton, 2)
    closed = store.close_carton(carton.id, is_partial=True)
    assert closed.is_partial
    assert len(closed.packs) == 2
    assert closed.packs_per_carton == 4


def test_cannot_add_pack_to_closed_carton(store):
    carton = open_carton(store)
    fill(store, carton, 1)
    store.close_carton(carton.id, is_partial=True)
    with pytest.raises(ValueError):
        store.add_pack(carton.id, 500.0, NOON)


def test_voided_carton_is_not_synced(store):
    carton = open_carton(store)
    fill(store, carton, 4)
    store.void_carton(carton.id)
    assert store.unsynced_cartons() == []
    with pytest.raises(ValueError):
        store.close_carton(carton.id, is_partial=False)


def test_void_open_carton_frees_the_slot(store):
    carton = open_carton(store)
    store.void_carton(carton.id)
    assert store.current_open_carton() is None


def test_closed_carton_is_unsynced_until_marked(store):
    carton = open_carton(store)
    fill(store, carton, 4)
    store.close_carton(carton.id, is_partial=False)
    assert [record.code for record in store.unsynced_cartons()] == [carton.code]
    store.mark_synced(carton.code)
    assert store.unsynced_cartons() == []


def test_open_carton_is_not_unsynced(store):
    open_carton(store)
    assert store.unsynced_cartons() == []


def test_reprint_keeps_code_and_increments_count(store):
    carton = open_carton(store)
    fill(store, carton, 4)
    store.close_carton(carton.id, is_partial=False)
    store.mark_printed(carton.id)
    assert store.mark_reprinted(carton.id) == 1
    assert store.mark_reprinted(carton.id) == 2
    record = store.unsynced_cartons()[0]
    assert record.code == carton.code
    assert record.reprint_count == 2


def test_codes_differ_between_cartons(store):
    first = open_carton(store)
    store.void_carton(first.id)
    assert open_carton(store).code != first.code


def test_item_config_round_trip(store):
    assert store.get_item_config() is None
    config = {
        "item": "ITEM-1",
        "item_name": "Widget",
        "target_g": 500.0,
        "tolerance_g": 5.0,
        "packs_per_carton": 4,
        "items_per_pack": 100,
    }
    store.save_item_config(config)
    assert store.get_item_config() == {**config, **BOX_DEFAULTS}
    store.save_item_config({**config, "target_g": 510.0})
    assert store.get_item_config()["target_g"] == 510.0


def test_config_from_file(tmp_path):
    path = tmp_path / "station.json"
    path.write_text(json.dumps({
        "station_code": "STN1",
        "erp_url": "https://erp.example.com",
        "api_key": "key",
        "api_secret": "secret",
        "db_path": str(tmp_path / "station.db"),
    }))
    config = StationConfig.from_file(path)
    assert config.station_code == "STN1"
    assert config.db_path == tmp_path / "station.db"


def test_failed_carton_is_quarantined_truncated_and_retryable(store):
    carton = open_carton(store)
    fill(store, carton, 4)
    store.close_carton(carton.id, is_partial=False)
    store.mark_sync_failed(carton.code, 417, "x" * 500)
    assert store.unsynced_cartons() == []
    failed = store.failed_cartons()
    assert [(item.code, item.http_status) for item in failed] == [(carton.code, 417)]
    assert failed[0].body_excerpt == "x" * 200
    store.retry_failed(carton.code)
    assert [record.code for record in store.unsynced_cartons()] == [carton.code]
    assert store.failed_cartons() == []


def test_old_database_without_failure_columns_is_migrated(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        "CREATE TABLE cartons (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL UNIQUE,"
        " item TEXT NOT NULL, target_g REAL NOT NULL, tolerance_g REAL NOT NULL,"
        " packs_per_carton INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'open',"
        " is_partial INTEGER NOT NULL DEFAULT 0, opened_at TEXT NOT NULL, closed_at TEXT,"
        " printed_at TEXT, reprint_count INTEGER NOT NULL DEFAULT 0,"
        " synced INTEGER NOT NULL DEFAULT 0);"
        " INSERT INTO cartons (code, item, target_g, tolerance_g, packs_per_carton, status,"
        " opened_at) VALUES ('OLD-1', 'I', 1, 1, 1, 'closed', 'now');"
    )
    connection.commit()
    connection.close()
    migrated = CartonStore(path)
    assert [record.code for record in migrated.unsynced_cartons()] == ["OLD-1"]
    migrated.mark_sync_failed("OLD-1", 400, "bad")
    assert migrated.unsynced_cartons() == []
    migrated._connection.close()


def test_last_closed_carton_reports_print_state(tmp_path):
    store = CartonStore(tmp_path / "last.db", station_code="S1")
    assert store.last_closed_carton() is None
    first = store.open_carton("ITEM", 1000, 10, 2)
    store.add_pack(first.id, 1000)
    store.close_carton(first.id, is_partial=True)
    second = store.open_carton("ITEM", 1000, 10, 2)
    store.add_pack(second.id, 1000)
    closed = store.close_carton(second.id, is_partial=True)

    assert store.last_closed_carton().code == closed.code
    assert store.last_closed_carton().printed_at is None
    store.mark_printed(second.id)
    assert store.last_closed_carton().printed_at is not None


def test_oldest_unprinted_carton_skips_printed_and_open(tmp_path):
    store = CartonStore(tmp_path / "old.db", station_code="S1")
    assert store.oldest_unprinted_carton() is None
    codes = []
    for _ in range(3):
        carton = store.open_carton("ITEM", 1000, 10, 2)
        store.add_pack(carton.id, 1000)
        store.close_carton(carton.id, is_partial=True)
        codes.append((carton.id, carton.code))
    store.open_carton("ITEM", 1000, 10, 2)
    store.mark_printed(codes[0][0])

    assert store.oldest_unprinted_carton().code == codes[1][1]


PRE_WAVE_SCHEMA = """
CREATE TABLE cartons (
    id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL UNIQUE, item TEXT NOT NULL,
    target_g REAL NOT NULL, tolerance_g REAL NOT NULL, packs_per_carton INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'open', is_partial INTEGER NOT NULL DEFAULT 0,
    opened_at TEXT NOT NULL, closed_at TEXT, printed_at TEXT,
    reprint_count INTEGER NOT NULL DEFAULT 0, synced INTEGER NOT NULL DEFAULT 0,
    sync_failed_status INTEGER, sync_failed_body TEXT);
CREATE TABLE packs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, carton_id INTEGER NOT NULL REFERENCES cartons(id),
    weight_g REAL NOT NULL, weighed_at TEXT NOT NULL);
CREATE TABLE reprints (
    id INTEGER PRIMARY KEY AUTOINCREMENT, carton_id INTEGER NOT NULL REFERENCES cartons(id),
    reprinted_at TEXT NOT NULL);
CREATE TABLE item_config (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO cartons (code, item, target_g, tolerance_g, packs_per_carton, status, opened_at,
    closed_at) VALUES ('OLD-1', 'RICE', 500, 5, 1, 'closed', 'now', 'now');
INSERT INTO packs (carton_id, weight_g, weighed_at) VALUES (1, 500, 'now');
INSERT INTO cartons (code, item, target_g, tolerance_g, packs_per_carton, status, opened_at)
    VALUES ('OLD-2', 'RICE', 500, 5, 2, 'open', 'now');
"""


@pytest.fixture
def pre_wave_database(tmp_path):
    import sqlite3

    path = tmp_path / "pre-wave.db"
    connection = sqlite3.connect(path)
    connection.executescript(PRE_WAVE_SCHEMA)
    connection.commit()
    connection.close()
    return path


def test_pre_wave_database_is_upgraded_in_place(pre_wave_database):
    store = CartonStore(pre_wave_database, station_code="S1")

    old = store.current_open_carton()
    assert (old.code, old.item_name, old.label_skipped_reason) == ("OLD-2", None, None)
    assert (old.items_per_pack, old.qty) == (1, len(old.packs))
    assert [carton.code for carton in store.unsynced_cartons()] == ["OLD-1"]
    assert store.count_unsynced() == 1
    indexes = {row[1] for row in store._connection.execute("PRAGMA index_list(packs)")}
    assert "packs_by_carton" in indexes
    CartonStore(pre_wave_database, station_code="S1")
    store._connection.close()


def test_item_name_is_snapshotted_when_the_carton_opens(store):
    carton = store.open_carton("ITEM-1", 500, 5, 2, item_name="Round 500ML T/T")

    assert carton.item_name == "Round 500ML T/T"
    assert store.current_open_carton().item_name == "Round 500ML T/T"


def test_counts_match_the_lists_without_loading_cartons(store):
    for _ in range(3):
        carton = open_carton(store, packs_per_carton=1)
        fill(store, carton, 1)
        store.close_carton(carton.id, is_partial=False)
    first, second, _third = store.unsynced_cartons()
    store.mark_synced(first.code)
    store.mark_sync_failed(second.code, 400, "bad")

    assert (store.count_unsynced(), store.count_failed()) == (1, 1)
    assert store.count_unsynced() == len(store.unsynced_cartons())
    assert store.count_failed() == len(store.failed_cartons())


def test_skipping_a_label_records_the_reason_and_counts_as_printed(store):
    carton = open_carton(store, packs_per_carton=1)
    fill(store, carton, 1)
    closed = store.close_carton(carton.id, is_partial=False)

    store.skip_label(closed.id, "printer broken, label written by hand")

    skipped = store.last_closed_carton()
    assert skipped.printed_at is not None
    assert skipped.label_skipped_reason == "printer broken, label written by hand"
    assert skipped.label_skipped_at is not None
    assert store.oldest_unprinted_carton() is None


def test_metadata_round_trips(store):
    assert store.get_metadata("printer_mode") is None
    store.set_metadata("printer_mode", "real")
    assert store.get_metadata("printer_mode") == "real"


def test_a_full_carton_of_ten_packs_at_100_items_holds_1000(store):
    carton = store.open_carton("ITEM-1", 500, 5, 10, items_per_pack=100)
    fill(store, carton, 10)

    closed = store.close_carton(carton.id, is_partial=False)

    assert (closed.items_per_pack, closed.qty) == (100, 1000)


def test_a_partial_carton_of_three_packs_at_100_items_holds_300(store):
    carton = store.open_carton("ITEM-1", 500, 5, 10, items_per_pack=100)
    fill(store, carton, 3)

    assert store.close_carton(carton.id, is_partial=True).qty == 300


def test_items_per_pack_defaults_to_one_and_survives_a_reload(store, tmp_path):
    carton = open_carton(store)
    fill(store, carton, 2)
    assert (store.current_open_carton().items_per_pack, store.current_open_carton().qty) == (1, 2)

    second = CartonStore(tmp_path / "station.db", station_code="STN1")
    assert second.current_open_carton().items_per_pack == 1
    second._connection.close()


def test_a_cached_config_from_before_items_per_pack_reads_one(store):
    store.save_item_config({"item": "I", "item_name": "N", "target_g": 1.0, "tolerance_g": 0.0,
                            "packs_per_carton": 2})
    assert store.get_item_config()["items_per_pack"] == 1
    store._connection.execute("DELETE FROM item_config WHERE key = 'items_per_pack'")
    assert store.get_item_config()["items_per_pack"] == 1


def test_a_carton_open_across_the_upgrade_syncs_with_items_per_pack_and_qty(pre_wave_database):
    from packstation.sync import carton_payload

    store = CartonStore(pre_wave_database, station_code="S1")
    old = store.current_open_carton()
    store.add_pack(old.id, 500.0)
    store.add_pack(old.id, 501.0)
    closed = store.close_carton(old.id, is_partial=True)
    config = StationConfig("S1", "http://erp", "k", "s", pre_wave_database)

    payload = carton_payload(closed, config)

    assert (payload["items_per_pack"], payload["qty"], payload["pack_count"]) == (1, 2, 2)
    store._connection.close()


def test_every_payload_carries_items_per_pack_and_qty(store, tmp_path):
    from packstation.sync import carton_payload

    carton = open_carton(store)
    fill(store, carton, 1)
    payload = carton_payload(store.close_carton(carton.id, True), StationConfig(
        "STN1", "http://erp", "k", "s", tmp_path / "station.db"))

    assert {"items_per_pack", "qty"} <= set(payload)
    assert isinstance(payload["items_per_pack"], int) and isinstance(payload["qty"], int)


BOX_DEFAULTS = {"packing_weight_g": 0, "box_tolerance_g": 0, "pack_hold_s": 10, "box_hold_s": 3}
RICE = {"item": "RICE", "item_name": "Rice", "target_g": 4500.0, "tolerance_g": 100.0,
        "packs_per_carton": 10, "items_per_pack": 1, **BOX_DEFAULTS}
BEANS = {"item": "BEANS", "item_name": "Beans", "target_g": 1000.0, "tolerance_g": 20.0,
         "packs_per_carton": 6, "items_per_pack": 24, **BOX_DEFAULTS}


def test_item_list_is_empty_before_the_first_pull(store):
    assert store.get_item_list() == []


def test_item_list_round_trips_in_order_and_survives_reopen(tmp_path):
    path = tmp_path / "station.db"
    CartonStore(path).save_item_list([RICE, BEANS])

    assert CartonStore(path).get_item_list() == [RICE, BEANS]


def test_item_list_entries_without_items_per_pack_read_one(store):
    store.save_item_list([{key: value for key, value in RICE.items() if key != "items_per_pack"}])

    assert store.get_item_list() == [RICE]


def test_saving_the_item_list_replaces_the_previous_one(store):
    store.save_item_list([RICE, BEANS])
    store.save_item_list([RICE])

    assert store.get_item_list() == [RICE]


def test_active_item_survives_reopen_and_each_change_is_logged(tmp_path):
    path = tmp_path / "station.db"
    clock = iter([NOON, NOON + timedelta(minutes=5), NOON + timedelta(minutes=9)])
    first = CartonStore(path, clock=lambda: next(clock))
    assert first.get_active_item() is None
    first.set_active_item(RICE)
    first.set_active_item(BEANS)

    reopened = CartonStore(path)
    assert reopened.get_active_item() == BEANS
    assert reopened.item_switches() == [
        (NOON.isoformat(), None, "RICE"),
        ((NOON + timedelta(minutes=5)).isoformat(), "RICE", "BEANS"),
    ]


def test_new_settings_of_the_same_active_item_are_not_logged_as_a_switch(store):
    store.set_active_item(RICE)
    store.set_active_item({**RICE, "target_g": 4600.0})

    assert store.get_active_item()["target_g"] == 4600.0
    assert [switch[1:] for switch in store.item_switches()] == [(None, "RICE")]


def test_item_notice_is_kept_until_cleared(tmp_path):
    path = tmp_path / "station.db"
    CartonStore(path).set_item_notice("Beans is no longer set up - now packing Rice")

    store = CartonStore(path)
    assert store.get_item_notice() == "Beans is no longer set up - now packing Rice"
    store.set_item_notice(None)
    assert store.get_item_notice() is None


def test_a_carton_keeps_every_setting_it_was_opened_with(store):
    carton = store.open_carton("BEANS", 1000.0, 20.0, 6, item_name="Beans", items_per_pack=24)
    store.set_active_item(RICE)

    reloaded = store.current_open_carton()
    assert (reloaded.item, reloaded.item_name, reloaded.target_g, reloaded.tolerance_g,
            reloaded.packs_per_carton, reloaded.items_per_pack) == (
        "BEANS", "Beans", 1000.0, 20.0, 6, 24)
    assert reloaded.code == carton.code


def test_label_sync_state_is_an_additive_nullable_column(tmp_path):
    store = CartonStore(tmp_path / "station.db")
    carton = store.open_carton("RICE", 1000, 5, 1)
    store.add_pack(carton.id, 1000)
    store.close_carton(carton.id, is_partial=False)
    store.mark_synced(carton.code)
    assert store.labels_to_sync() == []
    store.mark_printed(carton.id)

    assert [entry.code for entry in store.labels_to_sync()] == [carton.code]
    store.mark_label_synced(carton.code, "Printed")
    assert store.labels_to_sync() == []
    columns = {row[1]: row for row in store._connection.execute("PRAGMA table_info(cartons)")}
    assert columns["label_synced"][3] == 0  # nullable


def test_marking_synced_with_the_label_sent_settles_the_label(tmp_path):
    store = CartonStore(tmp_path / "station.db")
    carton = store.open_carton("RICE", 1000, 5, 1)
    store.add_pack(carton.id, 1000)
    store.close_carton(carton.id, is_partial=False)
    store.mark_printed(carton.id)

    store.mark_synced(carton.code, 0, label_synced="Printed")

    assert store.labels_to_sync() == []


def test_an_item_cache_written_before_the_upgrade_reads_with_the_defaults(store):
    old = {"item": "I", "item_name": "N", "target_g": 1000.0, "tolerance_g": 20.0,
           "packs_per_carton": 2, "items_per_pack": 5}
    store._connection.executemany(
        "INSERT INTO item_config (key, value) VALUES (?, ?)",
        [(name, json.dumps(value)) for name, value in old.items()],
    )
    store.set_metadata("item_list", json.dumps([old]))

    assert store.get_item_config() == {**old, **BOX_DEFAULTS}
    assert store.get_item_list() == [{**old, **BOX_DEFAULTS}]
