import gc
import os
import time

import pytest
from rig import ITEM_CONFIG
from test_scale import FakeClock, parse_test_line, wait_for

from packstation.config import StationConfig
from packstation.printing.transport import SimulatedPrinter
from packstation.scale.serial_scale import SerialScale
from packstation.service import StationService
from packstation.store import CartonStore
from packstation.weighing import PackCounter


class Rig:
    """The real service reading a real serial scale on a pseudo-terminal, on one fake clock."""

    def __init__(self, tmp_path, pty_pair):
        self.clock = FakeClock()
        self.master_fd = pty_pair[0]
        self.scale = SerialScale(pty_pair[1], 9600, parse_test_line, clock=self.clock)
        store = CartonStore(tmp_path / "station.db", station_code="PS-1")
        store.save_item_config(ITEM_CONFIG)
        config = StationConfig("PS-1", "http://erp", "k", "s", tmp_path / "station.db",
                               login_required=False)
        self.service = StationService(
            config, self.scale, SimulatedPrinter(), store,
            counter_factory=lambda target, tolerance, packs, hold_ms: PackCounter(
                round(target), round(tolerance), packs, hold_ms=hold_ms, clock=self.clock
            ),
        )

    def deliver(self, grams):
        """Send a stable line and wait until the scale has taken it."""

        def attempt():
            os.write(self.master_fd, f"W:{grams}:S\r\n".encode())
            time.sleep(0.05)
            reading = self.scale.read()
            return reading is not None and reading.weight_g == grams

        assert wait_for(attempt)


@pytest.fixture
def rig(tmp_path):
    # pyserial waits with select(), which refuses handles above 1023: close what earlier tests
    # left open before taking new ones.
    gc.collect()
    master_fd, slave_fd = os.openpty()
    station = Rig(tmp_path, (master_fd, os.ttyname(slave_fd)))
    yield station
    station.scale.close()
    os.close(master_fd)
    os.close(slave_fd)


def test_a_silent_scale_never_completes_a_hold(rig):
    rig.deliver(0)
    rig.service.tick()
    rig.deliver(1000)
    assert rig.service.tick().verdict == "in_range"

    for _ in range(4):
        rig.clock.now += 0.4
        state = rig.service.tick()

    assert state.verdict == "scale_unavailable"
    assert state.pack_count == 0


def test_a_live_stable_scale_completes_the_hold(rig):
    rig.deliver(0)
    rig.service.tick()
    rig.deliver(1000)
    rig.service.tick()
    for grams in (1001, 1000, 1001):
        rig.clock.now += 0.4
        rig.deliver(grams)
        state = rig.service.tick()

    assert state.verdict == "accepted"
    assert state.pack_count == 1
