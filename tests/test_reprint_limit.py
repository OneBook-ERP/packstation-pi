"""A station may reprint a label only so many times in one shift."""

from datetime import datetime, timedelta

import pytest
from rig import Rig

from packstation.shifts import shift_start

SHIFTS = [["9:00:00", "20:00:00"], ["20:00:00", "9:00:00"]]


def local(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute).astimezone()


@pytest.mark.parametrize("now, start", [
    (local(29, 9), local(29, 9)),
    (local(29, 19, 59), local(29, 9)),
    (local(29, 20), local(29, 20)),
    (local(30, 3), local(29, 20)),
    (local(30, 8, 59), local(29, 20)),
])
def test_the_day_and_night_shifts_start_where_the_clock_says(now, start):
    assert shift_start(now, SHIFTS) == start


def test_without_shifts_the_day_is_the_shift():
    assert shift_start(local(29, 14, 5), []) == local(29, 0)


class Clock:
    def __init__(self):
        self.now = local(29, 14)

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def rig(tmp_path, clock):
    rig = Rig(tmp_path, store_clock=clock)
    rig.store.save_limits({"reprint_limit_per_shift": 2, "shifts": SHIFTS})
    rig.service = rig.build_service(wall_clock=clock)
    rig.weigh_packs(10)
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.service.close_carton()
    return rig


def test_the_first_print_is_not_a_reprint(rig):
    assert rig.service.tick().reprints_left == 2


def test_the_limit_stops_further_reprints(rig):
    rig.service.reprint_last()
    assert rig.service.tick().reprints_left == 1
    rig.service.reprint_last()

    assert rig.service.tick().reprints_left == 0
    with pytest.raises(ValueError, match="Reprint limit reached: 2 per shift"):
        rig.service.reprint_last()
    assert len(rig.printer.sent) == 3


def test_the_next_shift_starts_afresh(rig, clock):
    rig.service.reprint_last()
    rig.service.reprint_last()
    clock.now += timedelta(hours=6)  # 20:00, the night shift

    assert rig.service.tick().reprints_left == 2
    rig.service.reprint_last()


def test_without_a_limit_nothing_is_counted(tmp_path):
    assert Rig(tmp_path).service.tick().reprints_left is None
