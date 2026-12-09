#!/usr/bin/env python3
"""Print live weights from a Bluetooth scale for a few seconds (read-only hardware smoke test).

    ~/packstation/venv/bin/python ~/packstation/source/deploy/scale_probe.py \
        --address 00:25:00:00:F3:A3 --seconds 10

It reads through the station's own transport and parser (BluetoothScale + scale_protocol), so
it shows what the station would see. It never pairs, trusts or removes a device. The scale
takes one RFCOMM connection at a time: stop the station first
(systemctl --user stop packstation.service). If the link is busy (EBUSY) it is released with
'bluetoothctl disconnect <address>' only when --release-link is given.
"""

import argparse
import itertools
import sys
import time

from packstation.devices import BLUETOOTH_ADDRESS
from packstation.printing.transport import RFCOMM_CHANNEL
from packstation.scale.protocols import OPAL_KG, PROTOCOLS, make_parser
from packstation.scale.serial_scale import BluetoothScale, release_with_bluetoothctl


def leave_link_alone(address: str) -> None:
    print(f"! The link to {address} is busy. Is packstation.service running? Stop it, or run"
          " again with --release-link.", file=sys.stderr)


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--address", required=True, help="scale Bluetooth address")
    parser.add_argument("--channel", type=int, default=RFCOMM_CHANNEL)
    parser.add_argument("--seconds", type=float, default=10.0)
    parser.add_argument("--protocol", choices=sorted(PROTOCOLS), default=OPAL_KG)
    parser.add_argument("--release-link", action="store_true",
                        help="on EBUSY run 'bluetoothctl disconnect <address>' and retry")
    options = parser.parse_args(arguments)
    address = options.address.upper()
    if not BLUETOOTH_ADDRESS.fullmatch(address):
        parser.error(f"{options.address!r} is not a Bluetooth address")

    lines = 0
    arrivals: list[float] = []
    line_parser = make_parser(options.protocol)

    def counting(line: bytes):
        nonlocal lines
        lines += 1
        arrivals.append(time.monotonic())
        return line_parser(line)

    scale = BluetoothScale(
        address, counting, channel=options.channel,
        release_link=release_with_bluetoothctl if options.release_link else leave_link_alone,
    )
    started = time.monotonic()
    readings: list[int] = []
    last_state = None
    try:
        while time.monotonic() - started < options.seconds:
            state = (scale.link_state, scale.last_error)
            if state != last_state:
                print(f"[{time.monotonic() - started:5.1f} s] link: {state[0]}"
                      + (f" - {state[1]}" if state[1] else ""))
                last_state = state
            reading = scale.read()
            if reading is not None:
                readings.append(reading.weight_g)
                steadiness = "stable" if reading.is_stable else "settling"
                print(f"[{time.monotonic() - started:5.1f} s] {reading.weight_g} g"
                      f" ({reading.weight_g / 1000:.3f} kg, {steadiness})")
            time.sleep(0.5)
    finally:
        scale.close()
    elapsed = time.monotonic() - started
    if not readings:
        print(f"No weight in {elapsed:.0f} s ({lines} lines received)")
        return 1
    gaps = [later - earlier for earlier, later in itertools.pairwise(arrivals)]
    longest = max(gaps[5:] or gaps or [0.0])  # the first lines can arrive as a buffered burst
    print(f"{lines} lines in {elapsed:.1f} s ({lines / elapsed:.1f} per second), longest gap"
          f" {longest * 1000:.0f} ms; last {readings[-1]} g, min {min(readings)} g,"
          f" max {max(readings)} g")
    return 0


if __name__ == "__main__":
    sys.exit(main())
