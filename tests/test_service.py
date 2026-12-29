import json
import socket
import tempfile
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from rig import ITEM_CONFIG, FailingPrinter, Rig

from packstation.ipc import IpcServer
from packstation.printing.transport import PrinterError, SimulatedPrinter
from packstation.service import RuntimeOptions, StationState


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
            "can_reprint", "is_label_unprinted", "pack_weights_g", "total_weight_g",
        "config_age_s", "offline_since", "offline_s", "allow_left",
        "allow_weight_g", "roll_batch",
        "reprints_left", "loose_active",
        "opening_loose", "job_card", "remove_pack",
        "items_per_pack", "qty", "items", "active_item", "item_switch_blocked",
        "item_notice", "devices", "label_job", "reduce_motion", "login_required", "operator",
        "locked", "operators", "lockouts", "login_message", "carton_operator", "pairing",
        "hold_total_ms", "box",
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


def test_unstable_scale_never_completes_a_hold_and_is_not_a_scale_fault(rig):
    rig.scale.set_weight(1000, is_stable=False)
    first = rig.service.tick()
    rig.clock.advance(5)
    state = rig.service.tick()

    assert (state.verdict, state.weight_g, state.pack_count) == ("in_range", 1000, 0)
    assert state.hold_remaining_ms == 1000
    assert first.verdict == "in_range"
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.clock.advance(1.1)
    assert rig.service.tick().verdict == "accepted"


def test_label_names_the_item_the_carton_was_opened_with(rig):
    rig.weigh_packs(2)
    rig.store.save_item_config({**ITEM_CONFIG, "item": "ITEM-2", "item_name": "Plain Rice"})

    carton = rig.service.close_partial()
    rig.service.reprint_last()

    assert carton.item == "ITEM-1"
    assert all(b"Masala Peanuts" in label and b"Plain Rice" not in label
               for label in rig.printer.sent)
    assert len(rig.printer.sent) == 2


def test_label_of_a_carton_without_a_name_snapshot_uses_its_item_code(rig):
    carton = rig.store.open_carton("OLD-ITEM", 1000, 20, 1)
    rig.store.add_pack(carton.id, 1000)
    rig.store.close_carton(carton.id, is_partial=False)
    service = rig.new_service()
    service.tick()

    service.reprint_last()

    assert b"OLD-ITEM" in rig.printer.sent[-1]


def populate_unsynced(store, count):
    """Queue closed, printed, unsynced cartons with ten packs each, bypassing the store API."""
    import sqlite3

    path = store._connection.execute("PRAGMA database_list").fetchone()[2]
    connection = sqlite3.connect(path)
    for number in range(count):
        carton_id = connection.execute(
            "INSERT INTO cartons (code, item, target_g, tolerance_g, packs_per_carton, status,"
            " opened_at, closed_at, printed_at) VALUES (?, 'I', 1000, 20, 10, 'closed', 'now',"
            " 'now', 'now')", (f"BULK-{number}",)).lastrowid
        connection.executemany(
            "INSERT INTO packs (carton_id, weight_g, weighed_at) VALUES (?, 1000, 'now')",
            [(carton_id,)] * 10)
    connection.commit()
    connection.close()


def test_the_tick_never_loads_whole_cartons_for_the_sync_counts(rig, monkeypatch):
    def forbidden(*_arguments):
        raise AssertionError("the tick must count, not load")

    monkeypatch.setattr(rig.store, "unsynced_cartons", forbidden)
    monkeypatch.setattr(rig.store, "failed_cartons", forbidden)

    state = rig.service.tick()
    assert (state.sync_pending, state.message) == (0, None)


def test_tick_time_does_not_grow_with_the_offline_backlog(rig):
    import time

    def tick_seconds():
        started = time.perf_counter()
        for _ in range(5):
            rig.service.tick()
        return (time.perf_counter() - started) / 5

    small = tick_seconds()
    populate_unsynced(rig.store, 2000)
    assert rig.service.tick().sync_pending == 2000

    assert tick_seconds() < max(5 * small, 0.02)


@pytest.fixture
def india_time(monkeypatch):
    import time

    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_label_prints_the_closed_time_in_local_time(tmp_path, india_time):
    from datetime import UTC, datetime

    closed_at_utc = datetime(2026, 12, 8, 20, 0, tzinfo=UTC)
    rig = Rig(tmp_path, store_clock=lambda: closed_at_utc)
    rig.weigh_packs(1)

    rig.service.close_partial()

    assert "CLOSED 2026-12-09 01:30" in rig.printer.sent[0].decode("ascii")


class BlockingPrinter(SimulatedPrinter):
    """Holds every write until released, like a hung /dev/usb/lp0."""

    def __init__(self):
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()

    def send(self, data):
        self.started.set()
        self.release.wait(10)
        super().send(data)


def close_on_a_thread(rig):
    outcome = {}

    def run():
        outcome["carton"] = rig.service.close_partial()

    thread = threading.Thread(target=run)
    thread.start()
    return thread, outcome


def test_a_hung_printer_does_not_freeze_the_tick_or_the_commands(tmp_path):
    printer = BlockingPrinter()
    rig = Rig(tmp_path, printer=printer)
    rig.weigh_packs(2)
    thread, outcome = close_on_a_thread(rig)
    assert printer.started.wait(5)

    started = time.monotonic()
    state = rig.service.tick()
    reply = rig.service.handle_command({"cmd": "reprint"})
    assert time.monotonic() - started < 1

    assert state.is_carton_closed
    assert state.printer_error is None
    assert state.message.startswith("Printing the label")
    assert reply == {"ok": False, "error": "Printer is busy"}
    printer.release.set()
    thread.join(5)
    assert outcome["carton"].printed_at is not None
    assert rig.service.tick().message is None


def test_no_pack_is_accepted_while_the_label_is_being_printed(tmp_path):
    printer = BlockingPrinter()
    rig = Rig(tmp_path, printer=printer)
    rig.weigh_packs(2)
    thread, _outcome = close_on_a_thread(rig)
    assert printer.started.wait(5)

    rig.scale.set_weight(0)
    rig.service.tick()
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.clock.advance(1.1)
    state = rig.service.tick()

    assert state.pack_count == 0
    printer.release.set()
    thread.join(5)
    assert rig.store.current_open_carton() is None


def test_skipping_a_label_unblocks_packing_and_records_the_reason(tmp_path):
    printer = FailingPrinter()
    rig = Rig(tmp_path, printer=printer)
    rig.weigh_packs(2)
    carton = rig.service.close_partial()
    blocked = rig.service.tick()
    assert blocked.is_label_unprinted

    reply = rig.service.handle_command(
        {"cmd": "skip_label", "reason": "Printer broken, labelled by hand"}
    )

    assert reply == {"ok": True}
    assert rig.printer.sent == []
    after = rig.service.tick()
    assert not after.is_label_unprinted
    assert after.printer_error is None
    stored = rig.store.last_closed_carton()
    assert stored.code == carton.code
    assert stored.label_skipped_reason == "Printer broken, labelled by hand"
    assert rig.weigh_pack().pack_count == 1


def test_skipping_needs_a_reason_and_an_unprinted_label(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.weigh_packs(2)
    assert rig.service.handle_command({"cmd": "skip_label", "reason": "x"})["ok"] is False
    rig.service.close_partial()

    for request in ({"cmd": "skip_label"}, {"cmd": "skip_label", "reason": "  "}):
        assert rig.service.handle_command(request)["ok"] is False
    assert rig.service.tick().is_label_unprinted


def test_a_failed_reprint_of_a_printed_carton_cannot_be_skipped(rig):
    rig.weigh_packs(2)
    rig.service.close_partial()
    rig.printer = rig.service._printer = FailingPrinter()
    assert rig.service.handle_command({"cmd": "reprint"})["ok"] is False

    state = rig.service.tick()

    assert state.printer_error and not state.is_label_unprinted
    reply = rig.service.handle_command({"cmd": "skip_label", "reason": "x"})
    assert reply["ok"] is False


def test_state_lists_accepted_pack_weights_and_total(rig):
    for grams in (1005, 990, 1012):
        rig.weigh_pack(grams)

    state = rig.service.tick()
    assert state.pack_weights_g == [1005, 990, 1012]
    assert state.total_weight_g == 3007

    restarted = rig.build_service().tick()
    assert restarted.pack_weights_g == [1005, 990, 1012]
    assert restarted.total_weight_g == 3007


def test_closed_carton_keeps_its_packs_on_the_closed_screen_only(rig):
    rig.weigh_packs(2)
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.service.close_partial()

    closed = rig.service.tick()
    assert closed.is_carton_closed
    assert closed.pack_weights_g == [1000, 1000]
    assert closed.total_weight_g == 2000
    rig.scale.set_weight(0)
    moved_on = rig.service.tick()
    assert not moved_on.is_carton_closed
    assert (moved_on.pack_weights_g, moved_on.total_weight_g) == ([], 0)


class FakeWorker:
    def __init__(self, store, succeeds=True):
        self.store = store
        self.succeeds = succeeds
        self.pulls = 0

    def pull_config_now(self):
        self.pulls += 1
        if self.succeeds:
            self.store.mark_config_pulled()
        return self.succeeds


class WallClock:
    def __init__(self):
        self.now = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


def test_refresh_config_command_pulls_now(tmp_path):
    wall = WallClock()
    rig = Rig(tmp_path, store_clock=wall)
    worker = FakeWorker(rig.store)
    rig.service = rig.build_service(config_refresher=worker.pull_config_now, wall_clock=wall)
    assert rig.service.tick().config_age_s is None
    rig.store.mark_config_pulled()
    wall.advance(600)
    assert rig.service.tick().config_age_s == 600

    reply = rig.service.handle_command({"cmd": "refresh_config"})

    assert reply == {"ok": True, "refreshed": True}
    assert worker.pulls == 1
    assert rig.service.tick().config_age_s == 0


def test_failed_refresh_keeps_the_cached_config_and_its_age(tmp_path):
    wall = WallClock()
    rig = Rig(tmp_path, store_clock=wall)
    rig.store.mark_config_pulled()
    worker = FakeWorker(rig.store, succeeds=False)
    rig.service = rig.build_service(config_refresher=worker.pull_config_now, wall_clock=wall)
    wall.advance(125)

    assert rig.service.handle_command({"cmd": "refresh_config"}) == {"ok": True, "refreshed": False}
    state = rig.service.tick()
    assert state.config_age_s == 125
    assert state.item_name == "Masala Peanuts"


def test_refresh_without_a_sync_worker_reports_not_refreshed(rig):
    assert rig.service.handle_command({"cmd": "refresh_config"}) == {
        "ok": True, "refreshed": False
    }


def test_refresh_that_raises_still_replies_and_weighing_goes_on(tmp_path):
    def broken():
        raise RuntimeError("boom")

    rig = Rig(tmp_path)
    rig.service = rig.build_service(config_refresher=broken)

    assert rig.service.handle_command({"cmd": "refresh_config"}) == {
        "ok": True, "refreshed": False
    }
    assert rig.weigh_pack().verdict == "accepted"


def test_state_json_without_new_fields_still_loads():
    old = {
        "verdict": "empty", "delta_g": 0, "hold_remaining_ms": 0, "weight_g": 0,
        "pack_count": 0, "packs_per_carton": 10, "carton_code": None, "item_name": "X",
        "target_g": 1000.0, "tolerance_g": 20.0, "is_carton_closed": False,
        "sync_pending": 0, "sync_failed": 0, "is_online": True, "printer_error": None,
        "message": None,
    }

    state = StationState.from_json(json.dumps(old))

    assert state.pack_weights_g == []
    assert state.total_weight_g == 0
    assert state.config_age_s is None
    assert state.can_reprint is False


def test_a_slow_refresh_never_delays_a_carton_command(tmp_path, socket_path):
    release = threading.Event()

    def slow_erp():
        release.wait(5)
        return False

    rig = Rig(tmp_path)
    rig.service = rig.build_service(config_refresher=slow_erp)
    rig.weigh_packs(2)
    server = IpcServer(socket_path, rig.service.handle_command)
    server.start()
    client = Client(socket_path)
    try:
        client.send({"cmd": "refresh_config"})
        client.send({"cmd": "close_partial"})
        assert client.read_reply() == {"ok": True}
        assert len(rig.printer.sent) == 1
        release.set()
        assert client.read_reply() == {"ok": True, "refreshed": False}
    finally:
        release.set()
        client.close()
        server.stop()


def test_a_full_carton_label_shows_1000_pieces_by_weight_check(tmp_path):
    rig = Rig(tmp_path)
    rig.store.save_item_config({**ITEM_CONFIG, "items_per_pack": 100})
    rig.weigh_packs(10)

    carton = rig.service.close_carton()

    label = rig.printer.sent[0].decode("ascii")
    assert carton.qty == 1000
    assert "QTY: 1000 pcs" in label and "by weight check" in label


def test_a_partial_carton_of_three_packs_prints_300_and_partial(tmp_path):
    rig = Rig(tmp_path)
    rig.store.save_item_config({**ITEM_CONFIG, "items_per_pack": 100})
    rig.weigh_packs(3)

    carton = rig.service.close_partial()

    label = rig.printer.sent[0].decode("ascii")
    assert carton.qty == 300
    assert "QTY: 300 pcs" in label and "PARTIAL" in label


def test_the_carton_keeps_the_items_per_pack_it_opened_with(tmp_path):
    rig = Rig(tmp_path)
    rig.store.save_item_config({**ITEM_CONFIG, "items_per_pack": 100})
    rig.weigh_packs(2)
    rig.store.save_item_config({**ITEM_CONFIG, "items_per_pack": 50})

    state = rig.weigh_pack()
    assert (state.items_per_pack, state.qty) == (100, 300)
    carton = rig.service.close_partial()
    assert carton.qty == 300
    assert "QTY: 300 pcs" in rig.printer.sent[0].decode("ascii")
    reopened = rig.service.tick()
    assert (reopened.items_per_pack, reopened.qty) == (100, 300)


def test_state_without_a_carton_shows_the_configured_items_per_pack(tmp_path):
    rig = Rig(tmp_path)
    rig.store.save_item_config({**ITEM_CONFIG, "items_per_pack": 24})

    state = rig.service.tick()

    assert (state.items_per_pack, state.qty) == (24, 0)


def test_the_label_follows_the_configured_size(tmp_path):
    from dataclasses import replace

    rig = Rig(tmp_path)
    rig.config = replace(rig.config, label_width_mm=60, label_height_mm=40)
    rig.service = rig.build_service()
    rig.weigh_packs(1)
    rig.service.close_partial()

    label = rig.printer.sent[0].decode("ascii")
    assert "^PW480" in label and "^LL320" in label


def test_the_default_label_is_100_by_75_mm(rig):
    rig.weigh_packs(1)
    rig.service.close_partial()

    assert "^PW800^LL600" in rig.printer.sent[0].decode("ascii")


def test_the_socket_and_its_directory_are_private(rig, tmp_path):
    import os
    import stat

    directory = Path(tempfile.mkdtemp(dir="/tmp", prefix="ps"))
    socket_path = directory / "run" / "ui.sock"
    old = os.umask(0o002)  # a lax umask must not leak into the socket's mode
    try:
        server = IpcServer(socket_path, rig.service.handle_command)
        server.start()
        try:
            assert stat.S_IMODE(socket_path.stat().st_mode) == 0o600
            assert stat.S_IMODE(socket_path.parent.stat().st_mode) == 0o700
        finally:
            server.stop()
    finally:
        os.umask(old)
        import shutil

        shutil.rmtree(directory)


@pytest.mark.parametrize("tolerance", [0, 1000, 1500])
def test_cached_settings_with_an_unusable_tolerance_are_refused_with_a_clear_message(
    tmp_path, caplog, tolerance
):
    rig = Rig(tmp_path, with_config=False)
    rig.store.save_item_config({**ITEM_CONFIG, "tolerance_g": tolerance})
    rig.service = rig.build_service()

    state = rig.weigh_pack(1000)

    assert state.pack_count == 0
    assert rig.store.current_open_carton() is None
    assert "tolerance" in state.message.lower()
    assert "ERPNext" in state.message
    assert "tolerance_grams" in caplog.text


def test_offline_state_says_since_when_and_for_how_long(rig):
    online = [True]
    service = rig.build_service(online_probe=lambda: online[0])
    rig.store.mark_online()
    state = service.tick()
    assert (state.offline_since, state.offline_s) == (None, None)

    online[0] = False
    state = service.tick()
    assert state.offline_since == rig.store.last_online_at().astimezone().strftime("%H:%M")
    assert 0 <= state.offline_s < 60


def test_offline_before_any_contact_has_no_time(rig):
    state = rig.build_service(online_probe=lambda: False).tick()
    assert (state.offline_since, state.offline_s) == (None, None)
