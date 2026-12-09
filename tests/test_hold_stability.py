"""The 1 s hold on a scale without a stability flag (Task 12 fix round 1, review I2).

OPAL lines at 10 Hz go through the real OpalKgParser and PackCounter on one fake clock. Every
reading of the hold must stay within +-band (default 10 g) of the hold's centre, and the weight
must not drift between the first and second half of the hold, so a pack that is still being
filled or is creeping is not counted while it moves; flicker of one or two 5 g divisions
around a steady weight still completes the hold in about a second.
"""

import pytest

from packstation.scale.protocols.opal import OpalKgParser
from packstation.weighing import DEFAULT_STABLE_BAND_G, PackCounter

TARGET, TOLERANCE = 4500, 100


class Clock:
    def __init__(self):
        self.now = 500.0

    def __call__(self):
        return self.now


class Bench:
    """A scale streaming ten lines a second into the parser and the counter."""

    def __init__(self, band=None, target=TARGET, tolerance=TOLERANCE):
        self.clock = Clock()
        self.parser = OpalKgParser(clock=self.clock)
        options = {} if band is None else {"stable_band_g": band}
        self.counter = PackCounter(target, tolerance, 10, clock=self.clock, **options)
        self.log: list[tuple[float, int, str]] = []
        self.started = self.clock.now

    def stream(self, weights):
        for grams in weights:
            self.clock.now += 0.1
            reading = self.parser(f"{grams / 1000:.3f}\r\n".encode())
            verdict = self.counter.feed(reading.weight_g, reading.is_stable)
            self.log.append((round(self.clock.now - self.started, 1), grams, verdict.state))
            if verdict.state == "accepted":
                self.accepted = verdict.accepted_weight_g

    def accepted_at(self):
        return next((at for at, _grams, state in self.log if state == "accepted"), None)

    def accepted_while(self, start, end):
        return [entry for entry in self.log[start:end] if entry[2] == "accepted"]


def steady(grams, seconds):
    return [grams] * round(seconds * 10)


def test_the_default_band_is_ten_grams():
    assert DEFAULT_STABLE_BAND_G == 10


def test_a_weight_creeping_down_is_not_counted_until_it_stops():
    bench = Bench()
    bench.stream(steady(0, 1))
    creep = list(range(4640, 4519, -4))  # 4 g per reading, in range from 4600 down
    bench.stream(creep)
    moving_end = len(bench.log)
    bench.stream(steady(4520, 2))

    assert bench.accepted_while(0, moving_end) == []
    assert bench.accepted_at() is not None
    assert abs(bench.accepted - 4520) <= 5


def test_a_pack_still_being_filled_is_not_counted_while_it_rises():
    bench = Bench()
    bench.stream(steady(0, 1))
    fill = list(range(4300, 4481, 4))  # in range from 4400 up
    bench.stream(fill)
    moving_end = len(bench.log)
    bench.stream(steady(4480, 2))

    assert bench.accepted_while(0, moving_end) == []
    assert abs(bench.accepted - 4480) <= 5


def test_noise_of_twelve_and_a_half_grams_either_way_is_not_steady():
    bench = Bench()
    bench.stream(steady(0, 1))
    bench.stream([4485, 4510] * 30)  # 3 s

    assert bench.accepted_at() is None


@pytest.mark.parametrize("pair", [(4495, 4505), (4500, 4505), (4490, 4510)])
def test_flicker_of_one_or_two_divisions_completes_the_hold_in_about_a_second(pair):
    bench = Bench()
    bench.stream(steady(0, 1))
    placed = len(bench.log) / 10
    bench.stream(list(pair) * 15)

    assert bench.accepted_at() is not None
    assert bench.accepted_at() - placed <= 1.5
    assert abs(bench.accepted - sum(pair) / 2) <= 5


def test_a_steady_weight_is_counted_at_its_value():
    bench = Bench()
    bench.stream(steady(0, 1))
    bench.stream(steady(4505, 2))

    assert bench.accepted == 4505
    assert bench.accepted_at() - 1.0 <= 1.5


def test_a_narrower_band_needs_a_steadier_weight():
    bench = Bench(band=5)
    bench.stream(steady(0, 1))
    bench.stream([4490, 4510] * 15)

    assert bench.accepted_at() is None


def test_the_band_is_never_wider_than_half_the_tolerance():
    counter = PackCounter(200, 10, 10, stable_band_g=10)

    assert counter.stable_band_g == 5


def test_the_pi_demo_item_counts_a_steady_200_gram_pack():
    bench = Bench(target=200, tolerance=50)
    bench.stream(steady(0, 1))
    bench.stream([195, 200] * 10)

    assert bench.accepted in (197, 198)
