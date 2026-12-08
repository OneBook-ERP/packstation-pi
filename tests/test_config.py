import json

import pytest

from packstation.config import StationConfig


def write_config(tmp_path, **extra):
    path = tmp_path / "config.json"
    values = {"station_code": "S1", "erp_url": "http://erp", "api_key": "k", "api_secret": "s",
              "db_path": str(tmp_path / "station.db")}
    path.write_text(json.dumps({**values, **extra}))
    return path


def test_scale_stale_window_defaults_to_half_a_second(tmp_path):
    assert StationConfig.from_file(write_config(tmp_path)).scale_stale_after_s == 0.5


def test_scale_stale_window_can_be_set_per_scale(tmp_path):
    config = StationConfig.from_file(write_config(tmp_path, scale_stale_after_s=0.8))
    assert config.scale_stale_after_s == 0.8


@pytest.mark.parametrize("value", [1.0, 2.0, 0, -0.5])
def test_scale_stale_window_must_be_positive_and_shorter_than_the_hold(tmp_path, value):
    with pytest.raises(ValueError, match="scale_stale_after_s"):
        StationConfig.from_file(write_config(tmp_path, scale_stale_after_s=value))
