"""A supervisor may accept a limited number of out-of-range packs on each roll."""

import pytest
from rig import Rig

from packstation.sync import carton_payload

ROLL = {"name": "ROLL-RUN-1", "batch_no": "R-001"}
LIMITS = {"allow_weight_per_roll": 2, "allow_weight_extra_g": 20, "roll": ROLL}


@pytest.fixture
def rig(tmp_path):
    rig = Rig(tmp_path)
    rig.store.save_limits(LIMITS)
    return rig


def place(rig, grams, hold_s=1.1):
    """Put a pack on the platform and hold it steady."""
    rig.scale.set_weight(grams)
    rig.service.tick()
    rig.clock.advance(hold_s)
    return rig.service.tick()


def lift(rig):
    rig.scale.set_weight(0)
    return rig.service.tick()


def test_a_steady_pack_just_outside_the_range_is_offered(rig):
    state = place(rig, 1025)

    assert state.verdict == "too_heavy"
    assert (state.allow_left, state.allow_weight_g, state.roll_batch) == (2, 1025, "R-001")


def test_allowing_it_counts_the_pack_with_reason_and_roll(rig):
    place(rig, 1025)
    rig.service.allow_weight("Material variation", 1025, None)
    state = rig.service.tick()

    assert state.pack_count == 1
    assert state.allow_left == 1
    assert state.allow_weight_g is None  # the same pack is not offered twice
    pack = rig.store.current_open_carton().packs[0]
    assert (pack.weight_g, pack.override_reason) == (1025, "Material variation")


def test_only_the_configured_number_per_roll(rig):
    for _ in range(2):
        place(rig, 975)
        rig.service.allow_weight("Material variation", 975, None)
        lift(rig)
    state = place(rig, 975)

    assert (state.allow_left, state.allow_weight_g) == (0, None)
    with pytest.raises(ValueError, match="No allowed packs left on this roll"):
        rig.service.allow_weight("Material variation", 975, None)

    rig.store.save_limits({**LIMITS, "roll": {"name": "ROLL-RUN-2", "batch_no": "R-002"}})
    assert rig.service.tick().allow_left == 2


def test_too_far_outside_the_range_is_never_offered(rig):
    state = place(rig, 1100)

    assert (state.allow_left, state.allow_weight_g) == (2, None)
    with pytest.raises(ValueError):
        rig.service.allow_weight("Material variation", 1100, None)


def test_without_an_open_roll_nothing_can_be_allowed(rig):
    rig.store.save_limits({**LIMITS, "roll": None})
    state = place(rig, 1025)

    assert (state.allow_left, state.allow_weight_g, state.roll_batch) == (2, None, None)
    with pytest.raises(ValueError, match="No roll is open"):
        rig.service.allow_weight("Material variation", 1025, None)


def test_the_feature_is_hidden_unless_the_erp_sets_a_count(tmp_path):
    state = place(Rig(tmp_path), 1025)

    assert (state.allow_left, state.allow_weight_g) == (None, None)


def test_the_erp_is_told_which_pack_was_allowed(rig):
    place(rig, 1025)
    rig.service.allow_weight("Material variation", 1025, None)
    lift(rig)
    place(rig, 1000)
    carton = rig.store.current_open_carton()

    packs = carton_payload(carton, rig.config)["packs"]

    assert packs[0]["override_reason"] == "Material variation"
    assert "override_reason" not in packs[1]
