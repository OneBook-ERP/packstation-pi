"""Device choices, config persistence, port listing, Bluetooth control and transports (Task 17)."""

import json
import stat
import subprocess
import time

import pytest

from packstation import __main__ as entry
from packstation import devices
from packstation.devices import (
    BluetoothControl,
    DeviceChoice,
    list_ports,
    printer_status,
    save_choice,
    scale_status,
    validate_choice,
)
from packstation.printing.transport import BluetoothPrinter, PrinterError
from packstation.scale.base import ScaleReading
from packstation.scale.serial_scale import BluetoothScale

MAC = "AA:BB:CC:DD:EE:01"


# --- validation -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("device", "kind", "port", "expected"),
    [
        ("scale", "serial", "/dev/ttyUSB0", DeviceChoice("serial", "/dev/ttyUSB0")),
        ("scale", "serial", "/dev/ttyACM1", DeviceChoice("serial", "/dev/ttyACM1")),
        ("scale", "serial", "/dev/serial/by-id/usb-FTDI_FT232R-if00-port0",
         DeviceChoice("serial", "/dev/serial/by-id/usb-FTDI_FT232R-if00-port0")),
        ("scale", "bluetooth", "aa:bb:cc:dd:ee:01", DeviceChoice("bluetooth", MAC)),
        ("scale", "bluetooth", "/dev/rfcomm0", DeviceChoice("bluetooth", "/dev/rfcomm0")),
        ("scale", "simulated", None, DeviceChoice("simulated", None)),
        ("scale", "simulated", "/dev/ttyUSB0", DeviceChoice("simulated", None)),
        ("printer", "usb", "/dev/usb/lp0", DeviceChoice("usb", "/dev/usb/lp0")),
        ("printer", "usb", "/dev/ttyUSB2", DeviceChoice("usb", "/dev/ttyUSB2")),
        ("printer", "bluetooth", MAC, DeviceChoice("bluetooth", MAC)),
        ("printer", "simulated", "", DeviceChoice("simulated", None)),
    ],
)
def test_valid_choices_are_normalised(device, kind, port, expected):
    assert validate_choice(device, kind, port) == expected


@pytest.mark.parametrize(
    ("device", "kind", "port", "message"),
    [
        ("drawer", "usb", "/dev/usb/lp0", "Unknown device"),
        ("scale", "usb", "/dev/usb/lp0", "not a connection for the scale"),
        ("printer", "serial", "/dev/ttyUSB0", "not a connection for the printer"),
        ("scale", "serial", None, "Choose a port"),
        ("scale", "serial", "/etc/passwd", "not a serial port"),
        ("scale", "serial", "/dev/ttyUSB0; rm -rf /", "not a serial port"),
        ("scale", "serial", "/dev/serial/by-id/..", "not a serial port"),
        ("scale", "serial", "/dev/serial/by-id/../../sda", "not a serial port"),
        ("scale", "serial", "/dev/usb/lp0", "not a serial port"),
        ("printer", "usb", "/dev/sda", "not a USB printer port"),
        ("printer", "usb", "/dev/usb/lp0\n", "not a USB printer port"),
        ("printer", "bluetooth", "AA:BB:CC:DD:EE", "not a Bluetooth address"),
        ("printer", "bluetooth", "/dev/ttyUSB0", "not a Bluetooth address"),
        ("scale", "serial", 7, "Choose a port"),
        ("scale", None, "/dev/ttyUSB0", "not a connection for the scale"),
    ],
)
def test_invalid_choices_are_refused_with_a_reason(device, kind, port, message):
    with pytest.raises(ValueError, match=message):
        validate_choice(device, kind, port)


# --- config persistence -----------------------------------------------------------------------


def write_config(tmp_path, **values):
    path = tmp_path / "config.json"
    base = {"station_code": "S1", "erp_url": "http://erp", "api_key": "k", "api_secret": "s",
            "db_path": str(tmp_path / "station.db"), "scale_port": "/dev/ttyUSB0",
            "printer_path": "/dev/usb/lp0", "label_language": "zpl"}
    path.write_text(json.dumps({**base, **values}, indent=2))
    path.chmod(0o600)
    return path


def test_saving_a_choice_keeps_every_other_setting_and_the_file_mode(tmp_path):
    path = write_config(tmp_path)

    save_choice(path, "scale", DeviceChoice("serial", "/dev/ttyACM0"))

    values = json.loads(path.read_text())
    assert values["scale_kind"] == "serial"
    assert values["scale_port"] == "/dev/ttyACM0"
    assert values["api_secret"] == "s"
    assert values["printer_path"] == "/dev/usb/lp0"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [entry.name for entry in tmp_path.iterdir() if entry.name != "config.json"] == []


def test_a_usb_printer_path_replaces_a_serial_printer_port_and_the_other_way_round(tmp_path):
    path = write_config(tmp_path)

    save_choice(path, "printer", DeviceChoice("bluetooth", MAC))
    after_bluetooth = json.loads(path.read_text())
    save_choice(path, "printer", DeviceChoice("usb", "/dev/usb/lp1"))
    after_usb = json.loads(path.read_text())

    assert after_bluetooth["printer_kind"] == "bluetooth"
    assert after_bluetooth["printer_port"] == MAC
    assert "printer_path" not in after_bluetooth
    assert after_usb["printer_kind"] == "usb"
    assert after_usb["printer_path"] == "/dev/usb/lp1"
    assert "printer_port" not in after_usb


def test_a_simulated_choice_keeps_the_real_port_for_later(tmp_path):
    path = write_config(tmp_path)

    save_choice(path, "scale", DeviceChoice("simulated"))

    values = json.loads(path.read_text())
    assert (values["scale_kind"], values["scale_port"]) == ("simulated", "/dev/ttyUSB0")


def test_a_failed_write_leaves_the_old_file_untouched(tmp_path, monkeypatch):
    path = write_config(tmp_path)
    before = path.read_text()

    def broken_replace(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(devices.os, "replace", broken_replace)
    with pytest.raises(OSError, match="disk full"):
        save_choice(path, "scale", DeviceChoice("serial", "/dev/ttyACM0"))

    assert path.read_text() == before
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["config.json"]


# --- port listing -----------------------------------------------------------------------------


def test_ports_are_listed_per_device_from_the_device_folder(tmp_path):
    for name in ("ttyUSB0", "ttyACM0", "rfcomm0", "sda", "tty1"):
        (tmp_path / name).touch()
    (tmp_path / "usb").mkdir()
    (tmp_path / "usb" / "lp0").touch()
    (tmp_path / "serial" / "by-id").mkdir(parents=True)
    (tmp_path / "serial" / "by-id" / "usb-FTDI-if00").touch()

    ports = list_ports(tmp_path)

    root = str(tmp_path)
    assert ports["scale"] == [f"{root}/serial/by-id/usb-FTDI-if00", f"{root}/ttyACM0",
                              f"{root}/ttyUSB0"]
    assert ports["printer"] == [f"{root}/usb/lp0", f"{root}/serial/by-id/usb-FTDI-if00",
                                f"{root}/ttyACM0", f"{root}/ttyUSB0"]
    assert ports["bluetooth"] == [f"{root}/rfcomm0"]


def test_the_real_device_folder_lists_only_valid_choices():
    ports = list_ports()
    for port in ports["scale"]:
        validate_choice("scale", "serial", port)
    for port in ports["printer"]:
        validate_choice("printer", "usb", port)
    for port in ports["bluetooth"]:
        validate_choice("printer", "bluetooth", port)


# --- status -----------------------------------------------------------------------------------


def reading(grams=1000):
    return ScaleReading(grams, True, time.monotonic())


@pytest.mark.parametrize(
    ("choice", "exists", "last_reading", "error", "state", "reason"),
    [
        (DeviceChoice("simulated"), False, None, None, "simulated", "Simulated scale"),
        (DeviceChoice("serial", None), False, None, None, "not_found", "No port chosen"),
        (DeviceChoice("serial", "/dev/ttyUSB0"), False, None, None, "not_found",
         "Nothing connected at /dev/ttyUSB0"),
        (DeviceChoice("serial", "/dev/ttyUSB0"), True, None, None, "searching",
         "Waiting for readings"),
        (DeviceChoice("serial", "/dev/ttyUSB0"), True, None, "Permission denied", "error",
         "Permission denied"),
        (DeviceChoice("serial", "/dev/ttyUSB0"), True, reading(), None, "connected", None),
        (DeviceChoice("bluetooth", MAC), False, None, None, "searching", "Waiting for readings"),
        (DeviceChoice("bluetooth", MAC), False, None, "Host is down", "error", "Host is down"),
        (DeviceChoice("bluetooth", MAC), False, reading(), None, "connected", None),
    ],
)
def test_scale_status(choice, exists, last_reading, error, state, reason):
    status = scale_status(choice, last_reading, error, exists=lambda _path: exists)

    assert status["device"] == "scale"
    assert (status["kind"], status["port"]) == (choice.kind, choice.port)
    assert (status["state"], status["reason"]) == (state, reason)


@pytest.mark.parametrize(
    ("choice", "exists", "writable", "error", "last_ok", "state", "reason"),
    [
        (DeviceChoice("simulated"), False, False, None, None, "simulated", "Simulated printer"),
        (DeviceChoice("usb", None), False, False, None, None, "not_found", "No port chosen"),
        (DeviceChoice("usb", "/dev/usb/lp0"), False, False, None, None, "not_found",
         "Nothing connected at /dev/usb/lp0"),
        (DeviceChoice("usb", "/dev/usb/lp0"), True, False, None, None, "error",
         "No permission to write to /dev/usb/lp0"),
        (DeviceChoice("usb", "/dev/usb/lp0"), True, True, None, None, "connected", None),
        (DeviceChoice("usb", "/dev/usb/lp0"), True, True, "Paper out", False, "error", "Paper out"),
        (DeviceChoice("bluetooth", MAC), False, False, None, None, "searching",
         "Not tested yet - tap Test"),
        (DeviceChoice("bluetooth", MAC), False, False, "Host is down", False, "error",
         "Host is down"),
        (DeviceChoice("bluetooth", MAC), False, False, None, True, "connected", None),
    ],
)
def test_printer_status(choice, exists, writable, error, last_ok, state, reason):
    status = printer_status(
        choice, error, last_ok, exists=lambda _path: exists, writable=lambda _path: writable
    )

    assert status["device"] == "printer"
    assert (status["state"], status["reason"]) == (state, reason)


# --- Bluetooth control ------------------------------------------------------------------------


class FakeRunner:
    def __init__(self, outputs):
        self.outputs = outputs
        self.calls = []

    def __call__(self, arguments, timeout):
        self.calls.append(arguments)
        key = " ".join(arguments[1:])
        result = self.outputs.get(key, (0, ""))
        if isinstance(result, Exception):
            raise result
        code, text = result
        return subprocess.CompletedProcess(arguments, code, text, "")


SHOW_OK = (0, "Controller DC:A6:32:D5:FB:46 (public)\n\tPowered: yes\n\tPairable: yes\n")
DEVICES = (0, ("Device AA:BB:CC:DD:EE:01 HL-Scale 30K\nDevice 6D:16:28:4A:24:CE 6D-16-28-4A-24-CE\n"
              "Device AA:BB:CC:DD:EE:02 Helett H30C\nnoise line\n"))
PAIRED = (0, "Device AA:BB:CC:DD:EE:02 Helett H30C\n")


def test_scan_lists_named_devices_with_their_pairing_and_never_pairs():
    runner = FakeRunner({"show": SHOW_OK, "devices": DEVICES, "devices Paired": PAIRED})

    found = BluetoothControl(runner=runner, which=lambda _name: "/usr/bin/bluetoothctl").scan(5)

    assert found == [
        {"address": "AA:BB:CC:DD:EE:02", "name": "Helett H30C", "paired": True},
        {"address": "AA:BB:CC:DD:EE:01", "name": "HL-Scale 30K", "paired": False},
    ]
    assert ["bluetoothctl", "--timeout", "5", "scan", "on"] in runner.calls
    assert not any("pair" in call for call in runner.calls)


@pytest.mark.parametrize(
    ("which", "outputs", "reason", "command"),
    [
        (None, {}, "Bluetooth tools are not installed", "sudo apt-get install -y bluez"),
        ("/usr/bin/bluetoothctl", {"show": (1, "No default controller available\n")},
         "No Bluetooth controller", ("sudo rfkill unblock bluetooth && sudo systemctl enable --now"
         " bluetooth")),
        ("/usr/bin/bluetoothctl", {"show": (0, "Controller X\n\tPowered: no\n")},
         "Bluetooth is switched off", "bluetoothctl power on"),
        ("/usr/bin/bluetoothctl",
         {"show": (1, "Access denied: org.freedesktop.DBus.Error.AccessDenied\n")},
         "not allowed to use Bluetooth", "sudo usermod -aG bluetooth pi"),
    ],
)
def test_an_unusable_bluetooth_names_the_installer_command(which, outputs, reason, command):
    control = BluetoothControl(runner=FakeRunner(outputs), which=lambda _name: which, user="pi")

    problem = control.problem()

    assert reason in problem["reason"]
    assert problem["command"].startswith(command)
    with pytest.raises(ValueError, match=reason):
        control.scan(1)


def test_a_usable_bluetooth_has_no_problem():
    control = BluetoothControl(runner=FakeRunner({"show": SHOW_OK}), which=lambda _n: "/x")

    assert control.problem() is None


def test_pairing_runs_pair_and_trust_with_a_no_input_agent():
    runner = FakeRunner({
        "show": SHOW_OK,
        "devices Paired": (0, ""),
        f"--agent NoInputNoOutput --timeout 30 pair {MAC}": (0, "Pairing successful\n"),
        f"trust {MAC}": (0, "Changing AA:BB:CC:DD:EE:01 trust succeeded\n"),
    })

    BluetoothControl(runner=runner, which=lambda _n: "/x").pair(MAC)

    assert ["bluetoothctl", "--agent", "NoInputNoOutput", "--timeout", "30", "pair", MAC] in runner.calls
    assert ["bluetoothctl", "trust", MAC] in runner.calls


def test_pairing_without_a_pin_reports_a_device_that_could_not_be_trusted():
    runner = FakeRunner({
        "show": SHOW_OK,
        "devices Paired": (0, ""),
        f"--agent NoInputNoOutput --timeout 30 pair {MAC}": (0, "Pairing successful\n"),
        f"trust {MAC}": (1, f"Device {MAC} not available\n"),
    })

    with pytest.raises(ValueError, match="trust"):
        BluetoothControl(runner=runner, which=lambda _n: "/x").pair(MAC)


def test_an_already_paired_device_is_not_paired_again():
    runner = FakeRunner({"show": SHOW_OK, "devices Paired": (0, f"Device {MAC} Scale\n")})

    BluetoothControl(runner=runner, which=lambda _n: "/x").pair(MAC)

    assert not any("pair" in call for call in runner.calls)


def test_a_failed_pairing_gives_the_reason_and_the_manual_command():
    runner = FakeRunner({
        "show": SHOW_OK,
        "devices Paired": (0, ""),
        f"--agent NoInputNoOutput --timeout 30 pair {MAC}": (
            1, "Attempting to pair with AA:BB:CC:DD:EE:01\nFailed to pair: org.bluez.Error.AuthenticationFailed\n"
        ),
    })

    with pytest.raises(ValueError) as raised:
        BluetoothControl(runner=runner, which=lambda _n: "/x").pair(MAC)

    assert "AuthenticationFailed" in str(raised.value)
    assert f"bluetoothctl pair {MAC}" in str(raised.value)


def test_a_hung_bluetoothctl_is_reported_not_raised_as_a_crash():
    runner = FakeRunner({"show": SHOW_OK,
                         "--timeout 5 scan on": subprocess.TimeoutExpired("bluetoothctl", 5)})

    with pytest.raises(ValueError, match="did not answer"):
        BluetoothControl(runner=runner, which=lambda _n: "/x").scan(5)


# --- Bluetooth transports ---------------------------------------------------------------------


class FakeSocket:
    def __init__(self, chunks=(), fail_connect=None):
        self.chunks = list(chunks)
        self.fail_connect = fail_connect
        self.connected_to = None
        self.sent = b""
        self.closed = False

    def settimeout(self, _seconds):
        pass

    def connect(self, address):
        if self.fail_connect:
            raise self.fail_connect
        self.connected_to = address

    def sendall(self, data):
        self.sent += data

    def recv(self, _size):
        if self.chunks:
            return self.chunks.pop(0)
        time.sleep(0.02)
        raise TimeoutError

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


def test_the_bluetooth_printer_sends_the_label_over_rfcomm_channel_one():
    sock = FakeSocket()

    BluetoothPrinter(MAC, socket_factory=lambda: sock).send(b"^XA^XZ")

    assert sock.connected_to == (MAC, 1)
    assert sock.sent == b"^XA^XZ"
    assert sock.closed


def test_a_bluetooth_printer_that_cannot_be_reached_raises_a_printer_error():
    sock = FakeSocket(fail_connect=OSError(112, "Host is down"))

    with pytest.raises(PrinterError, match="Host is down"):
        BluetoothPrinter(MAC, socket_factory=lambda: sock).send(b"x")


def parse_line(line):
    text = line.strip()
    return ScaleReading(int(text), True, time.monotonic()) if text.isdigit() else None


def test_the_bluetooth_scale_reads_lines_split_across_packets():
    sock = FakeSocket([b"9\r\n", b"12", b"50\r\n", b"13"])  # the first line is dropped
    scale = BluetoothScale(MAC, parse_line, socket_factory=lambda: sock)
    try:
        deadline = time.monotonic() + 2
        while scale.read() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert scale.read().weight_g == 1250
        assert sock.connected_to == (MAC, 1)
    finally:
        scale.close()


def test_a_bluetooth_scale_that_cannot_connect_reports_the_reason():
    scale = BluetoothScale(
        MAC, parse_line, socket_factory=lambda: FakeSocket(fail_connect=OSError(112, "Host is down"))
    )
    try:
        deadline = time.monotonic() + 2
        while scale.last_error is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert "Host is down" in scale.last_error
        assert scale.read() is None
    finally:
        scale.close()


def test_the_serial_scale_reports_why_its_port_cannot_be_opened(tmp_path):
    from packstation.scale.serial_scale import SerialScale

    scale = SerialScale(str(tmp_path / "ttyUSB9"), 9600, parse_line)
    try:
        deadline = time.monotonic() + 2
        while scale.last_error is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert "ttyUSB9" in scale.last_error
    finally:
        scale.close()


# --- start-up resolution ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("options", "flags", "scale", "printer"),
    [
        ({"scale_port": "/dev/ttyUSB0", "printer_path": "/dev/usb/lp0"}, (False, False),
         DeviceChoice("serial", "/dev/ttyUSB0"), DeviceChoice("usb", "/dev/usb/lp0")),
        ({"scale_port": "/dev/ttyUSB0", "printer_path": "/dev/usb/lp0"}, (True, True),
         DeviceChoice("simulated"), DeviceChoice("simulated")),
        ({"scale_port": MAC, "printer_port": "/dev/rfcomm0"}, (False, False),
         DeviceChoice("bluetooth", MAC), DeviceChoice("bluetooth", "/dev/rfcomm0")),
        ({"printer_port": "/dev/ttyUSB1"}, (False, False),
         DeviceChoice("serial", None), DeviceChoice("usb", "/dev/ttyUSB1")),
        ({"scale_kind": "serial", "scale_port": "/dev/ttyACM0", "printer_kind": "simulated",
          "printer_path": "/dev/usb/lp0"}, (True, True),
         DeviceChoice("serial", "/dev/ttyACM0"), DeviceChoice("simulated")),
        ({"scale_kind": "simulated", "printer_kind": "bluetooth", "printer_port": MAC},
         (True, False), DeviceChoice("simulated"), DeviceChoice("bluetooth", MAC)),
        ({}, (False, False), DeviceChoice("serial", None), DeviceChoice("usb", None)),
    ],
)
def test_the_saved_kind_wins_over_the_installer_flags(options, flags, scale, printer):
    resolved = entry.resolve_devices(entry.DeviceOptions(**options), *flags)

    assert resolved == (scale, printer)


@pytest.mark.parametrize(
    ("options", "flags", "scale", "printer"),
    [
        ({"printer_kind": "simulated", "printer_path": "/dev/usb/lp0"}, (True, False),
         DeviceChoice("simulated"), DeviceChoice("usb", "/dev/usb/lp0")),
        ({"printer_kind": "simulated", "printer_port": MAC}, (False, False),
         DeviceChoice("serial", None), DeviceChoice("bluetooth", MAC)),
        ({"printer_kind": "simulated"}, (False, False),
         DeviceChoice("serial", None), DeviceChoice("usb", None)),
        ({"scale_kind": "simulated", "scale_port": "/dev/ttyUSB0"}, (False, True),
         DeviceChoice("serial", "/dev/ttyUSB0"), DeviceChoice("simulated")),
    ],
)
def test_a_saved_simulated_kind_is_ignored_without_its_simulate_flag(
    options, flags, scale, printer, caplog
):
    resolved = entry.resolve_devices(entry.DeviceOptions(**options), *flags)

    assert resolved == (scale, printer)
    assert "Ignoring the saved simulated" in caplog.text


def test_an_invalid_saved_device_stops_the_service_with_a_clear_message(tmp_path):
    path = write_config(tmp_path, scale_kind="serial", scale_port="/etc/passwd")

    with pytest.raises(SystemExit, match="not a serial port"):
        entry.main(["--config", str(path)])


def test_builders_make_the_transport_for_each_kind(tmp_path):
    assert isinstance(entry.build_printer_for(DeviceChoice("bluetooth", MAC)), BluetoothPrinter)
    assert isinstance(entry.build_printer_for(DeviceChoice("bluetooth", "/dev/rfcomm0")),
                      entry.SerialPrinter)
    assert isinstance(entry.build_printer_for(DeviceChoice("usb", "/dev/usb/lp0")),
                      entry.RawDevicePrinter)
    assert isinstance(entry.build_printer_for(DeviceChoice("usb", "/dev/ttyUSB1")),
                      entry.SerialPrinter)
    with pytest.raises(PrinterError, match="No printer chosen"):
        entry.build_printer_for(DeviceChoice("usb", None)).send(b"x")
    scale = entry.build_scale_for(DeviceChoice("serial", None), 9600, 0.5)
    assert scale.read() is None
    assert scale.last_error == "No port chosen"
    assert isinstance(entry.build_scale_for(DeviceChoice("simulated"), 9600, 0.5),
                      entry.SimulatedScale)
