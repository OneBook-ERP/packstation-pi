import json

import pytest

from packstation import __main__ as entry


def write_config(tmp_path, **extra):
    path = tmp_path / "config.json"
    values = {"station_code": "S1", "erp_url": "http://erp", "api_key": "k", "api_secret": "s",
              "db_path": str(tmp_path / "station.db"), "scale_port": "/dev/ttyUSB0"}
    path.write_text(json.dumps({**values, **extra}))
    return path


def test_the_configured_stale_window_reaches_the_serial_scale(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        entry, "SerialScale", lambda port, baud, parser, **options: captured.update(options)
    )

    entry.build_scale(entry.DeviceOptions(scale_port="/dev/ttyUSB0"), False, 0.7)

    assert captured == {"stale_after_seconds": 0.7}


def test_an_invalid_stale_window_stops_the_service_with_a_clear_message(tmp_path):
    path = write_config(tmp_path, scale_stale_after_s=1.5)

    with pytest.raises(SystemExit, match="scale_stale_after_s"):
        entry.main(["--config", str(path), "--simulate"])
