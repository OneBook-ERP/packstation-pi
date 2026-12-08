import argparse
import json
import logging
import re
import signal
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from packstation.config import StationConfig
from packstation.ipc import IpcServer
from packstation.printing.transport import (
    PrinterTransport,
    RawDevicePrinter,
    SerialPrinter,
    SimulatedPrinter,
)
from packstation.scale.base import Scale, ScaleReading
from packstation.scale.serial_scale import SerialScale
from packstation.scale.simulated import SimulatedScale
from packstation.service import RuntimeOptions, StationService
from packstation.store import CartonStore
from packstation.sync import SyncWorker

LOGGER = logging.getLogger("packstation")
TICK_SECONDS = 0.1
DEFAULT_SOCKET_PATH = "/run/packstation/ui.sock"
WEIGHT_PATTERN = re.compile(rb"(-?\d+(?:\.\d+)?)\s*(kg|g)\b", re.IGNORECASE)


@dataclass(frozen=True)
class DeviceOptions:
    scale_port: str | None = None
    scale_baud: int = 9600
    printer_path: str | None = None
    printer_port: str | None = None
    label_language: str = "zpl"
    socket_path: str = DEFAULT_SOCKET_PATH

    @classmethod
    def from_file(cls, path: Path) -> "DeviceOptions":
        """Read the optional device settings from the same configuration file."""
        known = cls.__dataclass_fields__
        values = json.loads(Path(path).read_text())
        return cls(**{name: value for name, value in values.items() if name in known})


def parse_weight_line(line: bytes) -> ScaleReading | None:
    """Read a line such as 'ST,GS, 1.012 kg' as grams; unstable lines contain US."""
    match = WEIGHT_PATTERN.search(line)
    if match is None:
        return None
    grams = float(match.group(1)) * (1000 if match.group(2).lower() == b"kg" else 1)
    return ScaleReading(round(grams), b"US" not in line, time.monotonic())


def build_scale(
    options: DeviceOptions, simulate: bool, stale_after_seconds: float
) -> Scale:
    if simulate:
        return SimulatedScale()
    if not options.scale_port:
        raise SystemExit("scale_port is required in the configuration file")
    return SerialScale(
        options.scale_port,
        options.scale_baud,
        parse_weight_line,
        stale_after_seconds=stale_after_seconds,
    )


def build_printer(options: DeviceOptions, simulate: bool) -> PrinterTransport:
    if simulate:
        return SimulatedPrinter()
    if options.printer_path:
        return RawDevicePrinter(options.printer_path)
    if options.printer_port:
        return SerialPrinter(options.printer_port)
    raise SystemExit("printer_path or printer_port is required in the configuration file")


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
    devices = DeviceOptions.from_file(args.config)
    simulate_scale, simulate_printer = simulation_modes(args)
    store = CartonStore(config.db_path, station_code=config.station_code)
    ensure_printer_mode(store, simulate_printer)
    worker = SyncWorker(store, config)
    service = StationService(
        config,
        build_scale(devices, simulate_scale, config.scale_stale_after_s),
        build_printer(devices, simulate_printer),
        store,
        options=RuntimeOptions(devices.label_language, allow_simulation=simulate_scale),
        online_probe=lambda: worker.last_attempt_succeeded is not False,
        config_refresher=worker.pull_config_now,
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
