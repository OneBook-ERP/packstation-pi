import json

import pytest

from packstation.seed import main
from packstation.store import CartonStore


def write_config(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({
        "station_code": "S01", "erp_url": "http://127.0.0.1:1", "api_key": "demo",
        "api_secret": "demo", "db_path": str(tmp_path / "station.db"),
    }))
    return config_path


def test_seed_writes_the_cached_item_config(tmp_path, capsys):
    main(["--config", str(write_config(tmp_path)), "--code", "RO-500", "--item",
          "Round 500ML T/T", "--target", "500", "--tolerance", "10", "--packs", "24"])

    stored = CartonStore(tmp_path / "station.db").get_item_config()
    assert stored == {
        "item": "RO-500", "item_name": "Round 500ML T/T", "target_g": 500.0,
        "tolerance_g": 10.0, "packs_per_carton": 24, "items_per_pack": 1,
        "packing_weight_g": 0, "box_tolerance_g": 0, "pack_hold_s": 10, "box_hold_s": 3,
    }
    assert "Seeded Round 500ML T/T (RO-500)" in capsys.readouterr().out


def test_seed_requires_the_erp_item_code(tmp_path, capsys):
    with pytest.raises(SystemExit):
        main(["--config", str(write_config(tmp_path)), "--item", "Round 500ML T/T",
              "--target", "500", "--tolerance", "10", "--packs", "24"])

    assert "--code" in capsys.readouterr().err


def test_seed_can_set_items_per_pack(tmp_path):
    main(["--config", str(write_config(tmp_path)), "--code", "RO-500", "--item", "Round 500ML T/T",
          "--target", "500", "--tolerance", "10", "--packs", "10", "--items-per-pack", "100"])

    assert CartonStore(tmp_path / "station.db").get_item_config()["items_per_pack"] == 100


def test_seed_refuses_zero_items_per_pack(tmp_path, capsys):
    with pytest.raises(SystemExit):
        main(["--config", str(write_config(tmp_path)), "--code", "RO-500", "--item", "R",
              "--target", "500", "--tolerance", "10", "--packs", "10", "--items-per-pack", "0"])

    assert "--items-per-pack" in capsys.readouterr().err


def seed(tmp_path, *extra):
    main(["--config", str(write_config(tmp_path)), *extra])


def test_seed_lists_the_default_item(tmp_path):
    seed(tmp_path, "--code", "RO-500", "--item", "Round", "--target", "500", "--tolerance", "10",
         "--packs", "24")

    assert [entry["item"] for entry in CartonStore(tmp_path / "station.db").get_item_list()] == ["RO-500"]


def test_seed_add_lists_another_item_and_keeps_the_default(tmp_path, capsys):
    seed(tmp_path, "--code", "RO-500", "--item", "Round", "--target", "500", "--tolerance", "10",
         "--packs", "24")
    seed(tmp_path, "--add", "--code", "SQ-750", "--item", "Square", "--target", "750",
         "--tolerance", "15", "--packs", "12", "--items-per-pack", "50")
    seed(tmp_path, "--code", "RO-500", "--item", "Round", "--target", "520", "--tolerance", "10",
         "--packs", "24")

    store = CartonStore(tmp_path / "station.db")
    assert store.get_item_config()["item"] == "RO-500"
    assert [(entry["item"], entry["target_g"], entry["items_per_pack"])
            for entry in store.get_item_list()] == [("RO-500", 520.0, 1), ("SQ-750", 750.0, 50)]
    assert "Added Square (SQ-750)" in capsys.readouterr().out


def test_seed_add_before_a_default_is_refused(tmp_path, capsys):
    with pytest.raises(SystemExit):
        seed(tmp_path, "--add", "--code", "SQ-750", "--item", "Square", "--target", "750",
             "--tolerance", "15", "--packs", "12")

    assert "seed the default item first" in capsys.readouterr().err


@pytest.mark.parametrize("tolerance", ["0", "500", "600"])
def test_seed_refuses_a_tolerance_not_above_zero_and_below_the_target(tmp_path, capsys, tolerance):
    with pytest.raises(SystemExit):
        seed(tmp_path, "--code", "RO-500", "--item", "Round", "--target", "500",
             "--tolerance", tolerance, "--packs", "24")

    assert "tolerance" in capsys.readouterr().err
    assert CartonStore(tmp_path / "station.db").get_item_config() is None


def test_seed_accepts_box_settings(tmp_path, capsys):
    base = ["--code", "RO-500", "--item", "Round", "--target", "500", "--tolerance", "10",
            "--packs", "10"]
    seed(tmp_path, *base, "--packing-weight", "350", "--box-tolerance", "50", "--pack-hold", "5",
         "--box-hold", "2")

    stored = CartonStore(tmp_path / "station.db").get_item_config()
    assert (stored["packing_weight_g"], stored["box_tolerance_g"]) == (350, 50)
    assert (stored["pack_hold_s"], stored["box_hold_s"]) == (5, 2)

    with pytest.raises(SystemExit):
        seed(tmp_path, *base, "--box-tolerance", "5")
    assert "box_tolerance_g" in capsys.readouterr().err
