import json
import socket
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from packstation.config import StationConfig
from packstation.ipc import IpcServer
from packstation.printing.transport import PrinterError, SimulatedPrinter
from packstation.scale.simulated import SimulatedScale
from packstation.service import RuntimeOptions, StationService, StationState
from packstation.store import CartonStore
from packstation.sync import SyncWorker
from packstation.weighing import BoxWeigher, PackCounter

CONFIG_REPLY = {
    "station_code": "S01",
    "item": "RICE-4500",
    "item_name": "Basmati 4.5 kg",
    "target_weight_grams": 4500,
    "tolerance_grams": 100,
    "packs_per_carton": 10,
    "pack_hold_seconds": 1,
}


class StubErp:
    """Speaks the receive_carton and get_station_config contract on a local port."""

    def __init__(self, port: int = 0):
        self.cartons: dict[str, dict] = {}
        self.posts: list[str] = []
        self.config = CONFIG_REPLY
        self.operators = None  # the get_station_operators reply, when the ERP app has it
        self._port = port
        self._server = None
        self.start()

    def start(self) -> None:
        self._server = ThreadingHTTPServer(("127.0.0.1", self._port), self._handler())
        self._port = self._server.server_port
        threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        ).start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def _handler(self):
        erp = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self._reply({"message": erp.config})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path.endswith("get_station_operators"):
                    return self._reply({"message": erp.operators})  # None: no operators yet
                carton = body["carton"]
                code = carton["carton_code"]
                erp.posts.append(code)
                created = code not in erp.cartons
                erp.cartons.setdefault(code, carton)
                self._reply({"message": {"carton_code": code, "created": created}})

            def _reply(self, payload):
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        return Handler


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class SwitchablePrinter(SimulatedPrinter):
    def __init__(self):
        super().__init__()
        self.is_broken = False

    def send(self, data):
        if self.is_broken:
            raise PrinterError("Cannot write to printer device")
        super().send(data)


class Station:
    """The real service, store, sync worker and socket server wired to a stub ERP."""

    def __init__(self, directory: Path, erp: StubErp, login: bool = False,
                 station_code: str = "S01"):
        self.station_code = station_code
        self.clock = FakeClock()
        self.scale = SimulatedScale()
        self.printer = SwitchablePrinter()
        self.directory = directory
        self.config = StationConfig(station_code, erp.url, "demo", "demo", directory / "station.db",
                                    login_required=login)
        self.socket_path = directory / "ui.sock"
        self.start_service()

    def start_service(self) -> None:
        """Reopen the database file and build a fresh service, as after a process restart."""
        self.store = CartonStore(self.config.db_path, station_code=self.station_code)
        self.worker = SyncWorker(self.store, self.config)
        self.service = StationService(
            self.config,
            self.scale,
            self.printer,
            self.store,
            counter_factory=lambda target, tolerance, packs, hold_ms: PackCounter(
                round(target), round(tolerance), packs, hold_ms=hold_ms, clock=self.clock
            ),
            box_factory=lambda expected, tolerance, hold_ms: BoxWeigher(
                expected, tolerance, hold_ms, clock=self.clock
            ),
            options=RuntimeOptions(allow_simulation=True),
            online_probe=lambda: self.worker.last_attempt_succeeded is not False,
        )
        self.server = IpcServer(self.socket_path, self.service.handle_command)
        self.server.start()
        self.connection = socket.socket(socket.AF_UNIX)
        self.connection.settimeout(2)
        self.connection.connect(str(self.socket_path))
        self.reader = self.connection.makefile("rb")

    def stop_service(self) -> None:
        self.reader.close()
        self.connection.close()
        self.server.stop()

    def command(self, **request) -> dict:
        """Send one command over the socket and return its reply, skipping pushed states."""
        self.connection.sendall(json.dumps(request).encode() + b"\n")
        while True:
            message = json.loads(self.reader.readline())
            if "ok" in message:
                return message

    def weigh_pack(self, grams: int = 4500) -> StationState:
        self.command(cmd="sim_weight", grams=grams)
        self.service.tick()
        self.clock.now += 1.1
        state = self.service.tick()
        self.command(cmd="sim_weight", grams=0)
        self.service.tick()
        return state

    def weigh_packs(self, count: int) -> StationState:
        return [self.weigh_pack() for _ in range(count)][-1]


@pytest.fixture
def erp():
    stub = StubErp()
    yield stub
    stub.stop()


@pytest.fixture
def station(erp):
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="e2e") as directory:
        rig = Station(Path(directory), erp)
        assert rig.worker.pull_config() is not None
        rig.service.tick()
        yield rig
        rig.stop_service()


def test_ten_packs_close_print_and_sync_one_carton(station, erp):
    state = station.weigh_packs(10)
    assert (state.pack_count, state.item_name) == (10, "Basmati 4.5 kg")
    assert station.command(cmd="close_carton") == {"ok": True}

    assert len(station.printer.sent) == 1
    assert station.worker.push_pending() == 1
    [carton] = erp.cartons.values()
    assert carton["pack_count"] == 10
    assert carton["total_weight_grams"] == 45000
    assert [pack["sequence"] for pack in carton["packs"]] == list(range(1, 11))
    assert station.service.tick().sync_pending == 0


def test_offline_carton_arrives_exactly_once_after_the_network_returns(station, erp):
    station.weigh_packs(10)
    station.command(cmd="close_carton")
    station.worker.push_pending()
    erp.stop()

    station.weigh_packs(10)
    station.command(cmd="close_carton")
    assert len(station.printer.sent) == 2
    assert station.worker.push_pending() == 0
    state = station.service.tick()
    assert (state.sync_pending, state.is_online) == (1, False)

    erp.start()
    assert station.worker.push_pending() == 1
    assert station.worker.push_pending() == 0
    assert len(erp.cartons) == 2
    assert sorted(erp.posts) == sorted(erp.cartons)
    assert station.service.tick().sync_pending == 0


def test_restart_mid_carton_resumes_and_syncs_the_full_carton(station, erp):
    station.weigh_packs(4)
    code = station.service.tick().carton_code
    station.stop_service()

    station.start_service()
    resumed = station.service.tick()
    assert (resumed.pack_count, resumed.carton_code) == (4, code)
    station.weigh_packs(6)
    station.command(cmd="close_carton")

    assert station.worker.push_pending() == 1
    assert erp.cartons[code]["pack_count"] == 10


def test_unprinted_carton_blocks_packing_until_it_is_reprinted(station, erp):
    station.weigh_packs(10)
    station.printer.is_broken = True
    station.command(cmd="close_carton")
    assert station.printer.sent == []

    station.command(cmd="sim_weight", grams=4500)
    station.service.tick()
    station.clock.now += 1.1
    blocked = station.service.tick()
    assert blocked.pack_count == 0
    assert blocked.message.startswith("Print the label for")
    assert blocked.printer_error

    station.printer.is_broken = False
    assert station.command(cmd="reprint") == {"ok": True}
    assert len(station.printer.sent) == 1
    station.command(cmd="sim_weight", grams=0)
    station.service.tick()
    assert station.weigh_pack().pack_count == 1


BEANS_ROW = {
    "item": "BEANS-1000",
    "item_name": "Kidney Beans 1 kg",
    "target_weight_grams": 1000,
    "tolerance_grams": 20,
    "packs_per_carton": 4,
    "items_per_pack": 12,
    "pack_hold_seconds": 1,
}


def test_switching_items_between_two_cartons_syncs_each_with_its_own_snapshot(station, erp):
    default = {key: value for key, value in CONFIG_REPLY.items() if key != "station_code"}
    erp.config = {**CONFIG_REPLY, "default_item": "RICE-4500", "items": [default, BEANS_ROW]}
    assert station.worker.pull_config() is not None
    state = station.service.tick()
    assert [entry["item"] for entry in state.items] == ["RICE-4500", "BEANS-1000"]

    station.weigh_packs(3)
    assert station.command(cmd="select_item", item="BEANS-1000") == {
        "ok": False, "error": "Finish the open carton first"
    }
    assert station.command(cmd="close_partial") == {"ok": True}
    assert station.command(cmd="select_item", item="BEANS-1000") == {"ok": True}
    assert station.weigh_pack(4500).pack_count == 0
    for _ in range(4):
        assert station.weigh_pack(1000).verdict == "accepted"
    assert station.command(cmd="close_carton") == {"ok": True}

    assert station.worker.push_pending() == 2
    rice, beans = erp.cartons.values()
    snapshot = ("item", "item_name", "target_weight_grams", "tolerance_grams", "packs_per_carton",
                "items_per_pack", "pack_count", "qty", "is_partial")
    assert [rice[key] for key in snapshot] == [
        "RICE-4500", "Basmati 4.5 kg", 4500, 100, 10, 1, 3, 3, True]
    assert [beans[key] for key in snapshot] == [
        "BEANS-1000", "Kidney Beans 1 kg", 1000, 20, 4, 12, 4, 48, False]
    assert station.worker.push_pending() == 0
    assert len(erp.posts) == 2

    station.stop_service()
    station.start_service()
    restarted = station.service.tick()
    assert (restarted.active_item, restarted.target_g) == ("BEANS-1000", 1000)



def test_operators_cached_online_log_in_offline_and_the_erp_learns_who_packed(erp):
    from operator_fixtures import ASHA_PIN, MEERA_PIN, RAVI_PIN, erp_reply

    erp.operators = erp_reply()
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="e2e") as directory:
        station = Station(Path(directory), erp, login=True)
        try:
            assert station.worker.pull_config() is not None
            erp.stop()  # offline from here on
            station.stop_service()
            station.start_service()
            assert station.weigh_pack().pack_count == 0  # nobody logged in: not counted
            wrong = station.command(cmd="login", operator_id="OP-ASHA", pin="0000")
            assert (wrong["ok"], wrong["attempts_left"]) == (False, 4)
            assert station.command(cmd="login", operator_id="OP-ASHA", pin=ASHA_PIN) == {
                "ok": True, "cmd": "login"}
            station.weigh_packs(3)
            assert station.command(cmd="logout") == {"ok": True, "cmd": "logout"}
            station.command(cmd="login", operator_id="OP-RAVI", pin=RAVI_PIN)
            assert station.weigh_pack().pack_count == 4
            refused = station.command(cmd="close_partial")
            assert (refused["ok"], refused["supervisor_needed"]) == (False, True)
            assert station.command(cmd="close_partial", supervisor_id="OP-MEERA",
                                   supervisor_pin=MEERA_PIN) == {"ok": True}
            erp.start()
            assert station.worker.push_pending() == 1
            [carton] = erp.cartons.values()
            assert (carton["operator_id"], carton["closed_by_id"]) == ("OP-ASHA", "OP-RAVI")
        finally:
            station.stop_service()


BOX_CONTRACT = Path(__file__).parent / "fixtures" / "box_contract"


def wait_for(condition, seconds: float = 2.0) -> None:
    """Wait for something a background thread does (the label print beside the polling loop)."""
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def test_box_weighed_carton_end_to_end_against_a_fake_erp(erp):
    from operator_fixtures import erp_reply, make_operator

    expected = json.loads((BOX_CONTRACT / "carton_box_weighed.json").read_text())["carton"]
    erp.config = json.loads((BOX_CONTRACT / "station_config.json").read_text())["message"]
    erp.operators = erp_reply([make_operator("OP1", "Test Operator", "4321")])
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="e2e") as directory:
        station = Station(Path(directory), erp, login=True, station_code="STN1")
        try:
            assert station.worker.pull_config() is not None
            first = station.service.tick()
            assert (first.active_item, first.target_g) == ("ITEM-001", 1000)
            assert station.command(cmd="login", operator_id="OP1", pin="4321")["ok"]

            for _ in range(10):  # each pack held past the item's ten second hold
                station.command(cmd="sim_weight", grams=1000)
                station.service.tick()
                station.clock.now += 10.1
                assert station.service.tick().verdict == "accepted"
                station.command(cmd="sim_weight", grams=0)
                waiting = station.service.tick()
            assert waiting.box["expected_g"] == 10350
            assert station.printer.sent == []

            def weigh_box(grams: int) -> StationState:
                station.command(cmd="sim_weight", grams=0)
                station.service.tick()
                station.command(cmd="sim_weight", grams=grams)
                station.service.tick()
                station.clock.now += 3.1  # past the box hold
                return station.service.tick()

            light = weigh_box(10230)
            assert (light.verdict, light.delta_g) == ("box_too_light", 120)
            assert station.printer.sent == []
            assert station.worker.push_pending() == 0  # still open: nothing to send

            weigh_box(10362)
            wait_for(lambda: station.printer.sent)
            assert "WEIGHT: 10.362 kg" in station.printer.sent[0].decode("ascii")
            wait_for(lambda: station.store.last_closed_carton().printed_at is not None)

            assert station.worker.push_pending() == 1
            [carton] = erp.cartons.values()
            assert carton["carton_code"].startswith("STN1-")
            assert carton.pop("label_status") == "Printed"
            for key in ("label_printed_at", "label_skipped_by", "label_skip_reason"):
                carton.pop(key)
            times_and_code = ("carton_code", "closed_at")
            for payload in (carton, expected):
                for key in times_and_code:
                    payload.pop(key)
                for pack in payload["packs"]:
                    pack.pop("weighed_at")
            assert carton == expected
            assert station.worker.push_pending() == 0
        finally:
            station.stop_service()
