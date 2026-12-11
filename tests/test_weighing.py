import time

import pytest

from packstation.weighing import (
    BOX_HOLD_RANGE_S,
    BOX_TOLERANCE_RANGE_G,
    DEFAULT_BOX_HOLD_S,
    DEFAULT_PACK_HOLD_S,
    HOLD_MS,
    MIN_HOLD_S,
    PACK_HOLD_RANGE_S,
    PACKING_WEIGHT_RANGE_G,
    PackCounter,
    box_settings_problem,
)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance_ms(self, milliseconds):
        self.now += milliseconds / 1000


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def counter(clock):
    return PackCounter(target_g=4500, tolerance_g=100, packs_per_carton=10, clock=clock)


def accept_pack(counter, clock, weight_g=4510):
    counter.feed(weight_g)
    clock.advance_ms(1000)
    return counter.feed(weight_g)


def remove_pack(counter):
    return counter.feed(0)


def test_accepts_after_one_second_in_window(counter, clock):
    assert counter.feed(4510).state == "in_range"
    clock.advance_ms(999)
    assert counter.feed(4510).state == "in_range"
    clock.advance_ms(1)
    verdict = counter.feed(4510)
    assert verdict.state == "accepted"
    assert verdict.accepted_weight_g == 4510
    assert counter.accepted_packs == [4510]
    clock.advance_ms(5000)
    assert counter.feed(4510).accepted_weight_g is None
    assert counter.accepted_packs == [4510]


def test_hold_remaining_counts_down(counter, clock):
    counter.feed(4500)
    clock.advance_ms(400)
    assert counter.feed(4500).hold_remaining_ms == 600


def test_requires_empty_platform_between_packs(counter, clock):
    accept_pack(counter, clock)
    clock.advance_ms(5000)
    counter.feed(4500)
    clock.advance_ms(5000)
    assert counter.feed(4500).state != "accepted"
    assert counter.feed(50).state != "empty"
    assert counter.feed(49).state == "empty"
    assert accept_pack(counter, clock, 4480).state == "accepted"
    assert counter.accepted_packs == [4510, 4480]


def test_window_edge_bounce_restarts_hold(counter, clock):
    for weight_g in [4399, 4401] * 5:
        assert counter.feed(weight_g).state != "accepted"
        clock.advance_ms(600)
    assert counter.accepted_packs == []
    assert counter.feed(4401).state == "in_range"
    clock.advance_ms(400)
    assert counter.feed(4401).state == "accepted"
    assert counter.accepted_packs == [4401]


@pytest.mark.parametrize("weight_g", [4400, 4600])
def test_boundaries_inclusive_accept(counter, clock, weight_g):
    assert accept_pack(counter, clock, weight_g).state == "accepted"


@pytest.mark.parametrize(("weight_g", "state"), [(4399, "too_light"), (4601, "too_heavy")])
def test_boundaries_outside_never_accept(counter, clock, weight_g, state):
    assert accept_pack(counter, clock, weight_g).state == state
    assert counter.accepted_packs == []


def test_too_light_reports_grams_to_add(counter):
    verdict = counter.feed(4150)
    assert verdict.state == "too_light"
    assert verdict.delta_g == 350


def test_too_heavy_reports_negative_grams_to_remove(counter):
    verdict = counter.feed(4700)
    assert verdict.state == "too_heavy"
    assert verdict.delta_g == -200


def test_in_range_has_zero_delta(counter):
    assert counter.feed(4450).delta_g == 0


def test_empty_platform_is_empty(counter):
    assert counter.feed(0).state == "empty"


def test_none_blocks_acceptance(counter, clock):
    counter.feed(4500)
    clock.advance_ms(900)
    verdict = counter.feed(None)
    assert verdict.state == "scale_unavailable"
    assert verdict.accepted_weight_g is None
    clock.advance_ms(900)
    assert counter.feed(4500).state == "in_range"
    assert counter.accepted_packs == []
    clock.advance_ms(1000)
    assert counter.feed(4500).state == "accepted"


def test_carton_full_after_ten(counter, clock):
    for _ in range(10):
        assert accept_pack(counter, clock).state == "accepted"
        remove_pack(counter)
    assert len(counter.accepted_packs) == 10
    assert accept_pack(counter, clock).state == "carton_full"
    assert len(counter.accepted_packs) == 10


def test_reset_starts_new_carton(counter, clock):
    for _ in range(10):
        accept_pack(counter, clock)
        remove_pack(counter)
    counter.reset()
    assert counter.accepted_packs == []
    assert accept_pack(counter, clock).state == "accepted"


def test_uses_injected_clock_not_wall_clock(counter, clock, monkeypatch):
    monkeypatch.setattr(time, "monotonic", lambda: 10**9)
    monkeypatch.setattr(time, "time", lambda: 10**9)
    counter.feed(4500)
    assert counter.feed(4500).state == "in_range"
    clock.advance_ms(1000)
    assert counter.feed(4500).state == "accepted"


def test_master_data_comes_from_constructor(clock):
    counter = PackCounter(
        target_g=1000, tolerance_g=20, packs_per_carton=2, hold_ms=500, clock=clock
    )
    counter.feed(1019)
    clock.advance_ms(500)
    assert counter.feed(1019).state == "accepted"
    assert counter.feed(1021).state == "too_heavy"


def test_reset_with_last_pack_still_on_platform_does_not_double_count(counter, clock):
    for _ in range(9):
        accept_pack(counter, clock)
        remove_pack(counter)
    accept_pack(counter, clock)
    counter.reset()
    clock.advance_ms(5000)
    assert counter.feed(4510).state != "accepted"
    clock.advance_ms(5000)
    assert counter.feed(4510).state != "accepted"
    assert counter.accepted_packs == []
    assert counter.feed(49).state == "empty"
    assert accept_pack(counter, clock, 4490).state == "accepted"
    assert counter.accepted_packs == [4490]


def test_reset_after_full_carton_removed_does_not_block(counter, clock):
    for _ in range(10):
        accept_pack(counter, clock)
        remove_pack(counter)
    counter.reset()
    assert accept_pack(counter, clock).state == "accepted"


def test_reset_on_fresh_counter_does_not_block(counter, clock):
    counter.reset()
    assert accept_pack(counter, clock).state == "accepted"


def test_unstable_reading_restarts_the_hold(counter, clock):
    counter.feed(4510)
    clock.advance_ms(900)

    verdict = counter.feed(4510, is_stable=False)

    assert (verdict.state, verdict.hold_remaining_ms) == ("in_range", 1000)
    clock.advance_ms(200)
    assert counter.feed(4510).state == "in_range"
    assert counter.accepted_packs == []


def test_a_pack_settling_in_the_window_is_never_counted_while_unstable(counter, clock):
    for _ in range(5):
        counter.feed(4510, is_stable=False)
        clock.advance_ms(500)
    assert counter.accepted_packs == []
    counter.feed(4510)
    clock.advance_ms(1000)
    assert counter.feed(4510).state == "accepted"


def test_unstable_reading_outside_the_window_keeps_the_honest_verdict(counter):
    assert counter.feed(4000, is_stable=False).state == "too_light"
    assert counter.feed(10, is_stable=False).state == "empty"


def test_pack_in_range_verdicts_carry_the_total_hold(clock):
    counter = PackCounter(1000, 20, 10, hold_ms=10000, clock=clock)

    first = counter.feed(1000)
    clock.advance_ms(9900)
    almost = counter.feed(1000)
    clock.advance_ms(200)
    done = counter.feed(1000)

    assert (first.state, first.hold_total_ms, first.hold_remaining_ms) == ("in_range", 10000, 10000)
    assert (almost.state, almost.hold_total_ms, almost.hold_remaining_ms) == ("in_range", 10000, 100)
    assert done.state == "accepted"
    assert done.accepted_weight_g == 1000


def test_the_counter_keeps_its_one_second_default_hold(clock):
    assert HOLD_MS == 1000
    assert PackCounter(4500, 100, 10, clock=clock).feed(4500).hold_total_ms == 1000


def test_hold_constants():
    assert (DEFAULT_PACK_HOLD_S, DEFAULT_BOX_HOLD_S, MIN_HOLD_S) == (10, 3, 1)
    assert PACK_HOLD_RANGE_S == (1, 60)
    assert BOX_HOLD_RANGE_S == (1, 30)
    assert PACKING_WEIGHT_RANGE_G == (0, 20000)
    assert BOX_TOLERANCE_RANGE_G == (10, 2000)


EXAMPLE_ITEM = {
    "target_g": 1000,
    "tolerance_g": 20,
    "packing_weight_g": 350,
    "box_tolerance_g": 50,
    "pack_hold_s": 10,
    "box_hold_s": 3,
}


@pytest.mark.parametrize(
    "changes",
    [
        {"box_tolerance_g": 5},
        {"box_tolerance_g": 9},
        {"box_tolerance_g": 2001},
        {"box_tolerance_g": 980},
        {"box_tolerance_g": -1},
        {"box_tolerance_g": None},
        {"box_tolerance_g": True},
        {"pack_hold_s": 0},
        {"pack_hold_s": 61},
        {"pack_hold_s": 1.5},
        {"pack_hold_s": None},
        {"box_hold_s": 0},
        {"box_hold_s": 31},
        {"packing_weight_g": -1},
        {"packing_weight_g": 20001},
        {"packing_weight_g": "350"},
    ],
)
def test_box_settings_problem(changes):
    item = {**EXAMPLE_ITEM, **changes}

    problem = box_settings_problem(**item)

    assert problem is not None
    assert next(iter(changes)) in problem


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"box_tolerance_g": 0},
        {"box_tolerance_g": 10},
        {"box_tolerance_g": 979},
        {"packing_weight_g": 0},
        {"packing_weight_g": 20000},
        {"pack_hold_s": 1, "box_hold_s": 1},
        {"pack_hold_s": 60, "box_hold_s": 30},
    ],
)
def test_box_settings_within_their_limits_have_no_problem(changes):
    assert box_settings_problem(**{**EXAMPLE_ITEM, **changes}) is None


def test_box_tolerance_must_stay_below_the_lightest_accepted_pack():
    item = {**EXAMPLE_ITEM, "target_g": 200, "tolerance_g": 50, "box_tolerance_g": 150}

    assert "150" in box_settings_problem(**item)
    assert box_settings_problem(**{**item, "box_tolerance_g": 149}) is None
