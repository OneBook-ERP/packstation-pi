#!/usr/bin/env python3
"""Set the simulated scale weight over the station socket: sim_weight.py 4500 or --sweep."""

import argparse
import json
import os
import socket
import time
from pathlib import Path

SWEEP_STEP_G = 100
SWEEP_PEAK_G = 4500
SWEEP_STEP_SECONDS = 0.15


def default_socket_path() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR", "/run/user/1000")) / "packstation" / "ui.sock"


def send_weight(connection: socket.socket, grams: int) -> None:
    """Send one sim_weight command; the service pushes state lines we do not need to read."""
    connection.sendall(json.dumps({"cmd": "sim_weight", "grams": grams}).encode() + b"\n")


def sweep(connection: socket.socket) -> None:
    """Ramp from 0 up to the peak and back down to 0."""
    ramp = range(0, SWEEP_PEAK_G + SWEEP_STEP_G, SWEEP_STEP_G)
    for grams in [*ramp, *reversed(ramp)]:
        send_weight(connection, grams)
        time.sleep(SWEEP_STEP_SECONDS)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("grams", type=int, nargs="?", help="weight to show on the scale")
    parser.add_argument("--sweep", action="store_true", help="ramp 0 -> 4500 -> 0 grams")
    parser.add_argument("--socket", type=Path, default=default_socket_path())
    args = parser.parse_args()
    if args.grams is None and not args.sweep:
        parser.error("give a weight in grams or --sweep")
    with socket.socket(socket.AF_UNIX) as connection:
        connection.connect(str(args.socket))
        if args.sweep:
            sweep(connection)
        else:
            send_weight(connection, args.grams)
        time.sleep(0.2)


if __name__ == "__main__":
    main()
