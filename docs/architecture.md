# Architecture

How the station is built, what happens to one carton, what happens when things fail, and what
every setting means. Verified against the code in `src/packstation/` at the time of writing
(1417 tests pass).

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
| `cartons` | One row per carton: code (unique), item, target and tolerance at that time, packs per carton, status (`open`, `weighing`, `closed`, `voided`), partial flag, open/close/print times, reprint count, synced flag, sync failure status and body, label skip details, operator and closer ids, label result the ERP acknowledged, and the box weigh columns (see below). |
| `packs` | One row per accepted pack: carton, weight in grams, time. Written the moment the pack is accepted. |
| `reprints` | One row per reprint, with the operator. |
| `item_config` | Key and value cache of the default item and the item list pulled from ERPNext. |
| `metadata` | Small facts: whether the printer mode is real or simulated, when config and operators were last pulled, notices. |
| `item_switches` | Journal of product switches. |
| `operators` | Cached operator list: id, name, role, PIN salt, iterations and hash, badge hash. No PIN or badge code. |
| `operator_lockouts` | Wrong-PIN counts and lock times, kept across restarts. |
| `operator_events` | Journal: login, lockout, rejected PIN, auto lock, handover of an open carton, void, close early, box override, skipped label, item switch, operator removed. |

### Box weigh columns of `cartons`

Added to an existing database at start (`ADDED_COLUMNS`); a row from before the upgrade has NULL in
all of them and reads as "box weigh off, default holds, not box weighed".

| Column | Type | Meaning |
|---|---|---|
| `packing_weight_g` | REAL | Packing weight of the item, copied when the carton opens. |
| `box_tolerance_g` | REAL | Box tolerance of the item, copied when the carton opens. NULL or 0 means box weigh off for this carton. |
| `pack_hold_s`, `box_hold_s` | INTEGER | Pack and box hold in seconds, copied when the carton opens. NULL reads as 10 and 3. |
| `expected_gross_g` | REAL | Sum of the rounded pack weights plus `packing_weight_g`, set when the box step begins. |
| `weigh_started_at` | TEXT | When the box step began. |
| `gross_weight_g` | REAL | The box reading that was accepted. NULL means the box was not weighed. |
| `box_weighed_at` | TEXT | When the box was accepted. |
| `box_override` | INTEGER, default 0 | 1 when a supervisor accepted a box outside its window. |
| `override_reason`, `override_supervisor` | TEXT | The reason and the supervisor's operator id (NULL id when login is off). |

The net weight is not stored. It is always the sum of the rounded pack weights (what the ERP calls
`total_weight_grams`). The label prints `gross_weight_g` when the box was weighed, else the net, so a
carton from before the upgrade reprints exactly as it did. The item cache also gains
`packing_weight_g`, `box_tolerance_g`, `pack_hold_s` and `box_hold_s` (defaults 0, 0, 10, 3), so a cache
written before the upgrade reads with box weigh off.

## Weighing state machine

`weighing.py`. `PackCounter` judges packs and `BoxWeigher` judges the closed box; both share the
steadiness rule (`SteadyHold`). `PackCounter`, per reading, returns one state:

| State | Meaning |
|---|---|
| empty | Under 50 g on the platform. |
| too_light / too_heavy | Outside target plus or minus tolerance. Shows the difference in grams. |
| in_range | Inside the window, hold not finished. |
| accepted | A pack was counted. |
| carton_full | Enough packs. Close the carton. |
| scale_unavailable | No fresh reading. Nothing is counted. |

Rules, as built:

- A pack counts only after the weight stays in range for the item's pack hold (default 10 seconds,
  1 to 60; the carton keeps the value it had when it opened).
- The hold must be steady: all readings within a band (`scale_stable_band_g`, default 10 g, never
  more than half the tolerance) and no drift between the first and second half. A moving weight
  restarts the hold.
- The pack is recorded at the mean weight of the hold.
- After a pack is accepted, the platform must go empty before the next pack counts.
- Target and tolerance must be sane: tolerance above 0 and below the target.

The service wraps this: nothing is counted while the screen is locked (login required), while a
label is unprinted, or while the item settings are invalid.

### Holds and defaults

| Setting | Source in the ERP | Default | Limits |
|---|---|---|---|
| Pack hold | Pack Item Standard `pack_hold_seconds`, else Pack Station Settings `default_pack_hold_seconds` | 10 s | 1 to 60 |
| Box hold | Pack Item Standard `box_hold_seconds`, else Pack Station Settings `default_box_hold_seconds` | 3 s | 1 to 30 |
| Packing weight | Pack Item Standard `packing_weight_grams` | 0 g | 0 to 20000 |
| Box tolerance | Pack Item Standard `box_tolerance_grams` | 0 = box weigh off | 0, or 10 to 2000 and below the lightest accepted pack (target minus tolerance) |

Holds are whole seconds. A key missing from an older ERP app reads as 10 s and 3 s (not the old 1 s),
packing weight 0 and box weigh off. The station checks the values again when it pulls the config:
an invalid default item refuses the pull and keeps the cache, an invalid extra item is left out.
`scale_stale_after_s` must stay above 0 and below 1 s, the shortest hold an item can have.

While a hold runs the status line counts down in whole seconds (rounded up) and a thin bar under it
fills; when the reading leaves the window or moves, the bar disappears and starts again from empty.

### Carton statuses

| Status | Meaning |
|---|---|
| `open` | Packs are being added. |
| `weighing` | All packs are in (or a supervisor closed early) and the closed box waits to be weighed. Only for an item whose box tolerance is above 0. The carton is the "current carton": it accepts no packs, is not printed and is not sent to the ERP. |
| `closed` | The carton has its closing time. With box weigh on this is the moment the box weight was accepted (or overridden). It is sent to the ERP, and its label prints. |
| `voided` | Cancelled by a supervisor. Never sent. |

```
open --last pack, or supervisor close early [box weigh on]--> weighing --box accepted or overridden--> closed
open --Close carton, or supervisor close early [box weigh off]--> closed
open or weighing --supervisor void--> voided
```

The pack that fills a box-weighed carton and the move to `weighing` (`expected_gross_g`,
`weigh_started_at`) are one write. Accepting the box writes `status`, `gross_weight_g`,
`box_weighed_at`, `closed_at`, `closed_by_id` and any override fields in one write, and only then is
the label sent. The tick that accepts the box hands the print to a thread, so the 100 ms loop is
not held by the printer. Config changes apply from the next carton.

### Box weigh (`BoxWeigher`)

Expected gross = net (sum of the accepted pack weights) + the item's packing weight. A partial
carton uses the same packing weight. The box is judged inside `weighing`:

| State | When | Operator text |
|---|---|---|
| `box_clear` | The platform has not read empty since the box step began (the last pack is still on it, or after a restart). | `Carton complete - clear the scale, close the box, then put the box on the scale` |
| `box_empty` | Under 50 g on the platform. | `Put the closed box on the scale` |
| `box_too_light`, `box_too_heavy` | Outside expected plus or minus the box tolerance. | `Box too light by N g - check the box and weigh again` (or heavy). When the reading is steady, a second line `Still wrong after checking? A supervisor can accept the box`, and the **Accept box (supervisor)** button appears. |
| `box_in_range` | Inside the window, hold running. | `Box OK - hold steady N s` with the hold bar |
| `box_accepted` | Hold complete inside the window. | The carton closes and the label prints. |
| `scale_unavailable` | No fresh reading. | `Scale not connected - box weigh waits for the scale - carton kept with N packs` |

Rules, as built:

- The window is `|reading - expected| <= box tolerance`. The grams shown are expected minus reading
  (positive means light).
- The platform must read under 50 g once after the box step begins before any box reading counts.
  This also applies after a restart (the box is lifted and put on again).
- The hold is steady by the pack rule, with the band at most half the box tolerance (at least 1 g).
  An unstable reading from the scale restarts the hold.
- Acceptance needs the last box hold of readings both steady and all inside the window. One reading
  outside restarts the acceptance clock, so flicker across the edge never accepts. The gross is the
  rounded mean of those readings.
- A steady reading outside the window is offered for a supervisor override (`steady_g`) until the
  reading moves.
- Lifting the box or losing the scale restarts the hold. Nothing is stored until acceptance or
  override.
- With login required, a locked screen does not judge the box; the carton is kept (`Log in to weigh
  the box - the carton is kept`) and the box is weighed afresh after login (lift and put on again).

The range line in the box step reads `Box 10.350 kg = packs 10.000 kg + packing 0.350 kg   (accept
10.300 - 10.400 kg)`, with `PARTIAL` appended for an early close. The state carries `waiting_since`;
the screen does not show it (not found in `ui/`).

### Supervisor override of a box

1. **Accept box (supervisor)** appears only while the box reading is steady and outside the window.
2. A reason picker offers four fixed buttons: `Different carton or cover used`, `Box damaged or
   wet`, `Packs re-checked by hand`, `Other - supervisor will explain`. (The service accepts any
   non-empty reason up to 200 characters; the station has no keyboard.)
3. A question: `Accept this box at 10.480 kg?` with the expected weight and the difference, and
   `The label will print 10.480 kg.`
4. The supervisor is confirmed (logged in as a supervisor, or PIN or badge in the overlay) and the
   command `accept_box` is sent with the reason, the confirmed weight and the supervisor.
5. The service uses its own current steady reading, not the screen's. It refuses with `The box is
   not steady on the scale - wait, then try again` when there is none, and `The weight changed -
   check the box and confirm again` when it differs from the confirmed weight by more than the
   steady band. A dead scale therefore cannot be overridden.
6. The carton closes at that reading with `box_override` 1, the reason and the supervisor, and the
   label prints that reading. The journal gets a `box_override` event (`reading 10480 g, expected
   10350 g (+-50 g): <reason>`) and the log a warning.

### Who may do what (checked in the service)

| Action (command) | Operator | Supervisor logged in | Operator with a supervisor's PIN or badge | Login off |
|---|---|---|---|---|
| Log in, log out, Refresh config, dismiss a notice, weigh packs and boxes | yes | yes | - | yes |
| Switch item between cartons (`select_item`) | yes | yes | - | yes |
| Close the full carton when box weigh is off (`close_carton`) | yes | yes | - | yes |
| Close early (`close_partial`) | no | yes | yes | yes |
| Void an open or weighing carton (`void`) | no | yes | yes | yes |
| Accept a wrong box (`accept_box`) | no | yes | yes | yes |
| Print a label that never printed (`reprint` when the carton has no `printed_at`) | yes | yes | - | yes |
| Reprint a label that already printed (`reprint`) | no | yes | yes | yes |
| Label done by hand (`skip_label`) | no | yes | yes | yes |
| Read-only device overview (`devices`, also on the login screen) | yes | yes | - | yes |
| Devices actions (`scan_devices`, `test_device`, `set_device`, `pairing_pin`, `pairing_cancel`) | no | yes | yes (the service accepts it; the screen only opens Devices for a logged-in supervisor) | yes |

With `login_required` off nothing is confirmed and journal entries carry no operator; the service logs
`Login is off: supervisor actions need no confirmation` once at start. The shipped example config has
login on. Close early, void and reprint of a printed label were open to operators before the box weigh
release. No screen edits label settings, holds or tolerances.

What an operator sees: the scale and printer icons stay in the top bar as status but open nothing;
**Connect device** and **Printer setup** are hidden and a device fault line ends with `- call a
supervisor`; Devices opens by itself at start only for a supervisor (or with login off). In-flow
supervisor buttons stay visible with the suffix `(supervisor)`: **Close early**, **Void carton**,
**Accept box**, **Reprint label**; a label that never printed shows **Print label**. A supervisor who
wants Devices logs in at the station; the open carton keeps its operator and the takeover is
journalled.

## Printing

- The label content: carton code (big and as a QR code), item name, quantity in pieces, pack
  count, PARTIAL when partial, total weight, closed time, and the operator name only if
  `label_show_operator` is on.
- Under 50 mm wide or 30 mm high a compact layout is used. 50x25 mm uses the compact layout.
- `label_language` picks `tspl` or `zpl` (default `zpl`). The Helett needs `tspl`.
- For a TSPL Bluetooth printer the station asks the printer for its status byte around each
  label (head open, out of paper, paper jam, paused) and stops with a readable reason.
- The WEIGHT on the label is the box reading when the box was weighed, else the sum of the pack
  weights. The wording and layout are the same either way (no GROSS or NET text).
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
  confirmation (also the new supervisor-only ones).
- Without cached operators and with login required, the screen shows "No operators loaded -
  connect to ERP once".
- Supervisor-only actions: close early, void, accept a wrong box, reprint a printed label, mark a
  label as done by hand, and the Devices actions (see the table under Weighing state machine).
  Switching item is open to operators.

## Data flow of one carton

1. Login (if required). The item and its target come from the cache of `get_station_config`.
2. The operator puts a pack on the scale. After a steady pack hold in range (10 s by default), the
   pack is accepted and written to `packs` at once.
3. The operator lifts it off. Repeat until the carton is full (or a supervisor closes early: a partial carton).
4. Close. If the item has a box tolerance above 0, the carton moves to `weighing`: the operator
   closes the box and puts it on the scale, and the carton closes by itself when the box holds
   steady inside its window for the box hold (or a supervisor accepts it). If box weigh is off,
   the operator presses **Close carton and print label**. Either way the carton gets `closed_at`,
   the operator, and its code (made when the carton was opened: station code, a dash, ten characters).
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
| ERP app older than the station | `update_label` 404 is logged once; label results wait. Operator list without `get_station_operators` keeps the cache. A config without the box keys gives box weigh off and holds of 10 s and 3 s. A carton sent with box data to an app that does not store it is still synced, but the box weight stays only on the Pi, and the station logs once `The ERP did not store the box weight (older ob_packstation app)`. Upgrade the ERP app first. |
| Printer down or reports a fault | Carton stays closed and unprinted. The screen shows the reason. Packing is blocked until printed or skipped by a supervisor. Nothing is lost. |
| Scale down or cable pulled | The reading goes stale within `scale_stale_after_s`, the screen says the scale is unavailable and nothing is counted. A Bluetooth scale reconnects by itself. |
| UI crash | The service keeps running and keeps state. systemd restarts the UI within 2 s. |
| Service crash | systemd restarts it within 2 s. It resumes the open carton from the database with only the remaining packs, and the oldest unprinted carton is the one still to print. |
| Power loss | Writes are durable (WAL, full sync), so closed packs and cartons survive. A half-built carton resumes. A label that was mid-print may need a look and a reprint. The SD card itself is not protected (no read-only filesystem yet). Between packs: the `open` carton resumes with its packs. After the last pack or during the box hold: a `weighing` carton returns with all its packs, the box step starts again from "clear the scale" (the box is lifted and put on again), no label. After the box was accepted but before or during the print: the carton is `closed` and unprinted, packing is blocked and **Print label** prints it with the stored box weight (a first print, not a reprint). Not tested on the Pi yet (unverified). |
| Carton stuck in `weighing` | The station shows only that carton; a supervisor can void it. It is not in the ERP until it closes. |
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
| `scale_stale_after_s` | 0.5 | Reading age after which it is withheld. Above 0, below 1 s (the shortest hold an item can have). |
| `scale_stable_band_g` | 10 | Steadiness band of the hold, 1 to 50 g (also capped at half the tolerance, and for a box at half the box tolerance). |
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
