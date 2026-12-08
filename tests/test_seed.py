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
        "tolerance_g": 10.0, "packs_per_carton": 24,
    }
    assert "Seeded Round 500ML T/T (RO-500)" in capsys.readouterr().out


def test_seed_requires_the_erp_item_code(tmp_path, capsys):
    with pytest.raises(SystemExit):
        main(["--config", str(write_config(tmp_path)), "--item", "Round 500ML T/T",
              "--target", "500", "--tolerance", "10", "--packs", "24"])

    assert "--code" in capsys.readouterr().err
