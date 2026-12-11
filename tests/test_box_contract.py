import json
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "box_contract"

ITEM_KEYS = {
    "item": str,
    "item_name": str,
    "target_weight_grams": int,
    "tolerance_grams": int,
    "packs_per_carton": int,
    "items_per_pack": int,
    "packing_weight_grams": int,
    "box_tolerance_grams": int,
    "pack_hold_seconds": int,
    "box_hold_seconds": int,
}
CONFIG_KEYS = {"station_code": str, **ITEM_KEYS, "default_item": str, "items": list}
CARTON_KEYS = {
    "carton_code": str,
    "station_code": str,
    "item": str,
    "item_name": str,
    "pack_count": int,
    "packs_per_carton": int,
    "items_per_pack": int,
    "qty": int,
    "total_weight_grams": int,
    "target_weight_grams": int,
    "tolerance_grams": int,
    "is_partial": bool,
    "closed_at": str,
    "reprint_count": int,
    "operator_id": str,
    "closed_by_id": str,
    "packs": list,
    "box_weighed": bool,
    "packing_weight_grams": int,
    "box_tolerance_grams": int,
    "expected_gross_grams": (int, type(None)),
    "gross_weight_grams": (int, type(None)),
    "box_override": bool,
    "override_reason": (str, type(None)),
    "override_supervisor": (str, type(None)),
}
PACK_KEYS = {"sequence": int, "weight_grams": int, "weighed_at": str}


def load(name):
    return json.loads((FIXTURES / name).read_text())


def check_shape(row, spec):
    assert set(row) == set(spec)
    for key, kind in spec.items():
        # bool is an int subclass, so int fields must not be bool.
        if kind is int:
            assert type(row[key]) is int, key
        else:
            assert type(row[key]) in (kind if isinstance(kind, tuple) else (kind,)), key


def test_contract_fixtures_have_the_agreed_keys_and_types():
    config = load("station_config.json")["message"]
    check_shape(config, CONFIG_KEYS)
    assert [row["item"] for row in config["items"]] == ["ITEM-001", "ITEM-NOBOX"]
    for row in config["items"]:
        check_shape(row, ITEM_KEYS)
    assert config["items"][1]["box_tolerance_grams"] == 0
    assert config["items"][1]["packing_weight_grams"] == 0

    for name in ("carton_box_weighed.json", "carton_box_override.json", "carton_not_box_weighed.json"):
        carton = load(name)["carton"]
        check_shape(carton, CARTON_KEYS)
        for pack in carton["packs"]:
            check_shape(pack, PACK_KEYS)
        assert len(carton["packs"]) == carton["pack_count"]

    for name in ("carton_box_weighed.json", "carton_box_override.json"):
        carton = load(name)["carton"]
        assert carton["box_weighed"] is True
        assert carton["expected_gross_grams"] == carton["total_weight_grams"] + carton["packing_weight_grams"]

    plain = load("carton_not_box_weighed.json")["carton"]
    assert plain["box_weighed"] is False
    assert plain["expected_gross_grams"] is None and plain["gross_weight_grams"] is None
