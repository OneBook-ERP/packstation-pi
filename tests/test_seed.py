import json

from packstation.seed import main
from packstation.store import CartonStore


def test_seed_writes_the_cached_item_config(tmp_path, capsys):
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({
        "station_code": "S01", "erp_url": "http://127.0.0.1:1", "api_key": "demo",
        "api_secret": "demo", "db_path": str(tmp_path / "station.db"),
    }))

    main(["--config", str(config_path), "--item", "Basmati 4.5 kg", "--target", "4500",
          "--tolerance", "100", "--packs", "10"])

    stored = CartonStore(tmp_path / "station.db").get_item_config()
    assert stored == {
        "item": "Basmati 4.5 kg", "item_name": "Basmati 4.5 kg", "target_g": 4500.0,
        "tolerance_g": 100.0, "packs_per_carton": 10,
    }
    assert "Seeded Basmati 4.5 kg" in capsys.readouterr().out
