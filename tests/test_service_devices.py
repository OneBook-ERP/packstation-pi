"""Device commands of the station service: devices, test_device, set_device, scan_devices."""

import json
import threading

import pytest
from operator_fixtures import ASHA_PIN, MEERA_PIN
from rig import FailingPrinter, Rig

from packstation.devices import DeviceChoice, DeviceSetup
from packstation.printing.transport import SimulatedPrinter
from packstation.scale.base import ScaleReading
from packstation.scale.simulated import SimulatedScale
from packstation.service import RuntimeOptions

MAC = "AA:BB:CC:DD:EE:01"


class FakeBluetooth:
    def __init__(self, problem=None):
        self._problem = problem
        self.paired = []
        self.scans = 0

    def problem(self):
        return self._problem

    def scan(self, seconds):
        if self._problem:
            raise ValueError(self._problem["reason"])
        self.scans += 1
        return [{"address": MAC, "name": "HL-Scale", "paired": False}]

    def pair(self, address, ask_pin=None):
        self.paired.append(address)


class RealishScale:
    """A non-simulated scale stand-in whose readings the test controls."""

    def __init__(self, port):
        self.port = port
        self.reading = None
        self.last_error = None
        self.closed = False

    def read(self):
        return self.reading

    def close(self):
        self.closed = True


class DeviceRig(Rig):
    def __init__(self, tmp_path, scale_choice=None, printer_choice=None, **kwargs):
        self.tmp_path = tmp_path
        self.config_path = tmp_path / "config.json"
        self.config_path.write_text(json.dumps({
            "station_code": "PS-1", "erp_url": "http://erp", "api_key": "k", "api_secret": "s",
            "db_path": str(tmp_path / "station.db"), "scale_port": "/dev/ttyUSB0",
        }))
        self.built_scales = []
        self.built_printers = []
        self.existing = {"/dev/ttyUSB0", "/dev/ttyACM0", "/dev/usb/lp0"}
        self.bluetooth = FakeBluetooth()
        self.scale_choice = scale_choice or DeviceChoice("simulated")
        self.printer_choice = printer_choice or DeviceChoice("simulated")
        super().__init__(tmp_path, **kwargs)

    def new_service(self, online_probe=lambda: False, **extra):
        self.scale = self.build_scale(self.scale_choice)
        extra.setdefault("devices", DeviceSetup(
            scale=self.scale_choice,
            printer=self.printer_choice,
            build_scale=self.build_scale,
            build_printer=self.build_printer,
            config_path=self.config_path,
            bluetooth=self.bluetooth,
            list_ports=lambda: {"scale": ["/dev/ttyUSB0", "/dev/ttyACM0"],
                                "printer": ["/dev/usb/lp0"], "bluetooth": []},
            exists=lambda path: path in self.existing,
            writable=lambda path: path in self.existing,
        ))
        return super().new_service(online_probe, **extra)

    def build_scale(self, choice):
        scale = SimulatedScale() if choice.kind == "simulated" else RealishScale(choice.port)
        self.built_scales.append(scale)
        return scale

    def build_printer(self, choice):
        printer = SimulatedPrinter()
        printer.choice = choice
        self.built_printers.append(printer)
        return printer

    def command(self, **request):
        return self.service.handle_command(request)

    def saved(self):
        return json.loads(self.config_path.read_text())


SIMULATE_BOTH = RuntimeOptions(allow_simulation=True, simulated_devices=frozenset({"scale", "printer"}))


@pytest.fixture
def rig(tmp_path):
    """A station started with --simulate: both devices may be simulated."""
    return DeviceRig(tmp_path, options=SIMULATE_BOTH)


def statuses(state):
    return {entry["device"]: entry for entry in state.devices}


# --- devices ------------------------------------------------------------------------------------


def test_the_devices_command_lists_both_devices_ports_and_bluetooth(rig):
    reply = rig.command(cmd="devices")

    assert reply["ok"] is True
    assert reply["cmd"] == "devices"
    assert [entry["device"] for entry in reply["devices"]] == ["scale", "printer"]
    assert reply["devices"][0]["state"] == "simulated"
    assert reply["ports"]["scale"] == ["/dev/ttyUSB0", "/dev/ttyACM0"]
    assert reply["bluetooth"] == {"available": True, "reason": None, "command": None}
    assert reply["kinds"] == {"scale": ["serial", "bluetooth", "simulated"],
                              "printer": ["usb", "bluetooth", "simulated"]}


def test_bluetooth_that_cannot_be_used_says_what_the_installer_must_run(rig):
    rig.bluetooth._problem = {"reason": "Bluetooth tools are not installed",
                              "command": "sudo apt-get install -y bluez"}

    reply = rig.command(cmd="devices")

    assert reply["bluetooth"] == {"available": False,
                                  "reason": "Bluetooth tools are not installed",
                                  "command": "sudo apt-get install -y bluez"}


def test_the_state_carries_each_device_status(tmp_path):
    rig = DeviceRig(tmp_path, scale_choice=DeviceChoice("serial", "/dev/ttyUSB3"))

    state = rig.service.tick()

    scale = statuses(state)["scale"]
    assert (scale["kind"], scale["port"], scale["state"]) == ("serial", "/dev/ttyUSB3", "not_found")
    assert statuses(state)["printer"]["state"] == "simulated"
    assert json.loads(state.to_json())["devices"] == state.devices


def test_a_reading_from_a_real_scale_shows_it_connected(tmp_path):
    rig = DeviceRig(tmp_path, scale_choice=DeviceChoice("serial", "/dev/ttyUSB0"))
    rig.built_scales[0].reading = ScaleReading(0, True, 0.0)

    assert statuses(rig.service.tick())["scale"]["state"] == "connected"


# --- test_device ----------------------------------------------------------------------------------


def test_testing_the_scale_returns_the_live_reading(rig):
    rig.scale.set_weight(1234)

    reply = rig.command(cmd="test_device", device="scale")

    assert reply == {"ok": True, "cmd": "test_device", "device": "scale",
                     "weight_g": 1234, "is_stable": True}


def test_testing_a_silent_scale_says_so(rig):
    reply = rig.command(cmd="test_device", device="scale")

    assert reply["ok"] is False
    assert reply["error"] == "No reading from the scale"
    assert (reply["cmd"], reply["device"]) == ("test_device", "scale")


def test_a_test_label_goes_through_the_real_label_path_and_is_not_a_carton(rig):
    reply = rig.command(cmd="test_device", device="printer")

    assert reply["ok"] is True
    assert reply["printed"] is True
    label = rig.printer.sent[-1]
    assert label.startswith(b"^XA") and label.endswith(b"^XZ")
    assert b"TEST LABEL - NOT A CARTON" in label
    assert b"TEST-NOT-A-CARTON" in label
    assert b"STATION: PS-1" in label
    assert rig.store.last_closed_carton() is None
    assert rig.store.count_unsynced() == 0
    state = rig.service.tick()
    assert (state.pack_count, state.carton_code, state.printer_error) == (0, None, None)


def test_a_test_label_uses_the_configured_label_language(tmp_path):
    rig = DeviceRig(tmp_path, options=RuntimeOptions(label_language="tspl"))

    rig.command(cmd="test_device", device="printer")

    assert b"TEST LABEL - NOT A CARTON" in rig.printer.sent[-1]
    assert rig.printer.sent[-1].startswith(b"SIZE")


def test_a_test_label_is_refused_while_a_carton_label_is_unprinted(tmp_path):
    rig = DeviceRig(tmp_path, printer=FailingPrinter())
    rig.weigh_packs(10)
    rig.service.close_carton()
    code = rig.store.oldest_unprinted_carton().code
    rig.printer.is_broken = False

    reply = rig.command(cmd="test_device", device="printer")

    assert reply["ok"] is False
    assert reply["error"] == f"Print the label for {code} first"
    assert rig.printer.sent == []


def test_a_failed_test_label_shows_on_the_printer_status_not_as_a_carton_error(tmp_path):
    rig = DeviceRig(tmp_path, printer=FailingPrinter(),
                    printer_choice=DeviceChoice("usb", "/dev/usb/lp0"))

    reply = rig.command(cmd="test_device", device="printer")
    state = rig.service.tick()

    assert reply["ok"] is False
    assert "Cannot write to printer device" in reply["error"]
    assert statuses(state)["printer"]["state"] == "error"
    assert "Cannot write" in statuses(state)["printer"]["reason"]
    assert state.printer_error is None
    rig.printer.is_broken = False
    assert rig.command(cmd="test_device", device="printer")["ok"] is True
    assert statuses(rig.service.tick())["printer"]["state"] == "connected"


def test_a_test_label_waits_for_no_one_but_refuses_while_printing(rig):
    gate = threading.Event()
    entered = threading.Event()

    class SlowPrinter(SimulatedPrinter):
        def send(self, data):
            entered.set()
            gate.wait(2)
            super().send(data)

    rig.service._printer = SlowPrinter()
    worker = threading.Thread(target=rig.command, kwargs={"cmd": "test_device", "device": "printer"})
    worker.start()
    entered.wait(2)
    try:
        state = rig.service.tick()
        reply = rig.command(cmd="test_device", device="printer")
    finally:
        gate.set()
        worker.join(2)

    assert state.verdict in ("scale_unavailable", "empty")
    assert reply == {"ok": False, "error": "Printer is busy", "cmd": "test_device",
                     "device": "printer"}


def test_an_unknown_device_to_test_is_refused(rig):
    reply = rig.command(cmd="test_device", device="drawer")

    assert reply["ok"] is False
    assert "Unknown device" in reply["error"]


# --- set_device -----------------------------------------------------------------------------------


def test_choosing_a_scale_port_saves_it_and_applies_it_without_a_restart(rig):
    old_scale = rig.service._scale

    reply = rig.command(cmd="set_device", device="scale", kind="serial", port="/dev/ttyACM0")

    assert reply == {"ok": True, "cmd": "set_device", "device": "scale", "kind": "serial",
                     "port": "/dev/ttyACM0"}
    assert rig.saved()["scale_kind"] == "serial"
    assert rig.saved()["scale_port"] == "/dev/ttyACM0"
    assert rig.saved()["api_secret"] == "s"
    assert rig.service._scale is rig.built_scales[-1]
    assert rig.service._scale.port == "/dev/ttyACM0"
    assert old_scale.read() is None
    scale = statuses(rig.service.tick())["scale"]
    assert (scale["kind"], scale["port"], scale["state"]) == ("serial", "/dev/ttyACM0", "searching")


def test_the_old_real_scale_is_closed_when_replaced(tmp_path):
    rig = DeviceRig(tmp_path, scale_choice=DeviceChoice("serial", "/dev/ttyUSB0"))
    first = rig.built_scales[0]

    rig.command(cmd="set_device", device="scale", kind="serial", port="/dev/ttyACM0")

    assert first.closed


def test_reconnect_rebuilds_the_same_device(tmp_path):
    rig = DeviceRig(tmp_path, scale_choice=DeviceChoice("serial", "/dev/ttyUSB0"))

    reply = rig.command(cmd="set_device", device="scale", kind="serial", port="/dev/ttyUSB0")

    assert reply["ok"] is True
    assert len(rig.built_scales) == 2
    assert rig.built_scales[0].closed


def test_a_bad_port_is_refused_and_nothing_changes(rig):
    before = rig.config_path.read_text()

    reply = rig.command(cmd="set_device", device="scale", kind="serial", port="/etc/shadow")

    assert reply["ok"] is False
    assert "not a serial port" in reply["error"]
    assert rig.config_path.read_text() == before
    assert len(rig.built_scales) == 1


def test_a_scale_kind_change_waits_for_the_open_carton(rig):
    rig.weigh_packs(2)

    reply = rig.command(cmd="set_device", device="scale", kind="serial", port="/dev/ttyUSB0")

    assert reply["ok"] is False
    assert reply["error"] == "Finish the open carton first"
    assert "scale_kind" not in rig.saved()


def test_a_scale_kind_change_is_allowed_while_the_box_waits(tmp_path):
    """A scale that dies in the box step must be replaceable: the box weigh restarts from empty."""
    rig = DeviceRig(tmp_path, options=SIMULATE_BOTH, box=True)
    rig.weigh_packs(10)
    carton = rig.store.current_open_carton()
    assert carton.status == "weighing"

    reply = rig.command(cmd="set_device", device="scale", kind="serial", port="/dev/ttyUSB0")

    assert reply["ok"] is True, reply
    assert rig.saved()["scale_kind"] == "serial"
    rig.built_scales[-1].reading = ScaleReading(10350, True, 0.0)
    state = rig.service.tick()
    assert state.verdict == "box_clear"
    assert state.box is not None
    assert rig.store.current_open_carton().code == carton.code
    assert len(rig.store.current_open_carton().packs) == 10


def test_a_scale_port_change_is_allowed_during_a_carton_and_needs_an_empty_platform(tmp_path):
    rig = DeviceRig(tmp_path, scale_choice=DeviceChoice("serial", "/dev/ttyUSB0"))
    real = rig.built_scales[0]
    real.reading = ScaleReading(1000, True, 0.0)
    rig.service.tick()
    rig.clock.advance(1.1)
    rig.service.tick()
    real.reading = ScaleReading(0, True, 0.0)
    rig.service.tick()
    assert rig.service.tick().pack_count == 1

    reply = rig.command(cmd="set_device", device="scale", kind="serial", port="/dev/ttyACM0")
    new = rig.built_scales[-1]
    new.reading = ScaleReading(1000, True, 0.0)
    rig.service.tick()
    rig.clock.advance(1.1)
    state = rig.service.tick()

    assert reply["ok"] is True
    assert state.pack_count == 1


def test_a_printer_change_to_simulated_is_refused_over_unprinted_labels(tmp_path):
    rig = DeviceRig(tmp_path, printer=FailingPrinter(),
                    printer_choice=DeviceChoice("usb", "/dev/usb/lp0"),
                    options=RuntimeOptions(simulated_devices=frozenset({"printer"})))
    rig.store.set_metadata("printer_mode", "real")
    rig.weigh_packs(10)
    rig.service.close_carton()

    reply = rig.command(cmd="set_device", device="printer", kind="simulated")

    assert reply["ok"] is False
    assert "unprinted" in reply["error"]
    assert "printer_kind" not in rig.saved()
    assert rig.store.get_metadata("printer_mode") == "real"


def test_a_real_printer_change_over_unprinted_labels_is_allowed_so_they_can_print(tmp_path):
    rig = DeviceRig(tmp_path, printer=FailingPrinter(),
                    printer_choice=DeviceChoice("usb", "/dev/usb/lp0"))
    rig.store.set_metadata("printer_mode", "real")
    rig.weigh_packs(10)
    rig.service.close_carton()

    reply = rig.command(cmd="set_device", device="printer", kind="bluetooth", port=MAC)
    rig.service.reprint_last()

    assert reply["ok"] is True
    assert rig.bluetooth.paired == [MAC]
    assert rig.saved()["printer_port"] == MAC
    assert rig.store.oldest_unprinted_carton() is None
    assert rig.built_printers[-1].sent


def test_changing_the_printer_mode_is_remembered(rig):
    rig.command(cmd="set_device", device="printer", kind="usb", port="/dev/usb/lp0")

    assert rig.store.get_metadata("printer_mode") == "real"
    assert rig.saved()["printer_kind"] == "usb"
    assert rig.saved()["printer_path"] == "/dev/usb/lp0"


def test_a_failed_pairing_changes_nothing(rig):
    def refuse(_address, ask_pin=None):
        raise ValueError("Pairing failed")

    rig.bluetooth.pair = refuse

    reply = rig.command(cmd="set_device", device="scale", kind="bluetooth", port=MAC)

    assert reply["ok"] is False
    assert reply["error"] == "Pairing failed"
    assert "scale_kind" not in rig.saved()


def test_a_config_that_cannot_be_saved_changes_nothing(rig):
    rig.config_path.chmod(0o400)
    rig.tmp_path.chmod(0o500)
    try:
        reply = rig.command(cmd="set_device", device="scale", kind="serial", port="/dev/ttyACM0")
    finally:
        rig.tmp_path.chmod(0o700)
        rig.config_path.chmod(0o600)

    assert reply["ok"] is False
    assert reply["error"].startswith("Could not save the device setting")
    assert isinstance(rig.service._scale, SimulatedScale)
    assert rig.built_scales[-1].closed


def test_switching_the_scale_to_simulated_enables_simulated_weights(tmp_path):
    rig = DeviceRig(tmp_path, scale_choice=DeviceChoice("serial", "/dev/ttyUSB0"),
                    options=RuntimeOptions(simulated_devices=frozenset({"scale"})))
    assert rig.command(cmd="sim_weight", grams=500)["ok"] is False

    rig.command(cmd="set_device", device="scale", kind="simulated")

    assert rig.command(cmd="sim_weight", grams=500)["ok"] is True
    assert rig.service._scale.read().weight_g == 500


def test_without_a_config_file_device_changes_are_refused(tmp_path):
    rig = Rig(tmp_path)

    reply = rig.service.handle_command(
        {"cmd": "set_device", "device": "scale", "kind": "serial", "port": "/dev/ttyUSB0"}
    )

    assert reply["ok"] is False
    assert "config file" in reply["error"]
    assert rig.service.handle_command({"cmd": "devices"})["devices"][0]["state"] == "simulated"


# --- simulated devices only on a simulation station (I1) ---------------------------------------


def real_station(tmp_path, **kwargs):
    """A production station: started without any simulate flag, real scale and printer."""
    return DeviceRig(tmp_path, scale_choice=DeviceChoice("serial", "/dev/ttyUSB0"),
                     printer_choice=DeviceChoice("usb", "/dev/usb/lp0"), **kwargs)


def test_a_real_station_refuses_a_simulated_printer_whatever_the_interface_sends(tmp_path):
    rig = real_station(tmp_path)

    reply = rig.command(cmd="set_device", device="printer", kind="simulated")

    assert reply["ok"] is False
    assert "simulation" in reply["error"].lower()
    assert "printer_kind" not in rig.saved()
    assert rig.service._devices.printer == DeviceChoice("usb", "/dev/usb/lp0")
    assert rig.store.events() == []


def test_a_real_station_refuses_a_simulated_scale(tmp_path):
    rig = real_station(tmp_path)

    reply = rig.command(cmd="set_device", device="scale", kind="simulated")

    assert reply["ok"] is False
    assert rig.command(cmd="sim_weight", grams=500)["ok"] is False


def test_the_devices_overview_says_why_simulated_is_not_offered(tmp_path):
    overview = real_station(tmp_path).command(cmd="devices")

    assert set(overview["unavailable_kinds"]["printer"]) == {"simulated"}
    assert "simulation" in overview["unavailable_kinds"]["printer"]["simulated"].lower()
    assert set(overview["unavailable_kinds"]["scale"]) == {"simulated"}


def test_a_simulation_station_still_offers_and_takes_the_simulated_printer(tmp_path):
    rig = DeviceRig(tmp_path, printer_choice=DeviceChoice("usb", "/dev/usb/lp0"),
                    options=SIMULATE_BOTH)

    assert rig.command(cmd="devices")["unavailable_kinds"] == {"scale": {}, "printer": {}}
    assert rig.command(cmd="set_device", device="printer", kind="simulated")["ok"] is True
    assert rig.saved()["printer_kind"] == "simulated"


def test_a_printer_only_simulation_station_still_refuses_a_simulated_scale(tmp_path):
    rig = real_station(tmp_path, options=RuntimeOptions(simulated_devices=frozenset({"printer"})))

    assert rig.command(cmd="set_device", device="scale", kind="simulated")["ok"] is False
    assert rig.command(cmd="set_device", device="printer", kind="simulated")["ok"] is True


# --- who may change a device, and the journal (I1) -----------------------------------------------


def login_station(tmp_path, **kwargs):
    rig = real_station(tmp_path, login=True, **kwargs)
    assert rig.command(cmd="login", operator_id="OP-ASHA", pin=ASHA_PIN)["ok"] is True
    return rig


def test_with_login_a_device_change_needs_a_supervisor(tmp_path):
    rig = login_station(tmp_path)

    reply = rig.command(cmd="set_device", device="printer", kind="bluetooth", port=MAC)

    assert reply["ok"] is False
    assert reply["supervisor_needed"] is True
    assert reply["cmd"] == "set_device"
    assert "printer_kind" not in rig.saved()
    assert rig.bluetooth.paired == []


def test_a_supervisor_pin_confirms_a_device_change_and_it_is_journalled(tmp_path):
    rig = login_station(tmp_path)

    reply = rig.command(cmd="set_device", device="printer", kind="bluetooth", port=MAC,
                        supervisor_id="OP-MEERA", supervisor_pin=MEERA_PIN)

    assert reply["ok"] is True
    assert rig.saved()["printer_kind"] == "bluetooth"
    events = [event for event in rig.store.events() if event[1] == "device_change"]
    assert len(events) == 1
    _at, _kind, operator, carton, detail = events[0]
    assert operator == "OP-MEERA"
    assert carton is None
    assert "printer" in detail and "usb -> bluetooth" in detail and MAC in detail


def test_an_operator_pin_does_not_confirm_a_device_change(tmp_path):
    rig = login_station(tmp_path)

    reply = rig.command(cmd="set_device", device="scale", kind="serial", port="/dev/ttyACM0",
                        supervisor_id="OP-ASHA", supervisor_pin=ASHA_PIN)

    assert reply["ok"] is False
    assert "scale_port" not in rig.saved() or rig.saved()["scale_port"] == "/dev/ttyUSB0"


def test_a_logged_in_supervisor_changes_a_device_without_a_second_pin(tmp_path):
    rig = real_station(tmp_path, login=True)
    rig.command(cmd="login", operator_id="OP-MEERA", pin=MEERA_PIN)

    reply = rig.command(cmd="set_device", device="scale", kind="serial", port="/dev/ttyACM0")

    assert reply["ok"] is True
    assert [event[2] for event in rig.store.events() if event[1] == "device_change"] == ["OP-MEERA"]


def test_reconnecting_the_same_device_needs_a_supervisor_but_is_not_a_change(tmp_path):
    rig = login_station(tmp_path)

    reply = rig.command(cmd="set_device", device="scale", kind="serial", port="/dev/ttyUSB0")
    assert reply["ok"] is False
    assert reply["supervisor_needed"] is True

    reply = rig.command(cmd="set_device", device="scale", kind="serial", port="/dev/ttyUSB0",
                        supervisor_id="OP-MEERA", supervisor_pin=MEERA_PIN)
    assert reply["ok"] is True
    assert [event for event in rig.store.events() if event[1] == "device_change"] == []


def test_a_simulated_printer_is_refused_before_a_supervisor_is_asked(tmp_path):
    rig = login_station(tmp_path)

    reply = rig.command(cmd="set_device", device="printer", kind="simulated")

    assert reply["ok"] is False
    assert not reply.get("supervisor_needed")
    assert "simulation" in reply["error"].lower()


def test_without_login_a_device_change_is_journalled_without_an_operator(rig):
    rig.command(cmd="set_device", device="scale", kind="serial", port="/dev/ttyACM0")

    events = [event for event in rig.store.events() if event[1] == "device_change"]
    assert [(event[2], "simulated -> serial" in event[4]) for event in events] == [(None, True)]


# --- scan_devices ---------------------------------------------------------------------------------


def test_scanning_lists_ports_and_bluetooth_names_without_pairing(rig):
    reply = rig.command(cmd="scan_devices")

    assert reply["ok"] is True
    assert reply["bluetooth"] == [{"address": MAC, "name": "HL-Scale", "paired": False}]
    assert reply["ports"]["printer"] == ["/dev/usb/lp0"]
    assert rig.bluetooth.paired == []


def test_a_scan_without_bluetooth_still_lists_ports_and_says_why(rig):
    rig.bluetooth._problem = {"reason": "Bluetooth is switched off",
                              "command": "bluetoothctl power on"}

    reply = rig.command(cmd="scan_devices")

    assert reply["ok"] is True
    assert reply["bluetooth"] == []
    assert reply["bluetooth_error"] == "Bluetooth is switched off"
    assert reply["bluetooth_command"] == "bluetoothctl power on"
    assert reply["ports"]["scale"]


def test_device_commands_run_in_the_background_of_the_socket_server():
    from packstation.ipc import BACKGROUND_COMMANDS

    assert {"devices", "test_device", "set_device", "scan_devices"} <= BACKGROUND_COMMANDS


def test_weighing_in_simulation_is_unaffected_by_the_device_status(rig):
    state = rig.weigh_packs(3)

    assert state.pack_count == 3
    assert {entry["state"] for entry in state.devices} == {"simulated"}


def test_device_flow_over_the_socket_with_the_real_builders(tmp_path):
    """set_device, devices and test_device through the socket server with the real transports."""
    import socket
    import tempfile
    from pathlib import Path

    from packstation import __main__ as entry
    from packstation.ipc import IpcServer

    rig = DeviceRig(tmp_path, options=SIMULATE_BOTH)
    rig.service._devices.build_scale = lambda choice: entry.build_scale_for(choice, 9600, 0.5)
    rig.service._devices.build_printer = entry.build_printer_for
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="dev") as directory:
        server = IpcServer(Path(directory) / "ui.sock", rig.service.handle_command)
        server.start()
        connection = socket.socket(socket.AF_UNIX)
        connection.settimeout(5)
        connection.connect(str(Path(directory) / "ui.sock"))
        reader = connection.makefile("rb")

        def command(**request):
            connection.sendall(json.dumps(request).encode() + b"\n")
            while True:
                message = json.loads(reader.readline())
                if "ok" in message:
                    return message

        try:
            moved = command(cmd="set_device", device="scale", kind="serial", port="/dev/ttyUSB7")
            missing = statuses(rig.service.tick())["scale"]
            refused = command(cmd="sim_weight", grams=1000)
            back = command(cmd="set_device", device="scale", kind="simulated")
            for grams in (0, 1000):
                command(cmd="sim_weight", grams=grams)
                rig.service.tick()
            rig.clock.advance(1.1)
            state = rig.service.tick()
            printed = command(cmd="test_device", device="printer")
        finally:
            reader.close()
            connection.close()
            server.stop()

    assert moved["ok"] is True
    assert (missing["state"], missing["reason"]) == ("not_found", "Nothing connected at /dev/ttyUSB7")
    assert refused["ok"] is False
    assert back["ok"] is True
    assert state.pack_count == 1
    assert printed == {"ok": True, "cmd": "test_device", "device": "printer", "printed": True,
                       "simulated": True}
    assert rig.saved()["scale_kind"] == "simulated"
    assert rig.saved()["scale_port"] == "/dev/ttyUSB7"


# --- telemetry for the ERP (Task 5) -------------------------------------------------------------


def test_the_telemetry_reports_backlog_device_states_and_version(tmp_path):
    from importlib.metadata import version

    rig = DeviceRig(tmp_path, scale_choice=DeviceChoice("serial", "/dev/ttyUSB3"))
    rig.service.tick()
    rig.store.count_unsynced = lambda: 4

    assert rig.service.telemetry() == {
        "sync_pending": 4,
        "scale_state": "not_found",
        "printer_state": "simulated",
        "software_version": version("packstation"),
    }


def test_the_telemetry_holds_no_port_reason_or_operator(tmp_path):
    rig = DeviceRig(tmp_path, scale_choice=DeviceChoice("serial", "/dev/ttyUSB3"))
    rig.service.tick()

    text = json.dumps(rig.service.telemetry())

    assert "/dev/" not in text
    assert "Nothing connected" not in text
    assert set(rig.service.telemetry()) == {
        "sync_pending",
        "scale_state",
        "printer_state",
        "software_version",
    }


def test_before_the_first_poll_the_telemetry_has_no_device_states(tmp_path):
    rig = DeviceRig(tmp_path)
    service = rig.new_service()

    telemetry = service.telemetry()

    assert "scale_state" not in telemetry and "printer_state" not in telemetry
    assert telemetry["sync_pending"] == 0


def test_the_telemetry_never_waits_for_the_service_lock(tmp_path):
    rig = DeviceRig(tmp_path)
    rig.service.tick()
    held, release = threading.Event(), threading.Event()

    def hold():
        with rig.service._lock:
            held.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    held.wait(5)
    try:
        result = {}
        reader = threading.Thread(target=lambda: result.update(rig.service.telemetry()))
        reader.start()
        reader.join(1)
        assert not reader.is_alive()
        assert result["printer_state"] == "simulated"
    finally:
        release.set()
        holder.join()
