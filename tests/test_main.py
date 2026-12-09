import json

import pytest

from packstation import __main__ as entry


def write_config(tmp_path, **extra):
    path = tmp_path / "config.json"
    values = {"station_code": "S1", "erp_url": "http://erp", "api_key": "k", "api_secret": "s",
              "db_path": str(tmp_path / "station.db"), "scale_port": "/dev/ttyUSB0"}
    path.write_text(json.dumps({**values, **extra}))
    return path


def test_the_configured_stale_window_reaches_the_serial_scale(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        entry, "SerialScale", lambda port, baud, parser, **options: captured.update(options)
    )

    entry.build_scale(entry.DeviceOptions(scale_port="/dev/ttyUSB0"), False, 0.7)

    assert captured == {"stale_after_seconds": 0.7}


def test_an_invalid_stale_window_stops_the_service_with_a_clear_message(tmp_path):
    path = write_config(tmp_path, scale_stale_after_s=1.5)

    with pytest.raises(SystemExit, match="scale_stale_after_s"):
        entry.main(["--config", str(path), "--simulate"])


def parsed(*flags):
    return entry.parse_arguments(["--config", "c.json", *flags])


def test_simulate_means_both_and_each_part_can_be_simulated_alone():
    assert entry.simulation_modes(parsed("--simulate")) == (True, True)
    assert entry.simulation_modes(parsed("--simulate-scale")) == (True, False)
    assert entry.simulation_modes(parsed("--simulate-printer")) == (False, True)
    assert entry.simulation_modes(parsed()) == (False, False)


def test_simulated_scale_alone_keeps_the_real_printer(tmp_path):
    options = entry.DeviceOptions(printer_path=str(tmp_path / "lp0"))

    assert isinstance(entry.build_printer(options, False), entry.RawDevicePrinter)
    assert isinstance(entry.build_scale(options, True, 0.5), entry.SimulatedScale)


def closed_unprinted_store(tmp_path, printer_mode):
    from packstation.store import CartonStore

    store = CartonStore(tmp_path / "station.db", station_code="S1")
    if printer_mode:
        store.set_metadata("printer_mode", printer_mode)
    carton = store.open_carton("ITEM", 1000, 10, 1)
    store.add_pack(carton.id, 1000)
    store.close_carton(carton.id, is_partial=False)
    return store


def test_the_printer_mode_is_remembered_on_first_start(tmp_path):
    from packstation.store import CartonStore

    store = CartonStore(tmp_path / "station.db", station_code="S1")

    entry.ensure_printer_mode(store, simulate_printer=False)

    assert store.get_metadata("printer_mode") == "real"


@pytest.mark.parametrize("remembered", ["real", None])
def test_switching_to_a_simulated_printer_with_unprinted_labels_is_refused(tmp_path, remembered):
    store = closed_unprinted_store(tmp_path, remembered)

    with pytest.raises(SystemExit, match="unprinted"):
        entry.ensure_printer_mode(store, simulate_printer=True)
    assert store.oldest_unprinted_carton() is not None


def test_switching_printer_mode_is_fine_once_every_label_is_printed(tmp_path):
    store = closed_unprinted_store(tmp_path, "real")
    store.mark_printed(store.oldest_unprinted_carton().id)

    entry.ensure_printer_mode(store, simulate_printer=True)

    assert store.get_metadata("printer_mode") == "simulated"


def test_main_refuses_to_start_a_simulated_printer_over_real_unprinted_cartons(tmp_path):
    closed_unprinted_store(tmp_path, "real")
    path = write_config(tmp_path)

    with pytest.raises(SystemExit, match="unprinted"):
        entry.main(["--config", str(path), "--simulate"])


def test_main_starts_a_real_printer_over_a_saved_simulated_kind_without_the_flag(
    tmp_path, monkeypatch, caplog
):
    path = write_config(tmp_path, printer_kind="simulated", printer_path="/dev/usb/lp0")
    captured = {}

    class Stop(Exception):
        pass

    def capture(*arguments, **options):
        captured.update(options, printer=arguments[2])
        raise Stop

    monkeypatch.setattr(entry, "StationService", capture)
    with pytest.raises(Stop):
        entry.main(["--config", str(path), "--simulate-scale"])

    assert isinstance(captured["printer"], entry.RawDevicePrinter)
    assert captured["devices"].printer == entry.DeviceChoice("usb", "/dev/usb/lp0")
    assert captured["options"].simulated_devices == frozenset({"scale"})
    assert "Ignoring the saved simulated printer" in caplog.text


def test_main_tells_the_service_which_devices_may_be_simulated(tmp_path, monkeypatch):
    path = write_config(tmp_path)
    captured = {}

    class Stop(Exception):
        pass

    def capture(*arguments, **options):
        captured.update(options)
        raise Stop

    monkeypatch.setattr(entry, "StationService", capture)
    for flags, allowed in (
        (["--simulate"], {"scale", "printer"}),
        (["--simulate-printer"], {"printer"}),
        ([], set()),
    ):
        with pytest.raises(Stop):
            entry.main(["--config", str(path), *flags])
        assert captured["options"].simulated_devices == frozenset(allowed), flags


# --- scale protocol (Task 12) ------------------------------------------------------------------


def capture_scales(monkeypatch):
    captured = {}
    monkeypatch.setattr(entry, "BluetoothScale",
                        lambda address, parser, **options: captured.update(bt=parser))
    monkeypatch.setattr(entry, "SerialScale",
                        lambda port, baud, parser, **options: captured.update(serial=parser))
    return captured


def test_a_bluetooth_scale_reads_the_opal_kilogram_stream_by_default(monkeypatch):
    from packstation.scale.protocols.opal import OpalKgParser

    captured = capture_scales(monkeypatch)

    entry.build_scale_for(entry.DeviceChoice("bluetooth", "00:25:00:00:F3:A3"), 9600, 0.5)

    assert isinstance(captured["bt"], OpalKgParser)


def test_a_wired_scale_keeps_the_labelled_weight_line_by_default(monkeypatch):
    from packstation.scale.protocols.weight_unit import parse_weight_line

    captured = capture_scales(monkeypatch)

    entry.build_scale_for(entry.DeviceChoice("serial", "/dev/ttyUSB0"), 9600, 0.5)

    assert captured["serial"] is parse_weight_line


def test_the_configured_protocol_wins(monkeypatch):
    from packstation.scale.protocols.opal import OpalKgParser

    captured = capture_scales(monkeypatch)

    entry.build_scale_for(entry.DeviceChoice("serial", "/dev/ttyUSB0"), 9600, 0.5, "opal_kg")

    assert isinstance(captured["serial"], OpalKgParser)


def test_the_protocol_is_read_from_the_config_file(tmp_path):
    path = write_config(tmp_path, scale_protocol="opal_kg")

    assert entry.DeviceOptions.from_file(path).scale_protocol == "opal_kg"


def test_an_unknown_protocol_stops_the_service_with_a_clear_message(tmp_path):
    path = write_config(tmp_path, scale_protocol="mettler")

    with pytest.raises(SystemExit, match="scale_protocol"):
        entry.main(["--config", str(path), "--simulate"])


# --- telemetry (Task 5) ---------------------------------------------------------------------------


def test_main_gives_the_sync_worker_the_service_telemetry(tmp_path, monkeypatch):
    path = write_config(tmp_path)
    captured = {}

    class Stop(Exception):
        pass

    real_worker = entry.SyncWorker

    def capture_worker(*arguments, **options):
        captured.update(options)
        return real_worker(*arguments, **options)

    def stop(*arguments, **options):
        raise Stop

    monkeypatch.setattr(entry, "SyncWorker", capture_worker)
    monkeypatch.setattr(entry, "IpcServer", stop)
    with pytest.raises(Stop):
        entry.main(["--config", str(path), "--simulate"])

    telemetry = captured["telemetry"]()
    assert set(telemetry) >= {"sync_pending", "software_version"}
    assert telemetry["sync_pending"] == 0
