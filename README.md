# packstation

A weigh-and-pack station for a Raspberry Pi: it weighs each pack on a scale, tells the operator to add or remove pieces until it is in range, counts packs into a carton, and prints a label with a unique code when the carton closes. The label is the proof of quantity for disputes. Cartons are sent to ERPNext when the network allows. Weighing and printing never wait for the internet.

The ERPNext side (Pack Station, Carton, Pack Operator and the station API) is the companion app [ob-packstation](https://github.com/OneBook-ERP/ob-packstation).

![Closing a carton, then printing and labelling it](docs/img/close-and-print.gif)

*Close and print: the box closes, the label slides out of the printer, then "Label printed". Reprint plays the same slide-out. Frames are rendered from the real operator app at 800x480; it runs at about 60 frames per second on a Pi 4.*

## Screens

All screens are 800x480 renders of the real operator app (the login screens are 1024x600) with demo data.

| | |
|---|---|
| ![Counter, nothing on the scale](docs/img/01-counter-empty.png) **Counter.** Live weight, target and tolerance, and the instruction (add or remove pieces). | ![Packs counted](docs/img/02-counter-packs.png) **Packs counted.** Packet table with total packets, total weight and pieces. |
| ![Carton closed](docs/img/03-carton-closed.png) **Carton closed.** The label code is shown in large text. Packing is blocked until the label is printed. | ![Item picker](docs/img/04-item-picker.png) **Item picker.** Switch product only between cartons. |
| ![Confirm item switch](docs/img/05-item-switch-confirm.png) **Confirm a switch** with the new target and tolerance. | ![Devices](docs/img/06-devices-setup.png) **Devices.** Connect the scale and the printer (USB serial, Bluetooth or simulated), test and reconnect. |
| ![Login](docs/img/07-login.png) **Login.** Tap a name, or scan a badge. | ![PIN entry](docs/img/08-login-pin.png) **PIN entry.** Keypad on the screen, lockout after 5 wrong PINs. |
| ![Closing](docs/img/09-closing.png) **Closing** the carton. | ![Printing](docs/img/10-printing.png) **Printing** a label with its preview. |
| ![Printed](docs/img/11-printed.png) **Printed.** Stick it on the carton. | |

## How it fits together

- `packstation.service` is the headless station service: weighing state machine, SQLite store, label rendering (ZPL and TSPL), printer and scale transports, and the sync worker that posts cartons to ERPNext (idempotent, with backoff).
- `packstation-ui.service` is the PySide6 operator app. It talks to the service over a local Unix socket, so a UI crash never stops weighing.
- Both run as systemd **user** units on Raspberry Pi OS. Installing needs no sudo.

## Quick start (Pi, demo without a scale)

```bash
cd station
./deploy/install.sh --simulate
# A new config has operator login on, and the simulator demo has no operators: turn it off.
sed -i 's/"login_required": true/"login_required": false/' ~/packstation/config.json
# No ERPNext either: seed the item to weigh (use the real ERPNext item code if you have one).
~/packstation/venv/bin/python -m packstation.seed --config ~/packstation/config.json \
    --code "DEMO-4500" --item "Demo pack 4.5 kg" --target 4500 --tolerance 100 --packs 10
systemctl --user restart packstation.service
python3 ~/packstation/sim_weight.py 4500   # a pack on the platform; it counts after the hold
python3 ~/packstation/sim_weight.py 0      # lift it off before the next pack
```

Without `"login_required": false` the screen stays locked ("No operators loaded - connect to ERP
once"). The default `erp_url` (`http://127.0.0.1:1`) is unreachable on purpose: offline that is
fine, the top bar just counts the cartons waiting to sync.

The full steps (seeding an item, ERPNext connection, several items, operator login, devices, labels, troubleshooting) are in [docs/demo-runbook.md](docs/demo-runbook.md).

## Develop

```bash
uv venv && uv pip install -e ".[dev]"
.venv/bin/pytest -q
ruff check src deploy tests
```

## Status

Runs on a Raspberry Pi 4 (800x480 touch display) with the real OPAL004 Bluetooth scale and the Helett H30C Pro Bluetooth printer (TSPL, 35 x 25 mm labels three across: one carton prints a row of three identical labels, see `docs/img/label-35x25-3up.png`). The printer link and TSPL were checked on the Pi; a printed label is not verified yet: the loaded roll is not direct thermal and prints blank (see the runbook). Still to do: the RS-232 scale protocol parser. Dashboard and Dispatch tabs are not part of this project yet.
