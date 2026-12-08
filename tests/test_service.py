import json
import socket
import tempfile
from pathlib import Path

import pytest

from packstation.config import StationConfig
from packstation.ipc import IpcServer
from packstation.printing.transport import PrinterError, SimulatedPrinter
from packstation.scale.simulated import SimulatedScale
from packstation.service import RuntimeOptions, StationService, StationState
from packstation.store import CartonStore
from packstation.weighing import PackCounter

ITEM_CONFIG = {
    "item": "ITEM-1",
    "item_name": "Masala Peanuts",
    "target_g": 1000,
    "tolerance_g": 20,
    "packs_per_carton": 10,
}


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FailingPrinter(SimulatedPrinter):
    def __init__(self):
        super().__init__()
        self.is_broken = True

    def send(self, data):
        if self.is_broken:
            raise PrinterError("Cannot write to printer device /dev/usb/lp0")
        super().send(data)


class Rig:
    def __init__(self, tmp_path, printer=None, options=None, with_config=True):
        self.clock = FakeClock()
        self.scale = SimulatedScale()
        self.printer = printer or SimulatedPrinter()
        self.store = CartonStore(tmp_path / "station.db", station_code="PS-1")
        if with_config:
            self.store.save_item_config(ITEM_CONFIG)
        self.config = StationConfig("PS-1", "http://erp", "key", "secret", tmp_path / "station.db")
        self.options = options or RuntimeOptions()
        self.service = self.build_service()

    def build_service(self, online_probe=lambda: False):
        service = self.new_service(online_probe)
        service.tick()
        return service

    def new_service(self, online_probe=lambda: False):
        return StationService(
            self.config,
            self.scale,
            self.printer,
            self.store,
            counter_factory=self.make_counter,
            options=self.options,
            online_probe=online_probe,
        )

    def make_counter(self, target_g, tolerance_g, packs_per_carton):
        return PackCounter(
            round(target_g), round(tolerance_g), packs_per_carton, clock=self.clock
        )

    def weigh_pack(self, grams=1000):
        self.scale.set_weight(grams)
        self.service.tick()
        self.clock.advance(1.1)
        state = self.service.tick()
        self.scale.set_weight(0)
        self.service.tick()
        return state

    def weigh_packs(self, count):
        return [self.weigh_pack() for _ in range(count)][-1]


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_ten_in_range_packs_then_close_prints_one_label(rig):
    last = rig.weigh_packs(10)
    assert last.verdict == "accepted"
    assert last.pack_count == 10

    rig.scale.set_weight(1000)
    assert rig.service.tick().verdict == "carton_full"
    carton = rig.service.close_carton()

    assert len(carton.packs) == 10
    assert len(rig.printer.sent) == 1
    label = rig.printer.sent[0].decode("ascii")
    assert carton.code in label
    assert "PACKS: 10" in label
    assert "PARTIAL" not in label
    state = rig.service.tick()
    assert state.is_carton_closed
    assert state.carton_code == carton.code
    assert state.printer_error is None


def test_partial_close_prints_real_count(rig):
    rig.weigh_packs(3)

    with pytest.raises(ValueError):
        rig.service.close_carton()
    carton = rig.service.close_partial()

    label = rig.printer.sent[0].decode("ascii")
    assert carton.is_partial
    assert "PACKS: 3" in label
    assert "PARTIAL" in label


def test_tspl_language_is_selectable(tmp_path):
    rig = Rig(tmp_path, options=RuntimeOptions(label_language="tspl"))
    rig.weigh_packs(1)
    rig.service.close_partial()
    assert b"SIZE" in rig.printer.sent[0]


def test_out_of_range_packs_are_not_logged(rig):
    rig.scale.set_weight(1100)
    rig.service.tick()
    rig.clock.advance(5)
    state = rig.service.tick()

    assert state.verdict == "too_heavy"
    assert state.delta_g == -100
    assert state.pack_count == 0
    assert rig.store.current_open_carton() is None


def test_scale_unavailable_blocks_acceptance(rig):
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.scale.disconnect()
    rig.clock.advance(2)

    state = rig.service.tick()

    assert state.verdict == "scale_unavailable"
    assert state.weight_g is None
    assert state.pack_count == 0
    assert rig.store.current_open_carton() is None


def test_missing_item_config_blocks_acceptance(tmp_path):
    rig = Rig(tmp_path, with_config=False)
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.clock.advance(2)

    state = rig.service.tick()

    assert state.message == "No station configuration yet"
    assert state.pack_count == 0
    assert state.target_g is None
    assert rig.store.current_open_carton() is None


def test_restart_resumes_open_carton(rig):
    rig.weigh_packs(4)
    code = rig.service.tick().carton_code

    restarted = rig.build_service()
    state = restarted.tick()
    assert (state.pack_count, state.carton_code) == (4, code)

    rig.service = restarted
    assert rig.weigh_packs(6).pack_count == 10
    rig.scale.set_weight(1000)
    assert rig.service.tick().verdict == "carton_full"
    assert len(rig.store.current_open_carton().packs) == 10


def test_next_carton_after_resumed_close_holds_a_full_set(rig):
    rig.weigh_packs(4)
    rig.service = rig.build_service()
    rig.service.close_partial()

    rig.weigh_packs(10)
    carton = rig.store.current_open_carton()
    assert len(carton.packs) == 10


def test_pack_left_on_platform_is_not_counted_for_next_carton(rig):
    rig.weigh_packs(10)
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.service.close_carton()

    rig.service.tick()
    rig.clock.advance(5)
    state = rig.service.tick()

    assert state.verdict == "in_range"
    assert state.pack_count == 0


def test_printer_failure_keeps_carton_closed_and_reprintable(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.weigh_packs(10)
    carton = rig.service.close_carton()

    state = rig.service.tick()
    assert state.printer_error is not None
    assert state.is_carton_closed
    assert rig.store.current_open_carton() is None
    assert [closed.code for closed in rig.store.unsynced_cartons()] == [carton.code]

    rig.printer.is_broken = False
    rig.service.reprint_last()

    assert carton.code in rig.printer.sent[0].decode("ascii")
    assert rig.store.last_closed_carton().printed_at is not None
    assert rig.service.tick().printer_error is None


def test_unprinted_carton_can_be_reprinted_after_restart(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.weigh_packs(2)
    carton = rig.service.close_partial()

    restarted = rig.build_service()
    state = restarted.tick()
    assert state.is_carton_closed
    assert state.carton_code == carton.code
    assert state.printer_error == f"Label not printed for {carton.code}"

    rig.printer.is_broken = False
    restarted.reprint_last()

    assert carton.code in rig.printer.sent[0].decode("ascii")
    assert rig.store.last_closed_carton().printed_at is not None
    assert restarted.tick().printer_error is None


def test_printed_carton_reprint_after_restart_is_logged(rig):
    rig.weigh_packs(1)
    rig.service.close_partial()
    restarted = rig.build_service()
    assert restarted.tick().printer_error is None

    restarted.reprint_last()

    assert rig.store.last_closed_carton().reprint_count == 1


def test_packs_are_refused_while_a_label_is_unprinted(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.weigh_packs(1)
    carton = rig.service.close_partial()

    state = rig.weigh_packs(2)

    assert state.pack_count == 0
    assert state.message == f"Print the label for {carton.code} first"
    assert state.printer_error is not None
    assert state.is_carton_closed
    assert state.carton_code == carton.code
    assert rig.store.current_open_carton() is None

    rig.printer.is_broken = False
    rig.service.reprint_last()
    assert rig.service.tick().message is None
    assert rig.weigh_pack().pack_count == 1
    assert rig.service.tick().printer_error is None


def test_restart_in_unprinted_state_still_blocks_packing(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.weigh_packs(1)
    carton = rig.service.close_partial()

    restarted = rig.build_service()
    rig.service = restarted
    state = rig.weigh_packs(1)

    assert state.pack_count == 0
    assert state.message == f"Print the label for {carton.code} first"
    assert state.carton_code == carton.code
    assert rig.store.current_open_carton() is None


def test_oldest_unprinted_carton_is_reprinted_first(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.weigh_packs(1)
    first = rig.service.close_partial()
    second = rig.store.open_carton("ITEM-1", 1000, 20, 10)
    rig.store.add_pack(second.id, 1000)
    rig.store.close_carton(second.id, is_partial=True)
    rig.service = rig.build_service()
    rig.printer.is_broken = False

    assert rig.service.tick().carton_code == first.code
    rig.service.reprint_last()
    assert first.code in rig.printer.sent[0].decode("ascii")
    assert rig.service.tick().printer_error == f"Label not printed for {second.code}"
    assert rig.weigh_packs(1).pack_count == 0

    rig.service.reprint_last()
    assert second.code in rig.printer.sent[1].decode("ascii")
    assert rig.service.tick().printer_error is None
    assert rig.weigh_pack().pack_count == 1


def test_pack_left_on_platform_during_reprint_must_be_removed(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.weigh_packs(1)
    rig.service.close_partial()
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.printer.is_broken = False
    rig.service.reprint_last()

    rig.service.tick()
    rig.clock.advance(5)

    assert rig.service.tick().pack_count == 0


def test_failed_add_pack_rebuilds_counter_from_store(rig, monkeypatch):
    rig.weigh_packs(2)
    original = rig.store.add_pack
    calls = []

    def flaky(*arguments, **keywords):
        calls.append(arguments)
        if len(calls) == 1:
            raise RuntimeError("disk")
        return original(*arguments, **keywords)

    monkeypatch.setattr(rig.store, "add_pack", flaky)
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.clock.advance(1.1)
    failed = rig.service.tick()
    assert failed.message == "Station error: RuntimeError"
    assert failed.verdict == "scale_unavailable"

    rig.scale.set_weight(0)
    rig.service.tick()
    assert rig.weigh_packs(8).pack_count == 10
    rig.scale.set_weight(1000)
    assert rig.service.tick().verdict == "carton_full"
    assert len(rig.store.current_open_carton().packs) == 10


def test_scale_exception_still_yields_a_state(rig):
    rig.weigh_packs(1)

    def broken():
        raise OSError("unplugged")

    rig.scale.read = broken
    state = rig.service.tick()

    assert state.message == "Station error: OSError"
    assert state.verdict == "scale_unavailable"
    assert state.pack_count == 1


def test_pack_on_platform_at_startup_is_not_counted(rig):
    rig.scale.set_weight(1000)
    rig.service = rig.build_service()
    rig.clock.advance(5)
    state = rig.service.tick()

    assert state.verdict == "in_range"
    assert state.pack_count == 0
    rig.scale.set_weight(0)
    rig.service.tick()
    assert rig.weigh_pack().pack_count == 1


def test_is_online_follows_last_sync_attempt(rig):
    attempt = [None]
    service = rig.build_service(online_probe=lambda: attempt[0] is not False)
    assert service.tick().is_online is True
    attempt[0] = False
    assert service.tick().is_online is False
    attempt[0] = True
    assert service.tick().is_online is True


def test_failed_reprint_is_not_logged(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.weigh_packs(1)
    rig.service.close_partial()

    with pytest.raises(PrinterError):
        rig.service.reprint_last()

    assert rig.store.unsynced_cartons()[0].reprint_count == 0


def test_reprint_without_a_closed_carton_is_refused(rig):
    with pytest.raises(ValueError):
        rig.service.reprint_last()


def test_void_discards_open_carton_and_clears_count(rig):
    rig.weigh_packs(3)
    rig.service.void_carton()

    state = rig.service.tick()
    assert state.pack_count == 0
    assert state.carton_code is None
    assert rig.store.current_open_carton() is None
    assert rig.store.unsynced_cartons() == []


def test_state_reports_sync_status_and_item(rig):
    rig.weigh_packs(1)
    rig.service.close_partial()
    state = rig.service.tick()

    assert state.sync_pending == 1
    assert state.item_name == "Masala Peanuts"
    assert (state.target_g, state.tolerance_g) == (1000, 20)
    assert state.packs_per_carton == 10
    assert state.is_online is False


def test_state_json_is_one_line_and_round_trips(rig):
    rig.weigh_packs(2)
    state = rig.service.tick()

    text = state.to_json()

    assert "\n" not in text
    assert list(json.loads(text)) == [
        "verdict", "delta_g", "hold_remaining_ms", "weight_g", "pack_count",
        "packs_per_carton", "carton_code", "item_name", "target_g", "tolerance_g",
        "is_carton_closed", "sync_pending", "sync_failed", "is_online", "printer_error", "message",
    ]
    assert StationState.from_json(text) == state


def test_simulated_weight_command_only_when_enabled(tmp_path):
    locked = Rig(tmp_path)
    reply = locked.service.handle_command({"cmd": "sim_weight", "grams": 1000})
    assert reply["ok"] is False
    assert locked.scale.read() is None

    (tmp_path / "second").mkdir()
    enabled = Rig(tmp_path / "second", options=RuntimeOptions(allow_simulation=True))
    assert enabled.service.handle_command({"cmd": "sim_weight", "grams": 1000}) == {"ok": True}
    assert enabled.scale.read().weight_g == 1000


def test_unknown_and_refused_commands_report_errors(rig):
    assert rig.service.handle_command({"cmd": "explode"})["ok"] is False
    refused = rig.service.handle_command({"cmd": "close_partial"})
    assert refused["ok"] is False
    assert "No open carton" in refused["error"]


class Client:
    def __init__(self, path):
        self.connection = socket.socket(socket.AF_UNIX)
        self.connection.settimeout(2)
        self.connection.connect(str(path))
        self.lines = self.connection.makefile("rw")

    def send(self, request):
        self.lines.write(json.dumps(request) + "\n")
        self.lines.flush()

    def read(self):
        return json.loads(self.lines.readline())

    def read_reply(self):
        while True:
            message = self.read()
            if "ok" in message:
                return message

    def close(self):
        self.lines.close()
        self.connection.close()


@pytest.fixture
def socket_path():
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="ps") as directory:
        yield Path(directory) / "ui.sock"


@pytest.fixture
def served(rig, socket_path):
    server = IpcServer(socket_path, rig.service.handle_command)
    server.start()
    yield rig, server
    server.stop()


def test_ipc_round_trip_state_and_command(served, socket_path):
    rig, server = served
    rig.weigh_packs(2)
    server.publish(rig.service.tick().to_json())

    client = Client(socket_path)
    state = StationState.from_json(json.dumps(client.read()))
    assert state.pack_count == 2

    client.send({"cmd": "close_partial"})
    assert client.read_reply() == {"ok": True}
    assert len(rig.printer.sent) == 1
    client.send({"cmd": "void"})
    reply = client.read_reply()
    assert reply["ok"] is False
    client.close()


def test_dropped_client_never_affects_the_service(served, socket_path):
    rig, server = served
    server.publish(rig.service.tick().to_json())
    client = Client(socket_path)
    client.read()
    client.close()

    rig.weigh_packs(1)
    server.publish(rig.service.tick().to_json())
    other = Client(socket_path)

    assert other.read()["pack_count"] == 1
    other.close()


def test_multiple_clients_receive_pushed_states(served, socket_path):
    rig, server = served
    server.publish(rig.service.tick().to_json())
    first, second = Client(socket_path), Client(socket_path)
    first.read()
    second.read()

    rig.weigh_packs(1)
    server.publish(rig.service.tick().to_json())

    assert first.read()["pack_count"] == 1
    assert second.read()["pack_count"] == 1
    first.close()
    second.close()


def test_malformed_request_gets_an_error_reply(served, socket_path):
    client = Client(socket_path)
    client.lines.write("not json\n")
    client.lines.flush()
    assert client.read_reply()["ok"] is False
    client.close()


def test_stale_socket_file_is_replaced_and_removed_on_stop(rig, socket_path):
    socket_path.write_text("stale")
    server = IpcServer(socket_path, rig.service.handle_command)
    server.start()
    assert socket_path.is_socket()
    server.stop()
    assert not socket_path.exists()


def test_unchanged_state_is_republished_each_second(socket_path):
    now = [0.0]
    server = IpcServer(socket_path, lambda request: {"ok": True}, clock=lambda: now[0])
    server.start()
    try:
        server.publish('{"a": 1}')
        client = Client(socket_path)
        assert client.read() == {"a": 1}
        now[0] = 0.5
        server.publish('{"a": 1}')
        now[0] = 1.5
        server.publish('{"a": 1}')
        server.publish('{"a": 2}')
        assert client.read() == {"a": 1}
        assert client.read() == {"a": 2}
        client.close()
    finally:
        server.stop()


def test_retry_failed_requeues_quarantined_cartons(rig):
    rig.weigh_packs(1)
    carton = rig.service.close_partial()
    rig.store.mark_sync_failed(carton.code, 422, "rejected")
    state = rig.service.tick()
    assert (state.sync_failed, state.sync_pending) == (1, 0)

    assert rig.service.handle_command({"cmd": "retry_failed"}) == {"ok": True, "retried": 1}

    state = rig.service.tick()
    assert (state.sync_failed, state.sync_pending) == (0, 1)
