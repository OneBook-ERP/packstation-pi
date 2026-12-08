import json
from datetime import UTC, datetime, timedelta

import pytest

from packstation.config import StationConfig
from packstation.store import CartonStore

NOON = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


@pytest.fixture
def store(tmp_path):
    return CartonStore(tmp_path / "station.db", station_code="STN1")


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
    store.close_carton(carton.id, is_partial=False)
    store.void_carton(carton.id)
    assert store.unsynced_cartons() == []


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
    }
    store.save_item_config(config)
    assert store.get_item_config() == config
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
