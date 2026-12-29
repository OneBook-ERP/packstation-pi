"""Loose packs and pieces weighed at shift end become the next shift's opening balance."""

from datetime import datetime, timedelta

import pytest
from rig import Rig

SHIFTS = [["9:00:00", "20:00:00"], ["20:00:00", "9:00:00"]]


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 29, 19, 30).astimezone()

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def rig(tmp_path, clock):
    rig = Rig(tmp_path, store_clock=clock)
    rig.store.save_limits({"shifts": SHIFTS})
    rig.service = rig.build_service(wall_clock=clock)
    return rig


def test_nothing_is_counted_while_loose_stock_is_weighed(rig):
    rig.service.begin_loose()
    state = rig.weigh_pack()

    assert state.pack_count == 0
    assert state.loose_active

    rig.service.cancel_loose()
    rig.service.tick()  # sees the empty platform
    assert rig.weigh_pack().pack_count == 1


def test_a_pack_left_on_the_scale_is_not_counted_after_the_loose_count(rig):
    rig.service.begin_loose()
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.service.cancel_loose()
    rig.service.tick()
    rig.clock.advance(1.1)

    assert rig.service.tick().pack_count == 0


def test_the_count_is_saved_and_opens_the_next_shift(rig, clock):
    rig.service.begin_loose()
    rig.service.save_loose(350, 40)

    assert rig.service.tick().opening_loose is None  # still the shift that counted it

    clock.now += timedelta(hours=1)  # 20:30, the night shift
    opening = rig.service.tick().opening_loose
    assert (opening["packs_g"], opening["pieces_g"]) == (350, 40)


def test_the_opening_balance_goes_with_the_first_box(rig, clock):
    rig.service.save_loose(350, 40)
    clock.now += timedelta(hours=1)
    rig.weigh_packs(10)
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.service.close_carton()

    assert rig.service.tick().opening_loose is None


@pytest.mark.parametrize("packs_g, pieces_g", [(-1, 0), (0, "4"), (True, 0), (2_000_000, 0)])
def test_a_bad_weight_is_refused(rig, packs_g, pieces_g):
    with pytest.raises(ValueError):
        rig.service.save_loose(packs_g, pieces_g)
