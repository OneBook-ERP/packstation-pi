# Architecture

How the station is built, what happens to one carton, what happens when things fail, and what
every setting means. Verified against the code in `src/packstation/` at the time of writing
(1229 tests pass).

## Overview

```
 Scale (Bluetooth or serial) --+
                               +--> packstation.service --> SQLite (station.db)
 Printer (Bluetooth/USB) <-----+       |        ^               |
                                       |        |               v
                         Unix socket   v        |         sync worker --HTTP--> ERPNext
                       packstation-ui.service   |        (thread, backoff)       (ob_packstation API)
                       (PySide6 touch screen) --+
```

Two processes, both systemd **user** units (no sudo): `packstation.service` and
`packstation-ui.service`. The UI restarts within 2 seconds if it crashes (`Restart=always`).
The service does the same. The service is started at login of the user (`WantedBy=default.target`
and enabled); the UI is started by an autostart line in the labwc session, so it needs the
graphical session.

## Components

| Component | Code | What it does |
|---|---|---|
| Entry point | `__main__.py` | Reads config, builds the scale, printer, store, service and sync worker, runs a 100 ms tick loop. A failed tick is logged and never stops the loop. |
| Station service | `service.py` | Owns all state and devices. Reads the scale, runs the counter, opens and closes cartons, renders and prints labels, tracks device and login state, answers UI commands. |
| Weighing state machine | `weighing.py` | Judges each reading (see below). |
| IPC socket | `ipc.py` | Line-delimited JSON over a Unix socket. The service pushes the state (when it changes, and at least every second); the UI sends one command per line. Slow commands (device scan, pairing, config refresh, device test) are answered alongside later commands, so they never hold up the rest. |
| Store | `store.py` | SQLite in WAL mode with full synchronous writes. |
| Sync worker | `sync.py` | Background thread: pushes cartons, label results and reprints, pulls item config and operators. |
| Label rendering | `printing/label.py`, `tspl.py`, `zpl.py`, `preview.py` | One layout in millimetres, rendered as TSPL or ZPL, plus a PNG preview. |
| Printer transports | `printing/transport.py` | Raw USB device, serial, Bluetooth (RFCOMM), simulated, unconfigured. |
| Scale transports | `scale/serial_scale.py`, `simulated.py`, `protocols/` | Wired serial, Bluetooth, simulated, plus line parsers. |
| Devices and pairing | `devices.py` | Choices, validation, port lists, saving the choice into config.json, Bluetooth scan and pairing through `bluetoothctl`. |
| Login | `operators.py` | Cached operator list, PIN and badge checks, lockout, idle lock. |
| UI | `ui/` | Screens: counter, packets, item picker, devices, login, label flow and animation. |
| Seeding | `seed.py` | Writes an item into the local cache so a demo works without ERPNext. |

## The local store (SQLite)

File: `db_path` in config. Mode 600 (also for the `-wal` and `-shm` files).

| Table | Holds |
|---|---|
| `cartons` | One row per carton: code (unique), item, target and tolerance at that time, packs per carton, status (open, closed, void), partial flag, open/close/print times, reprint count, synced flag, sync failure status and body, label skip details, operator and closer ids, label result the ERP acknowledged. |
| `packs` | One row per accepted pack: carton, weight in grams, time. Written the moment the pack is accepted. |
| `reprints` | One row per reprint, with the operator. |
| `item_config` | Key and value cache of the default item and the item list pulled from ERPNext. |
| `metadata` | Small facts: whether the printer mode is real or simulated, when config and operators were last pulled, notices. |
| `item_switches` | Journal of product switches. |
| `operators` | Cached operator list: id, name, role, PIN salt, iterations and hash, badge hash. No PIN or badge code. |
| `operator_lockouts` | Wrong-PIN counts and lock times, kept across restarts. |
| `operator_events` | Journal: login, lockout, rejected PIN, auto lock, handover of an open carton, void, skipped label, item switch, operator removed. |

## Weighing state machine

`weighing.py`, class `PackCounter`. Per reading it returns one state:

| State | Meaning |
|---|---|
| empty | Under 50 g on the platform. |
| too_light / too_heavy | Outside target plus or minus tolerance. Shows the difference in grams. |
| in_range | Inside the window, hold not finished. |
| accepted | A pack was counted. |
| carton_full | Enough packs. Close the carton. |
| scale_unavailable | No fresh reading. Nothing is counted. |

Rules, as built:

- A pack counts only after the weight stays in range for a 1 second hold.
- The hold must be steady: all readings within a band (`scale_stable_band_g`, default 10 g, never
  more than half the tolerance) and no drift between the first and second half. A moving weight
  restarts the hold.
- The pack is recorded at the mean weight of the hold.
- After a pack is accepted, the platform must go empty before the next pack counts.
- Target and tolerance must be sane: tolerance above 0 and below the target.

The service wraps this: nothing is counted while the screen is locked (login required), while a
label is unprinted, or while the item settings are invalid.

## Printing

- The label content: carton code (big and as a QR code), item name, quantity in pieces, pack
  count, PARTIAL when partial, total weight, closed time, and the operator name only if
  `label_show_operator` is on.
- Under 50 mm wide or 30 mm high a compact layout is used. 50x25 mm uses the compact layout.
- `label_language` picks `tspl` or `zpl` (default `zpl`). The Helett needs `tspl`.
- For a TSPL Bluetooth printer the station asks the printer for its status byte around each
  label (head open, out of paper, paper jam, paused) and stops with a readable reason.
- A carton counts as unprinted from the moment it closes. Packing is blocked until its label
  printed, or a supervisor records "labelled by hand" with a reason. Reprint prints the same
  code again and is counted and synced.
- The station refuses to start with a real printer while the database holds unprinted cartons of
  a simulated printer, and the reverse (a simulated printer would report success for labels that
  never existed).

## Devices, pairing and transports

| | Choices | Notes |
|---|---|---|
| Scale | serial (RS-232 or USB serial), bluetooth, simulated | Bluetooth scale reads the `opal_kg` protocol (a bare weight in kg per line). Wired uses `weight_unit` (a labelled line). Set `scale_protocol` to override. A reading older than `scale_stale_after_s` is withheld. A Bluetooth scale that is silent for 2 s is reconnected. |
| Printer | usb, bluetooth, simulated | Bluetooth is by the printer's classic address, RFCOMM channel 1 by default. Only the classic address works, not the LE one. |

The Devices screen lists ports, scans Bluetooth (about 8 s), pairs a chosen device through
`bluetoothctl` (a PIN keypad on screen if the device asks), tests a device and saves the choice
into `config.json` atomically (written beside the old file, synced, renamed). Only patterns that
name serial, USB printer or RFCOMM devices are accepted, so the UI cannot point the station at
arbitrary files. A saved "simulated" choice is ignored unless the service was started with the
matching `--simulate` flag.

A printer reached by Bluetooth address shows "searching - Not tested yet" after each service
restart until the first successful print or Test. This is expected, not a fault.

## Operator login

- The login screen shows a tile per operator the ERP allows at this station. Tap a name, enter 4
  to 6 digits on the on-screen keypad. Or scan a badge.
- The ERP sends salted PBKDF2-SHA256 hashes. The station checks in constant time and works
  offline from the cache.
- 5 wrong PINs in a row lock that operator for 60 seconds, including wrong PINs typed to confirm
  a supervisor action. 10 unknown badge scans within 60 seconds pause badge login for 60 seconds
  (PIN login still works). Counts survive a restart.
- The screen locks after `auto_lock_minutes` without a touch on the screen or an accepted pack (default 15).
- If someone else logs in while a carton is open, the carton is taken over and the handover is
  journalled.
- With `login_required` off the station behaves as before: no login, supervisor actions need no
  confirmation.
- Without cached operators and with login required, the screen shows "No operators loaded -
  connect to ERP once".
- Supervisor-only actions: switch item, mark a label as done by hand. Void of the open carton
  needs only a reason (stored in the journal).

## Data flow of one carton

1. Login (if required). The item and its target come from the cache of `get_station_config`.
2. The operator puts a pack on the scale. After a steady 1 s in range, the pack is accepted and
   written to `packs` at once.
3. The operator lifts it off. Repeat until the carton is full (or the operator closes early: a partial carton).
4. Close: the carton gets `closed_at`, the operator, and its code (made when the carton was
   opened: station code, a dash, ten characters).
5. The label is rendered and sent to the printer. Success sets `printed_at`. Failure shows the
   reason and keeps the carton; Retry, reprint or skip with a supervisor.
6. The sync worker (every 10 s when due) posts the closed carton with `receive_carton`. On 200
   it is marked synced.
7. After the carton exists in the ERP, the label result is sent with `update_label`, and any
   reprints with `update_reprint`.
8. ERPNext (the other repo) turns the carton into reporting and stock.

Posting again is safe: the ERP dedupes on the carton code.

## Failure behaviour

| Failure | What happens |
|---|---|
| Network or ERPNext down | Weighing, closing and printing go on. Cartons queue in SQLite. The top bar shows "N waiting to sync". Retries back off from 5 s to 300 s and resume by themselves. Item and operator caches stay in use. |
| ERP rejects a carton (other 4xx) | That carton is quarantined and shown as "need attention". Others continue. |
| ERP app older than the station | `update_label` 404 is logged once; label results wait. Operator list without `get_station_operators` keeps the cache. Upgrade the ERP app first. |
| Printer down or reports a fault | Carton stays closed and unprinted. The screen shows the reason. Packing is blocked until printed or skipped by a supervisor. Nothing is lost. |
| Scale down or cable pulled | The reading goes stale within `scale_stale_after_s`, the screen says the scale is unavailable and nothing is counted. A Bluetooth scale reconnects by itself. |
| UI crash | The service keeps running and keeps state. systemd restarts the UI within 2 s. |
| Service crash | systemd restarts it within 2 s. It resumes the open carton from the database with only the remaining packs, and the oldest unprinted carton is the one still to print. |
| Power loss | Writes are durable (WAL, full sync), so closed packs and cartons survive. A half-built carton resumes. A label that was mid-print may need a look and a reprint. The SD card itself is not protected (no read-only filesystem yet). |
| Invalid item data from the ERP | Refused, cached item kept, error logged. |

## config.json reference

Path on the Pi: `~/packstation/config.json`, mode 600. Read once at start; restart
`packstation.service` after a change. Invalid values stop the service with
"Invalid configuration" and the reason. Keys marked "device" are read by `DeviceOptions`, the
rest by `StationConfig`. Unknown keys are ignored.

| Key | Default | Meaning |
|---|---|---|
| `station_code` | required | Short code, prefix of every carton code (example `S01`). |
| `erp_url` | required | ERPNext base URL. The shipped example is `http://127.0.0.1:1`, unreachable on purpose. |
| `api_key`, `api_secret` | required | ERP API credentials of this station (see Security). |
| `db_path` | required | SQLite file. |
| `scale_stale_after_s` | 0.5 | Reading age after which it is withheld. Above 0, below the 1 s hold. |
| `scale_stable_band_g` | 10 | Steadiness band of the hold, 1 to 50 g (also capped at half the tolerance). |
| `login_required` | false in code, true in the shipped example | Operator login on or off. Must be true or false. |
| `auto_lock_minutes` | 15 | Idle lock, 0 to 720, 0 means never. |
| `label_show_operator` | false | Print the operator name on the label. |
| `reduce_motion` | false | Less animation on the screen. |
| `label_width_mm` | 100 | One label's width, 25 to 120. |
| `label_height_mm` | 75 | One label's height, 20 to 300. |
| `label_columns` | 1 | Labels across the roll, 1 to 4. The same label prints in each. |
| `label_column_pitch_mm` | label width + 2 | Left edge to left edge. |
| `label_margin_left_mm` | 1 | Roll edge to first label, 0 to 10. Not used with 1 column unless a row width is set. |
| `label_row_width_mm` | margins + columns | TSPL page width, at most 120. |
| `label_row_gap_mm` | 3 | Gap between rows (TSPL GAP), 0 to 10. 0 means continuous media. Must match the roll. |
| `label_density` | 8 | Darkness, 0 to 15. |
| `label_speed` | 4 | Print speed, 1 to 6 inch per second. |
| `label_direction` | 0 | TSPL direction, 0 or 1 (1 is rotated 180 degrees). |
| `label_head_width_mm` | 104 | Printable width of the head, 25 to 120. The station refuses a row wider than this. The H30C Pro's real value is not verified. |
| `label_language` (device) | `zpl` | `tspl` or `zpl`. Use `tspl` for the Helett. |
| `scale_kind` (device) | unset | `serial`, `bluetooth` or `simulated`. Written by the Devices screen. |
| `scale_port` (device) | unset | Serial path or Bluetooth address. |
| `scale_baud` (device) | 9600 | Serial speed (wired only). |
| `scale_protocol` (device) | by link | `opal_kg` or `weight_unit`. |
| `printer_kind` (device) | unset | `usb`, `bluetooth` or `simulated`. |
| `printer_port` / `printer_path` (device) | unset | Bluetooth address or serial path / USB device node such as `/dev/usb/lp0`. |
| `printer_channel` (device) | 1 | RFCOMM channel, 1 to 30. |
| `socket_path` (device) | `/run/packstation/ui.sock` | The systemd units pass `--socket` instead, under `$XDG_RUNTIME_DIR/packstation/`. |

The example `deploy/config.example.json` ships `station_code` S01, a 100x75 mm label, ZPL, and
placeholder credentials. A fresh install copies it (with the path fixed) only if no config exists.

## Security notes

| Item | Where and how protected |
|---|---|
| ERP API key and secret | In plain text in `config.json`. The installer sets mode 600. Anyone with the Pi's user or its SD card can read them. Use one API user per station with only the rights it needs, so one can be revoked alone. Log lines have credentials stripped. |
| PINs | Never stored on the Pi and never logged. The ERP hashes them (salted PBKDF2-SHA256) and sends the hash. |
| Badge codes | Same: only a hash is cached. One site-wide badge salt, so a scan needs one hash and is compared against every operator. |
| `station.db` | Mode 600 (with its WAL files). Holds operator hashes, cartons, and the ERP sync state. |
| UI socket | Directory mode 700, socket mode 600, under the user's runtime directory. |
| Device choices | Limited by pattern; the UI cannot name arbitrary files. |
| Network | Plain `http` is used in the dev setup. Production should use `https` with the fixed Onebook URL. Nothing here enforces https. |
| Screen sharing | See [operations.md](operations.md). The VNC password lives outside any repository. |
| Telemetry | Only the number of waiting cartons, the scale and printer state words, and the software version go with each config pull. No ports, reasons or operator names. |
