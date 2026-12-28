import argparse
import json
import logging
import signal
import threading
from dataclasses import dataclass
from pathlib import Path

from packstation.config import StationConfig
from packstation.devices import (
    BLUETOOTH,
    KINDS,
    PRINTER,
    SCALE,
    SIMULATED,
    BluetoothControl,
    DeviceChoice,
    DeviceSetup,
    is_serial_path,
    validate_choice,
)
from packstation.health import read_health
from packstation.ipc import IpcServer
from packstation.printing.transport import (
    RFCOMM_CHANNEL,
    BluetoothPrinter,
    PrinterTransport,
    RawDevicePrinter,
    SerialPrinter,
    SimulatedPrinter,
    UnconfiguredPrinter,
)
from packstation.printing.tspl import TSPL_STATUS_QUERY
from packstation.scale.base import Scale
from packstation.scale.protocols import PROTOCOLS, default_protocol, make_parser
from packstation.scale.serial_scale import BluetoothScale, SerialScale, UnconfiguredScale
from packstation.scale.simulated import SimulatedScale
from packstation.service import RuntimeOptions, StationService
from packstation.store import CartonStore
from packstation.sync import SyncWorker

LOGGER = logging.getLogger("packstation")
TICK_SECONDS = 0.1
DEFAULT_SOCKET_PATH = "/run/packstation/ui.sock"


@dataclass(frozen=True)
class DeviceOptions:
    scale_kind: str | None = None
    scale_port: str | None = None
    scale_baud: int = 9600
    scale_protocol: str | None = None  # None: opal_kg for Bluetooth, weight_unit for wired
    printer_path: str | None = None
    printer_port: str | None = None
    printer_kind: str | None = None
    printer_channel: int = RFCOMM_CHANNEL  # Bluetooth serial port channel (Helett H30C Pro: 1)
    label_language: str = "zpl"
    socket_path: str = DEFAULT_SOCKET_PATH

    def __post_init__(self) -> None:
        channel = self.printer_channel
        if isinstance(channel, bool) or not isinstance(channel, int) or not 1 <= channel <= 30:
            raise ValueError(f"printer_channel must be a whole number from 1 to 30, got {channel!r}")

    @classmethod
    def from_file(cls, path: Path) -> "DeviceOptions":
        """Read the optional device settings from the same configuration file."""
        known = cls.__dataclass_fields__
        values = json.loads(Path(path).read_text())
        return cls(**{name: value for name, value in values.items() if name in known})


def resolve_devices(
    options: DeviceOptions, simulate_scale: bool, simulate_printer: bool
) -> tuple[DeviceChoice, DeviceChoice]:
    """The scale and printer choices: a kind saved by the Devices dialog wins over the flags.

    Without a saved kind the installer flags decide (simulated), else the configured port; a
    Bluetooth address or /dev/rfcomm port means Bluetooth. A real device without a port starts
    as "not found", so the Devices dialog can be used to choose one.

    A saved simulated kind counts only when the service was started with that device's simulate
    flag. Otherwise it is ignored with a warning and the configured real device is used: a
    simulated printer reports every label printed, so a production station must never start on
    one because of a choice saved earlier.
    """
    return (
        _resolve(SCALE, options.scale_kind, simulate_scale, options.scale_port, "serial"),
        _resolve(
            PRINTER,
            options.printer_kind,
            simulate_printer,
            options.printer_path or options.printer_port,
            "usb",
        ),
    )


def _resolve(
    device: str, kind: str | None, simulate: bool, port: str | None, wired: str
) -> DeviceChoice:
    if kind == SIMULATED and not simulate:
        LOGGER.warning(
            "Ignoring the saved simulated %s: this station was not started with --simulate"
            " or --simulate-%s; using the configured %s instead",
            device, device, f"port {port}" if port else "device (none chosen yet)",
        )
        kind = None
    if kind is None:
        if simulate:
            return DeviceChoice(SIMULATED)
        if not port:
            return DeviceChoice(wired, None)
        is_bluetooth = DeviceChoice(BLUETOOTH, port.upper()).is_address or port.startswith(
            "/dev/rfcomm"
        )
        # A port written by hand before the Devices dialog existed is used as it is.
        return DeviceChoice(BLUETOOTH if is_bluetooth else wired, port)
    if kind in KINDS[device] and kind != SIMULATED and not port:
        return DeviceChoice(kind, None)
    try:
        return validate_choice(device, kind, port)
    except ValueError as error:
        raise SystemExit(f"Invalid {device} setting in the configuration file: {error}") from error


def build_scale_for(
    choice: DeviceChoice, baud: int, stale_after_seconds: float, protocol: str | None = None
) -> Scale:
    """The scale transport for a choice, reading the configured protocol (each scale gets its
    own parser); without one a Bluetooth scale reads opal_kg and a wired one weight_unit."""
    if choice.is_simulated:
        return SimulatedScale()
    if not choice.port:
        return UnconfiguredScale()
    parser = make_parser(protocol or default_protocol(choice.is_address))
    if choice.is_address:
        return BluetoothScale(choice.port, parser, stale_after_seconds=stale_after_seconds)
    return SerialScale(choice.port, baud, parser, stale_after_seconds=stale_after_seconds)


def build_printer_for(
    choice: DeviceChoice, label_language: str = "zpl", channel: int = RFCOMM_CHANNEL
) -> PrinterTransport:
    """The printer transport for a choice; a TSPL Bluetooth printer is asked for its status
    around each label (paper out, head open)."""
    if choice.is_simulated:
        return SimulatedPrinter()
    if not choice.port:
        return UnconfiguredPrinter()
    if choice.is_address:
        status = TSPL_STATUS_QUERY if label_language == "tspl" else None
        return BluetoothPrinter(choice.port, channel=channel, status_query=status)
    if is_serial_path(choice.port):
        return SerialPrinter(choice.port)
    return RawDevicePrinter(choice.port)


def build_scale(
    options: DeviceOptions, simulate: bool, stale_after_seconds: float
) -> Scale:
    choice = resolve_devices(options, simulate, True)[0]
    return build_scale_for(choice, options.scale_baud, stale_after_seconds)


def build_printer(options: DeviceOptions, simulate: bool) -> PrinterTransport:
    return build_printer_for(
        resolve_devices(options, True, simulate)[1], options.label_language, options.printer_channel
    )


def run_tick_loop(service: StationService, server: IpcServer, stop: threading.Event) -> None:
    """Poll every 100 ms; one failed step must never stop weighing."""
    while not stop.wait(TICK_SECONDS):
        try:
            server.publish(service.tick().to_json())
        except Exception:
            LOGGER.exception("Tick failed")


def parse_arguments(arguments: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="packstation")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument(
        "--simulate", action="store_true", help="simulate the scale and the printer"
    )
    parser.add_argument("--simulate-scale", action="store_true", help="simulate only the scale")
    parser.add_argument(
        "--simulate-printer", action="store_true", help="simulate only the printer"
    )
    parser.add_argument("--socket", type=Path, help="override the interface socket path")
    return parser.parse_args(arguments)


def simulation_modes(args: argparse.Namespace) -> tuple[bool, bool]:
    """Whether the scale and the printer are simulated; --simulate means both."""
    return args.simulate or args.simulate_scale, args.simulate or args.simulate_printer


def ensure_printer_mode(store: CartonStore, simulate_printer: bool) -> None:
    """Refuse to change between real and simulated printing while labels are still unprinted.

    A simulated printer would report success for cartons whose real label was never printed.
    """
    mode = "simulated" if simulate_printer else "real"
    remembered = store.get_metadata("printer_mode")
    has_unprinted = store.oldest_unprinted_carton() is not None
    if has_unprinted and remembered != mode and (remembered or simulate_printer):
        raise SystemExit(
            f"Refusing to start with a {mode} printer: the database still has unprinted"
            f" cartons from the {remembered or 'previous'} printer. Print or skip those labels"
            " first, or start from a fresh database."
        )
    store.set_metadata("printer_mode", mode)


def main(arguments: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)
    args = parse_arguments(arguments)
    try:
        config = StationConfig.from_file(args.config)
    except ValueError as error:
        raise SystemExit(f"Invalid configuration: {error}") from error
    try:
        devices = DeviceOptions.from_file(args.config)
    except ValueError as error:
        raise SystemExit(f"Invalid configuration: {error}") from error
    if devices.scale_protocol is not None and devices.scale_protocol not in PROTOCOLS:
        raise SystemExit(
            f"Invalid configuration: scale_protocol {devices.scale_protocol!r} is not one of"
            f" {', '.join(PROTOCOLS)}"
        )
    simulate_scale, simulate_printer = simulation_modes(args)
    scale_choice, printer_choice = resolve_devices(devices, simulate_scale, simulate_printer)
    store = CartonStore(config.db_path, station_code=config.station_code)
    ensure_printer_mode(store, printer_choice.is_simulated)
    # The service is built below; the worker reads its telemetry only once it runs.
    worker = SyncWorker(store, config, telemetry=lambda: {**service.telemetry(), **read_health()})

    def make_scale(choice: DeviceChoice) -> Scale:
        return build_scale_for(
            choice, devices.scale_baud, config.scale_stale_after_s, devices.scale_protocol
        )

    def make_printer(choice: DeviceChoice) -> PrinterTransport:
        return build_printer_for(choice, devices.label_language, devices.printer_channel)

    service = StationService(
        config,
        make_scale(scale_choice),
        make_printer(printer_choice),
        store,
        options=RuntimeOptions(
            devices.label_language,
            allow_simulation=scale_choice.is_simulated,
            simulated_devices=frozenset(
                device
                for device, allowed in ((SCALE, simulate_scale), (PRINTER, simulate_printer))
                if allowed
            ),
        ),
        online_probe=lambda: worker.last_attempt_succeeded is not False,
        config_refresher=worker.pull_config_now,
        devices=DeviceSetup(
            scale=scale_choice,
            printer=printer_choice,
            build_scale=make_scale,
            build_printer=make_printer,
            config_path=args.config,
            bluetooth=BluetoothControl(),
        ),
    )
    server = IpcServer(args.socket or Path(devices.socket_path), service.handle_command)
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    threading.Thread(target=worker.run_forever, daemon=True).start()
    server.start()
    try:
        run_tick_loop(service, server, stop)
    finally:
        worker.stop()
        server.stop()


if __name__ == "__main__":
    main()
