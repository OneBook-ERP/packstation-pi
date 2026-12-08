#!/usr/bin/env python3
"""Time weight-set -> hold start -> pack counted through the station socket (simulate mode)."""

import argparse
import json
import socket
import statistics
import time
from pathlib import Path

REPETITIONS = 10
PACK_GRAMS = 4500
TIMEOUT_SECONDS = 10


def send(connection: socket.socket, **request) -> None:
    connection.sendall(json.dumps(request).encode() + b"\n")


def wait_for(reader, condition) -> tuple[float, dict]:
    """Read pushed states until the condition holds; return the arrival time and the state."""
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        message = json.loads(reader.readline())
        if "verdict" in message and condition(message):
            return time.monotonic(), message
    raise TimeoutError("state never reached")


def measure_pack(connection: socket.socket, reader) -> tuple[float, float, float]:
    """One pack: seconds to hold start, hold start to counted, and the total."""
    _, before = wait_for(reader, lambda state: state["verdict"] == "empty")
    sent_at = time.monotonic()
    send(connection, cmd="sim_weight", grams=PACK_GRAMS)
    held_at, _ = wait_for(reader, lambda state: state["hold_remaining_ms"] > 0)
    counted_at, _ = wait_for(reader, lambda state: state["pack_count"] > before["pack_count"])
    send(connection, cmd="sim_weight", grams=0)
    return held_at - sent_at, counted_at - held_at, counted_at - sent_at


def summarise(name: str, values: list[float]) -> str:
    return (f"{name}: min {min(values):.2f} s, median {statistics.median(values):.2f} s, "
            f"max {max(values):.2f} s")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, required=True)
    args = parser.parse_args()
    with socket.socket(socket.AF_UNIX) as connection:
        connection.connect(str(args.socket))
        reader = connection.makefile("rb")
        send(connection, cmd="sim_weight", grams=0)
        runs = [measure_pack(connection, reader) for _ in range(REPETITIONS)]
    for index, name in enumerate(("weight set to hold start", "hold start to counted", "total")):
        print(summarise(name, [run[index] for run in runs]))


if __name__ == "__main__":
    main()
