"""A fixed box limit: the box is accepted between a minimum and a maximum weight."""

import pytest
from rig import Rig
from test_service_box import finish_packs, labels
from test_ui import client, show, window  # noqa: F401  (fixtures)

from packstation.sync import (
    InvalidMasterData,
    box_fields,
    read_item_config,
    require_valid_master_data,
)

LIMITS_G = {"packing_weight_g": 0, "box_tolerance_g": 0, "box_min_g": 10000, "box_max_g": 10500}


@pytest.fixture
def rig(tmp_path):
    rig = Rig(tmp_path, box=True)
    rig.store.save_item_config({**rig.store.get_item_config(), **LIMITS_G})
    return rig


def weigh_box(rig, grams):
    rig.scale.set_weight(0)
    rig.service.tick()
    rig.scale.set_weight(grams)
    rig.service.tick()
    rig.clock.advance(3.5)
    return rig.service.tick()


@pytest.mark.parametrize("grams", [10000, 10500])
def test_the_limits_themselves_are_accepted_and_print(rig, grams):
    assert finish_packs(rig).verdict == "box_clear"

    state = weigh_box(rig, grams)

    assert state.is_carton_closed
    assert len(labels(rig)) == 1


@pytest.mark.parametrize(("grams", "verdict", "delta"), [
    (9900, "box_too_light", 100),
    (10600, "box_too_heavy", -100),
])
def test_outside_the_limits_says_how_far_from_the_limit(rig, grams, verdict, delta):
    finish_packs(rig)

    state = weigh_box(rig, grams)

    assert (state.verdict, state.delta_g) == (verdict, delta)
    assert (state.box["min_g"], state.box["max_g"]) == (10000, 10500)
    assert labels(rig) == []


def test_the_limits_are_sent_to_erpnext(rig):
    finish_packs(rig)
    weigh_box(rig, 10200)

    sent = box_fields(rig.store.last_closed_carton())

    assert (sent["box_min_weight_grams"], sent["box_max_weight_grams"]) == (10000, 10500)


def message(**extra):
    return {"item": "I", "item_name": "I", "target_weight_grams": 440, "tolerance_grams": 5,
            "packs_per_carton": 10, **extra}


def test_the_limits_are_read_from_erpnext():
    config = read_item_config(message(box_min_weight_grams=5000, box_max_weight_grams=5500))

    assert (config.box_min_g, config.box_max_g) == (5000, 5500)
    require_valid_master_data(config)
    assert read_item_config(message()).box_max_g == 0


@pytest.mark.parametrize(("low", "high"), [(5000, 0), (0, 5500), (5500, 5000), (5000, 5000)])
def test_half_or_reversed_limits_are_refused(low, high):
    with pytest.raises(InvalidMasterData, match="box_min_g"):
        require_valid_master_data(
            read_item_config(message(box_min_weight_grams=low, box_max_weight_grams=high)))


BOX = {"expected_g": 5250, "tolerance_g": 250, "net_g": 4400, "packing_g": 700,
       "min_g": 5000, "max_g": 5500, "is_fixed": True, "steady_g": None,
       "waiting_since": None, "is_partial": False}


def test_the_screen_shows_the_limits(window, client):
    show(client, verdict="box_too_light", delta_g=100, weight_g=4900, pack_count=10, box=BOX)

    assert "accept 5.000 kg - 5.500 kg" in window.range_label.text()
    assert "Box too light by 100 g" in window.status_label.text()
