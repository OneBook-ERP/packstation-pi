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


def test_label_size_defaults_to_100_by_75_mm(tmp_path):
    config = StationConfig.from_file(write_config(tmp_path))
    assert (config.label_width_mm, config.label_height_mm) == (100, 75)
    assert (config.label_size.width_dots, config.label_size.height_dots) == (800, 600)


def test_label_size_can_be_configured(tmp_path):
    config = StationConfig.from_file(write_config(tmp_path, label_width_mm=102, label_height_mm=152))
    assert (config.label_size.width_dots, config.label_size.height_dots) == (816, 1215)


@pytest.mark.parametrize(
    "extra",
    [{"label_width_mm": 0}, {"label_width_mm": 24}, {"label_width_mm": 121}, {"label_height_mm": 19},
     {"label_height_mm": 301}, {"label_width_mm": 100.5}, {"label_height_mm": "75"},
     {"label_width_mm": True}],
)
def test_label_size_must_be_whole_mm_within_the_printer_range(tmp_path, extra):
    with pytest.raises(ValueError, match="label_"):
        StationConfig.from_file(write_config(tmp_path, **extra))


def test_the_stability_band_defaults_to_ten_grams(tmp_path):
    assert StationConfig.from_file(write_config(tmp_path)).scale_stable_band_g == 10


def test_the_stability_band_can_be_set(tmp_path):
    config = StationConfig.from_file(write_config(tmp_path, scale_stable_band_g=20))
    assert config.scale_stable_band_g == 20


@pytest.mark.parametrize("value", [0, -5, 2.5, True, "10", 51])
def test_the_stability_band_must_be_whole_grams_from_one_to_fifty(tmp_path, value):
    with pytest.raises(ValueError, match="scale_stable_band_g"):
        StationConfig.from_file(write_config(tmp_path, scale_stable_band_g=value))


def test_the_stability_band_error_says_what_is_allowed(tmp_path):
    with pytest.raises(ValueError) as raised:
        StationConfig.from_file(write_config(tmp_path, scale_stable_band_g=0))

    assert str(raised.value) == (
        "scale_stable_band_g must be a whole number of grams from 1 to 50, got 0"
    )


def test_stale_after_must_stay_below_the_shortest_hold(tmp_path):
    assert StationConfig.from_file(write_config(tmp_path, scale_stale_after_s=0.9))
    with pytest.raises(ValueError, match="below the 1 s shortest hold"):
        StationConfig.from_file(write_config(tmp_path, scale_stale_after_s=1.0))
