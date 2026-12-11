"""The box step: a closed box weighed against its expected gross after a steady box hold."""

import pytest

from packstation.weighing import BoxWeigher, State

EXPECTED, BOX_TOLERANCE, BOX_HOLD_MS = 10350, 50, 3000


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Bench:
    """A box weigher fed one reading every 0.1 s on a fake clock."""

    def __init__(self, **options):
        self.clock = Clock()
        self.weigher = BoxWeigher(EXPECTED, BOX_TOLERANCE, BOX_HOLD_MS, clock=self.clock, **options)
        self.verdicts = []

    def feed(self, weight_g, is_stable=True):
        verdict = self.weigher.feed(weight_g, is_stable)
        self.verdicts.append(verdict)
        return verdict

    def stream(self, weights, is_stable=True):
        for grams in weights:
            self.clock.now += 0.1
            self.feed(grams, is_stable)
        return self.verdicts[-1]

    def accepted(self):
        return [v for v in self.verdicts if v.accepted_weight_g is not None]


def steady(grams, seconds):
    return [grams] * round(seconds * 10)


def placed_after_empty():
    bench = Bench()
    bench.feed(0)
    return bench


def test_a_box_counts_only_after_the_platform_was_empty():
    bench = Bench()

    assert bench.feed(1000).state == State.BOX_CLEAR
    assert bench.stream(steady(10350, 4)).state == State.BOX_CLEAR
    assert bench.accepted() == []
    assert bench.feed(0).state == State.BOX_EMPTY
    verdict = bench.stream(steady(10350, 3.1))

    assert verdict.state == State.BOX_ACCEPTED
    assert verdict.accepted_weight_g == 10350


def test_a_steady_box_inside_the_window_is_accepted_at_its_mean_after_the_hold():
    bench = placed_after_empty()
    bench.stream([10360, 10355] * 16)

    accepted = bench.accepted()
    assert len(accepted) == 1
    assert accepted[0].accepted_weight_g == 10358


def test_the_box_hold_counts_down_with_its_total():
    bench = placed_after_empty()
    bench.feed(10350)
    verdict = bench.stream(steady(10350, 1.0))

    assert verdict.state == State.BOX_IN_RANGE
    assert verdict.hold_total_ms == 3000
    assert verdict.hold_remaining_ms == 2000


def test_the_box_hold_restarts_when_the_reading_leaves_the_window():
    bench = placed_after_empty()
    bench.stream(steady(10390, 2))
    assert bench.stream([10410]).state == State.BOX_TOO_HEAVY
    bench.stream(steady(10390, 2.9))
    assert bench.accepted() == []

    verdict = bench.stream(steady(10390, 0.2))

    assert verdict.state == State.BOX_ACCEPTED
    assert verdict.accepted_weight_g == 10390


def test_flicker_across_the_window_edge_never_accepts():
    bench = placed_after_empty()
    bench.stream([10398, 10402] * 16)  # past the 3 s hold
    in_window = bench.feed(10398)
    heavy = bench.feed(10402)

    assert in_window.state == State.BOX_IN_RANGE
    assert in_window.steady_g == 10400
    assert heavy.state == State.BOX_TOO_HEAVY
    assert heavy.steady_g == 10400
    bench.stream([10398, 10402] * 34)  # 10 s in all
    assert bench.accepted() == []


def test_out_of_range_box_reports_grams_over_and_under():
    bench = placed_after_empty()

    light = bench.feed(10230)
    heavy = bench.feed(10480)

    assert (light.state, light.delta_g) == (State.BOX_TOO_LIGHT, 120)
    assert (heavy.state, heavy.delta_g) == (State.BOX_TOO_HEAVY, -130)


def test_the_window_edges_are_inclusive():
    for grams in (10300, 10400):
        bench = placed_after_empty()
        assert bench.stream(steady(grams, 3.1)).accepted_weight_g == grams
    for grams, state in ((10299, State.BOX_TOO_LIGHT), (10401, State.BOX_TOO_HEAVY)):
        bench = placed_after_empty()
        assert bench.stream(steady(grams, 5)).state == state


def test_a_steady_out_of_range_box_offers_its_reading_for_an_override():
    bench = placed_after_empty()
    assert bench.stream(steady(10230, 2.5)).steady_g is None

    verdict = bench.stream(steady(10230, 0.6))

    assert (verdict.state, verdict.steady_g) == (State.BOX_TOO_LIGHT, 10230)
    assert bench.stream([10300]).steady_g is None


def test_lifting_and_replacing_the_box_restarts_the_hold():
    bench = placed_after_empty()
    bench.stream(steady(10350, 2))
    assert bench.stream([0]).state == State.BOX_EMPTY
    bench.stream(steady(10350, 2))
    assert bench.accepted() == []

    assert bench.stream(steady(10350, 1.1)).state == State.BOX_ACCEPTED


def test_unstable_readings_restart_the_box_hold():
    bench = placed_after_empty()
    bench.stream(steady(10350, 2.9))

    unstable = bench.stream([10350], is_stable=False)

    assert (unstable.state, unstable.hold_remaining_ms) == (State.BOX_IN_RANGE, 3000)
    bench.stream(steady(10350, 2.9))
    assert bench.accepted() == []
    assert bench.stream(steady(10350, 0.2)).state == State.BOX_ACCEPTED


def test_an_unstable_box_outside_the_window_keeps_the_honest_verdict():
    bench = placed_after_empty()

    verdict = bench.stream([10230], is_stable=False)

    assert (verdict.state, verdict.delta_g, verdict.steady_g) == (State.BOX_TOO_LIGHT, 120, None)


def test_no_reading_is_scale_unavailable_and_restarts_the_hold():
    bench = placed_after_empty()
    bench.stream(steady(10350, 2.9))

    assert bench.stream([None]).state == State.SCALE_UNAVAILABLE
    bench.stream(steady(10350, 2.9))
    assert bench.accepted() == []
    assert bench.stream(steady(10350, 0.2)).state == State.BOX_ACCEPTED


def test_a_box_reading_still_moving_is_not_accepted():
    bench = placed_after_empty()
    creep = list(range(10330, 10370, 1))  # 1 g per reading for 4 s

    bench.stream(creep)

    assert bench.accepted() == []


def test_the_box_is_accepted_once():
    bench = placed_after_empty()
    bench.stream(steady(10350, 3.1))
    later = bench.stream(steady(10350, 5))

    assert len(bench.accepted()) == 1
    assert later.state == State.BOX_ACCEPTED


def test_box_band_is_never_wider_than_half_the_box_tolerance():
    assert BoxWeigher(10350, 10, 3000, stable_band_g=10).stable_band_g == 5
    assert BoxWeigher(10350, 50, 3000, stable_band_g=10).stable_band_g == 10
    assert BoxWeigher(10350, 1, 3000, stable_band_g=10).stable_band_g == 1


def test_the_station_band_can_be_set_after_the_weigher_is_built():
    weigher = BoxWeigher(10350, 50, 3000)
    weigher.set_stable_band(20)
    assert weigher.stable_band_g == 20
    weigher.set_stable_band(40)
    assert weigher.stable_band_g == 25


@pytest.mark.parametrize(
    "value", ["box_clear", "box_empty", "box_too_light", "box_too_heavy", "box_in_range",
              "box_accepted"],
)
def test_box_states_have_their_wire_values(value):
    assert State(value) == value
