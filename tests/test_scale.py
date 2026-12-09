import os
import time

import pytest

from packstation.scale.base import ScaleReading
from packstation.scale.serial_scale import SerialScale
from packstation.scale.simulated import SimulatedScale


class FakeClock:
    def __init__(self):
        self.now = 50.0

    def __call__(self):
        return self.now


def parse_test_line(line: bytes) -> ScaleReading | None:
    """Accept lines like b'W:1250:S' (stable) or b'W:1250:U'."""
    parts = line.strip().split(b":")
    if len(parts) != 3 or parts[0] != b"W" or not parts[1].isdigit():
        return None
    return ScaleReading(int(parts[1]), parts[2] == b"S", time.monotonic())


def wait_for(condition, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.01)
    return condition()


def send_until_read(scale, master_fd, line):
    """Resend until the scale has opened the port and picked the line up."""

    def attempt():
        os.write(master_fd, line)
        time.sleep(0.05)
        return scale.read()

    return wait_for(attempt)


@pytest.fixture
def pty_pair():
    master_fd, slave_fd = os.openpty()
    yield master_fd, os.ttyname(slave_fd)
    os.close(master_fd)
    os.close(slave_fd)


@pytest.fixture
def make_scale(pty_pair):
    scales = []

    def build(**options):
        scale = SerialScale(pty_pair[1], 9600, parse_test_line, **options)
        scales.append(scale)
        return scale

    yield build
    for scale in scales:
        scale.close()


def test_simulated_scale_returns_set_weight():
    scale = SimulatedScale()
    scale.set_weight(1250)
    reading = scale.read()
    assert reading.weight_g == 1250
    assert reading.is_stable is True


def test_disconnect_returns_none():
    scale = SimulatedScale()
    scale.set_weight(500)
    scale.disconnect()
    assert scale.read() is None


def test_serial_scale_returns_none_after_silence(make_scale):
    scale = make_scale()
    time.sleep(0.2)
    assert scale.read() is None


def test_serial_scale_reads_valid_line(make_scale, pty_pair):
    scale = make_scale()
    reading = send_until_read(scale, pty_pair[0], b"W:1250:S\r\n")
    assert reading.weight_g == 1250
    assert reading.is_stable is True


def test_serial_scale_ignores_garbage_lines(make_scale, pty_pair):
    scale = make_scale()
    os.write(pty_pair[0], b"\xff\xfe junk\r\nW:abc:S\r\n")
    time.sleep(0.2)
    assert scale.read() is None
    reading = send_until_read(scale, pty_pair[0], b"W:300:U\r\n")
    assert reading.weight_g == 300
    assert reading.is_stable is False


def test_serial_scale_goes_stale_when_silent(make_scale, pty_pair):
    scale = make_scale(stale_after_seconds=0.3)
    assert send_until_read(scale, pty_pair[0], b"W:100:S\r\n") is not None
    assert wait_for(lambda: scale.read() is None)


def test_serial_scale_with_missing_port_returns_none():
    scale = SerialScale("/dev/does-not-exist", 9600, parse_test_line)
    try:
        time.sleep(0.2)
        assert scale.read() is None
    finally:
        scale.close()


def test_parser_exception_is_treated_as_garbage(pty_pair):
    def exploding_parser(line):
        raise ValueError("bad")

    scale = SerialScale(pty_pair[1], 9600, exploding_parser)
    try:
        os.write(pty_pair[0], b"anything\r\n")
        time.sleep(0.2)
        assert scale.read() is None
    finally:
        scale.close()


def test_default_stale_window_is_shorter_than_the_hold(make_scale, pty_pair):
    clock = FakeClock()
    scale = make_scale(clock=clock)
    assert send_until_read(scale, pty_pair[0], b"W:100:S\r\n") is not None

    clock.now += 0.4
    assert scale.read() is not None
    clock.now += 0.2
    assert scale.read() is None


def test_parser_failures_are_logged_once_per_ten_seconds_with_a_short_line(pty_pair, caplog):
    def exploding_parser(line):
        raise ValueError("bad frame")

    clock = FakeClock()
    scale = SerialScale(pty_pair[1], 9600, exploding_parser, clock=clock)
    warnings = lambda: [r for r in caplog.records if r.levelname == "WARNING"]
    try:
        wait_for(lambda: os.write(pty_pair[0], b"x" * 200 + b"\r\n") and warnings())
        os.write(pty_pair[0], b"second bad line\r\n")
        time.sleep(0.3)
        assert len(warnings()) == 1
        assert "bad frame" in warnings()[0].getMessage()
        assert "x" * 80 in warnings()[0].getMessage()
        assert "x" * 81 not in warnings()[0].getMessage()

        clock.now += 11
        os.write(pty_pair[0], b"third bad line\r\n")
        assert wait_for(lambda: len(warnings()) == 2)
    finally:
        scale.close()


def test_serial_scale_reads_cr_only_lines(make_scale, pty_pair):
    scale = make_scale()
    reading = send_until_read(scale, pty_pair[0], b"W:1250:S\r")
    assert reading.weight_g == 1250


def test_serial_scale_reads_lines_split_across_reads(make_scale, pty_pair):
    scale = make_scale()

    def attempt():
        os.write(pty_pair[0], b"W:7")
        time.sleep(0.03)
        os.write(pty_pair[0], b"50:S\r\n")
        time.sleep(0.05)
        reading = scale.read()
        return reading if reading and reading.weight_g == 750 else None

    assert wait_for(attempt)
