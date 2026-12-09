"""The Bluetooth (RFCOMM) scale transport against a fake RFCOMM server on a socketpair (Task 12).

The fake streams OPAL lines like the real OPAL004: '0.125\\r\\n' about ten times a second.
"""

import errno
import socket
import threading
import time

import pytest

from packstation.devices import DeviceChoice, scale_status
from packstation.scale.protocols.opal import OpalKgParser
from packstation.scale.serial_scale import BluetoothScale

MAC = "00:25:00:00:F3:A3"


def wait_for(condition, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.01)
    return condition()


class FakeRfcomm:
    """One client socket of the scale: a socketpair end whose connect() is scripted."""

    def __init__(self, server, fail_connect=None):
        self.client, self.peer = socket.socketpair()
        self.server = server
        self.fail_connect = fail_connect
        self.connected_to = None

    def settimeout(self, seconds):
        self.client.settimeout(seconds)

    def connect(self, address):
        if self.fail_connect is not None:
            raise self.fail_connect
        self.connected_to = address
        self.server.attach(self)

    def recv(self, size):
        return self.client.recv(size)

    def close(self):
        self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


class FakeScaleServer:
    """Hands out sockets; connect failures can be queued; streams lines to the attached one."""

    def __init__(self, lead_in=b"25\r\n"):
        self.failures: list[OSError] = []
        self.sockets: list[FakeRfcomm] = []
        self.current: FakeRfcomm | None = None
        self.attached = threading.Event()
        self.lead_in = lead_in  # the scale streams on: a connection starts in mid-line

    def factory(self):
        failure = self.failures.pop(0) if self.failures else None
        sock = FakeRfcomm(self, failure)
        self.sockets.append(sock)
        return sock

    def attach(self, sock):
        self.current = sock
        if self.lead_in:
            sock.peer.sendall(self.lead_in)
        self.attached.set()

    def send(self, data: bytes):
        self.current.peer.sendall(data)

    def stream(self, line: bytes, seconds: float, hz: float = 10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                self.send(line)
            except OSError:
                return
            time.sleep(1 / hz)

    def drop(self):
        """The link goes away (scale switched off, out of range)."""
        self.attached.clear()
        self.current.peer.close()

    def connections(self):
        return [sock for sock in self.sockets if sock.connected_to is not None]


class FakeRelease:
    def __init__(self):
        self.calls = []

    def __call__(self, address):
        self.calls.append(address)


@pytest.fixture
def server():
    return FakeScaleServer()


@pytest.fixture
def make_scale(server):
    scales = []

    def build(**options):
        options.setdefault("release_link", FakeRelease())
        options.setdefault("retry_delays", (0.01, 0.02, 0.04))
        scale = BluetoothScale(MAC, OpalKgParser(), socket_factory=server.factory, **options)
        scales.append(scale)
        return scale

    yield build
    for scale in scales:
        scale.close()


def reading_of(scale, grams):
    return wait_for(lambda: (r := scale.read()) is not None and r.weight_g == grams)


def test_it_reads_the_opal_stream_on_channel_one(server, make_scale):
    scale = make_scale()
    assert server.attached.wait(2)
    server.send(b"0.125\r\n0.125\r\n")

    assert reading_of(scale, 125)
    assert server.current.connected_to == (MAC, 1)
    assert scale.link_state == "connected"
    assert scale.last_error is None


def test_lines_split_across_reads_and_lf_only_lines_are_joined(server, make_scale):
    scale = make_scale()
    assert server.attached.wait(2)
    for chunk in (b"0.", b"12", b"5\r", b"\n0.13", b"0\n", b"4.5"):
        server.send(chunk)
        time.sleep(0.02)

    assert reading_of(scale, 130)
    server.send(b"00\r\n")
    assert reading_of(scale, 4500)


def test_idle_noise_reads_as_a_few_grams(server, make_scale):
    scale = make_scale()
    assert server.attached.wait(2)
    server.send(b"0.000\r\n0.005\r\n0.000\r\n")

    assert reading_of(scale, 0)


def test_garbage_is_skipped_logged_once_and_shown_as_an_error_when_nothing_else_arrives(
    server, make_scale, caplog
):
    scale = make_scale(stale_after_seconds=0.3)
    assert server.attached.wait(2)
    server.send(b"0.125\r\n")
    assert reading_of(scale, 125)

    for _ in range(5):
        server.send(b"\xff\xfeERR\r\n")
        time.sleep(0.1)

    assert wait_for(lambda: scale.read() is None)
    assert scale.link_state == "error"
    assert "not understood" in scale.last_error
    warnings = [record for record in caplog.records if "not understood" in record.getMessage()]
    assert len(warnings) == 1
    status = scale_status(DeviceChoice("bluetooth", MAC), None, scale.last_error,
                          link_state=scale.link_state)
    assert status["state"] == "error"

    server.send(b"0.130\r\n")
    assert reading_of(scale, 130)
    assert scale.link_state == "connected"


def test_ebusy_releases_the_link_through_bluetoothctl_and_retries(server, make_scale):
    server.failures = [OSError(errno.EBUSY, "Device or resource busy")]
    release = FakeRelease()
    scale = make_scale(release_link=release)

    assert server.attached.wait(2)
    server.send(b"0.125\r\n")
    assert reading_of(scale, 125)
    assert release.calls == [MAC]


def test_a_stuck_link_keeps_retrying_with_backoff_and_says_so(server, make_scale):
    server.failures = [OSError(errno.EBUSY, "Device or resource busy")] * 4
    release = FakeRelease()
    scale = make_scale(release_link=release, retry_delays=(0.05, 0.1, 0.2))

    assert wait_for(lambda: len(release.calls) >= 2)
    assert scale.link_state == "error"
    assert "busy" in scale.last_error.lower()
    assert "power off" in scale.last_error
    assert server.attached.wait(3)
    server.send(b"0.125\r\n")
    assert reading_of(scale, 125)


def test_a_scale_that_is_off_or_out_of_range_is_not_found(server, make_scale):
    server.failures = [OSError(errno.EHOSTDOWN, "Host is down")] * 50
    release = FakeRelease()
    scale = make_scale(release_link=release)

    assert wait_for(lambda: scale.link_state == "not_found")
    assert "Host is down" in scale.last_error
    assert release.calls == []
    status = scale_status(DeviceChoice("bluetooth", MAC), None, scale.last_error,
                          link_state=scale.link_state)
    assert status["state"] == "not_found"
    assert "switched on" in status["reason"]


def test_a_dropped_link_is_detected_and_reconnected(server, make_scale):
    scale = make_scale(stale_after_seconds=0.3)
    assert server.attached.wait(2)
    server.send(b"0.125\r\n")
    assert reading_of(scale, 125)

    server.drop()

    assert wait_for(lambda: scale.read() is None)
    assert server.attached.wait(3)
    assert len(server.connections()) == 2
    server.send(b"0.130\r\n")
    assert reading_of(scale, 130)


def test_a_silent_link_is_closed_and_reconnected(server, make_scale):
    scale = make_scale(stale_after_seconds=0.3, silence_reconnect_s=0.4)
    assert server.attached.wait(2)
    server.send(b"0.125\r\n")
    assert reading_of(scale, 125)
    server.attached.clear()

    assert server.attached.wait(3)  # nothing more was sent: the scale reconnects by itself
    assert len(server.connections()) == 2
    assert scale.read() is None
    server.send(b"0.125\r\n")
    assert reading_of(scale, 125)


def test_while_connecting_it_is_searching(server, make_scale):
    scale = make_scale()
    assert server.attached.wait(2)

    assert scale.link_state == "searching"
    status = scale_status(DeviceChoice("bluetooth", MAC), None, scale.last_error,
                          link_state=scale.link_state)
    assert status["state"] == "searching"


def test_a_ten_hz_stream_never_goes_stale_with_the_default_window(server, make_scale):
    scale = make_scale()
    assert server.attached.wait(2)
    streamer = threading.Thread(target=server.stream, args=(b"0.125\r\n", 2.0))
    streamer.start()
    assert reading_of(scale, 125)
    gaps = 0
    end = time.monotonic() + 1.5
    while time.monotonic() < end:
        gaps += scale.read() is None
        time.sleep(0.02)
    streamer.join()

    assert gaps == 0


def test_close_stops_reconnecting(server, make_scale):
    server.failures = [OSError(errno.EHOSTDOWN, "Host is down")] * 1000
    scale = make_scale()
    assert wait_for(lambda: len(server.sockets) >= 2)

    scale.close()
    count = len(server.sockets)
    time.sleep(0.2)

    assert len(server.sockets) == count


class Recording(OpalKgParser):
    def __init__(self):
        super().__init__()
        self.grams = []

    def __call__(self, line):
        reading = super().__call__(line)
        if reading is not None:
            self.grams.append(reading.weight_g)
        return reading


def test_the_first_line_after_connecting_is_dropped_as_it_may_be_cut_short(server):
    server.lead_in = b""
    parser = Recording()
    scale = BluetoothScale(MAC, parser, socket_factory=server.factory, release_link=FakeRelease(),
                           retry_delays=(0.01,))
    try:
        assert server.attached.wait(2)
        server.send(b"0.525\r\n4.500\r\n")  # '0.525' may be the tail of '10.525'

        assert reading_of(scale, 4500)
        assert 525 not in parser.grams
    finally:
        scale.close()


def test_a_partial_lead_in_is_neither_read_nor_reported_as_garbage(server, make_scale, caplog):
    scale = make_scale()
    assert server.attached.wait(2)
    server.send(b"0.125\r\n")

    assert reading_of(scale, 125)
    assert "not understood" not in caplog.text
    assert scale.link_state == "connected"


def test_cr_only_line_endings_are_read(server, make_scale):
    scale = make_scale()
    assert server.attached.wait(2)
    server.send(b"0.125\r0.130\r4.500\r")

    assert reading_of(scale, 4500)
