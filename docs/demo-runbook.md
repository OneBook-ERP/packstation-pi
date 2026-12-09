# Weigh-and-pack station demo runbook

## Install or upgrade on the Pi (no sudo)

From the Mac, copy the repository and run the installer on the Pi:

    ssh pi@<pi-address> 'mkdir -p packstation/source'
    rsync -a --delete pyproject.toml README.md src deploy pi@<pi-address>:packstation/source/
    ssh pi@<pi-address> 'cd ~/packstation/source && bash deploy/install.sh --simulate'

The same two commands upgrade a running station. The installer:

- creates `~/packstation/venv` and installs the package;
- writes `~/packstation/config.json` only when it is missing (mode 600), with operator login on
  (`"login_required": true` written explicitly, see "Operator login"); an existing config is never
  changed;
- installs the user units `packstation.service` (the weighing service, enabled) and
  `packstation-ui.service` (the operator app, `Restart=always`, restarts within 2 s of a crash);
- adds ONE line to `~/.config/labwc/autostart`, `systemctl --user start packstation-ui.service`
  followed by the marker comment `# managed by packstation install.sh`. Re-running replaces only
  that marked line (and the exact direct-launch line an older installer wrote); every other line
  in the file is left alone, including a display rotation line (for example
  `wlr-randr --output DSI-1 --transform 180`). The app is started by systemd, not by labwc, so it
  can only run inside the graphical session;
- reloads systemd and restarts both units, so an upgrade takes effect at once.

Give the installer the same simulation flags every time, because it rewrites the unit file:
`--simulate` simulates the scale and the printer, `--simulate-scale` and `--simulate-printer`
simulate one of them. Leave the flags out for real hardware and set `scale_port` and
`printer_path` in the config. A database that still holds unprinted cartons refuses to start
with a different printer mode (see "Printer and labels").

**Before upgrading a Pi with the Helett printer past 2e8be9e, two things:**
- The Helett 3-across row in "The real printer" section is 111 mm wide, but `label_head_width_mm`
  defaults to 104 mm. With that config the station REFUSES TO START ("Invalid configuration") and
  the line has no station. First confirm the printer's real printable width (from the manual, the
  seller's spec sheet or the SELFTEST page) and set `label_head_width_mm` to it, or move to 2
  columns.
- TSPL jobs now send `GAP <label_row_gap_mm> mm` (default 3 mm) instead of `GAP 0,0`, on every
  TSPL station, not only the Helett. A station on continuous paper must set
  `"label_row_gap_mm": 0` before the upgrade.

The default config points `erp_url` at `http://127.0.0.1:1` on purpose, so the station works
offline. Set the real `erp_url`, `api_key` and `api_secret` in `~/packstation/config.json`, then
`systemctl --user restart packstation.service`.

## Check against the dev ERPNext site

Do this BEFORE seeding anything, and start from a fresh database: cartons made while the station
was seeded with a made-up item cannot be matched to an ERPNext item later.

1. On `waorder.localhost` create one Pack Station (its item is the product the station packs,
   for example `Round 500ML T/T`) and an API user; bind the bench to the Mac's LAN address so
   the Pi can reach it.
2. Stop the service and remove any demo data:
   `systemctl --user stop packstation.service && rm -f ~/packstation/station.db*`.
3. Put `erp_url`, `api_key` and `api_secret` into `~/packstation/config.json` and start the
   service. The station pulls the item, target, tolerance and packs per carton from ERPNext;
   do not seed. Values that are not valid (packs per carton of 0, a tolerance of 0 or not below
   the target, a target of 0) are ignored with a log line and the last good config stays in use.
   ERPNext itself refuses such a tolerance on the Pack Station and its Items rows.
4. Run the packs, close the carton: one Carton with its Carton Pack rows appears and
   `lookup_carton` returns it as a guest. Its Label section shows Label Status "Printed" and the
   print time (or "Skipped" with the supervisor and the reason after "Label done by hand"); a
   carton synced before its label is done shows "Pending" until the station reports it.
5. Cut the Pi's network, close another carton (the label still prints, the screen shows
   "waiting to sync"), restore the network: exactly one new Carton arrives, no duplicate.

## ERPNext posting

ERPNext can turn each synced carton into stock: a Stock Entry per carton and a Serial No named
by the carton code. All of it happens in the ERPNext app (`ob_packstation`), after the carton has
synced. The app README's "Stock posting" section is the full guide.

- **What the station does:** the same as before. It syncs each closed carton once
  (`receive_carton`), and the reply is unchanged. A posting failure in ERPNext never refuses,
  delays or blocks a carton, so packing goes on.
- **What it does not do:** it posts no stock, picks no Work Order and knows nothing about
  posting. Posting has no setting, screen or log line on the station.
- **Nothing changes on the Pi:** there is no new config key, service or step. Builds from
  `b2939ea` on also send telemetry on the existing config pull: the unsynced backlog, the scale
  and printer state words, and the software version. An ERPNext app without telemetry ignores
  those values.
- **Upgrade order:** upgrade the ERPNext app before the stations (see the 417 note under
  "Printer and labels").
- **Where to look in ERPNext:**
  - The **Pack Station** entry on the ERPNext rail opens the **Packing** workspace, with cards,
    charts and reports.
  - The Carton form's Stock section shows the Stock Status, the Stock Entry, the Work Order,
    the Serial No and any error.
  - **Posting Exceptions** lists Failed and Held cartons, with Repost for managers.
  - **Station Health** shows last seen, the sync backlog, the device states and the version.
- Posting is off until a manager turns it on in Pack Station Settings. Cartons synced while it
  is off stay "Not Applicable" until a manager runs "Post existing cartons".

## Run the offline demo (no ERPNext)

A new config has operator login on (`"login_required": true`), and the offline demo has no
operators, so the screen would stay locked with "No operators loaded - connect to ERP once".
Turn login off first:

    sed -i 's/"login_required": true/"login_required": false/' ~/packstation/config.json

(or edit `~/packstation/config.json` by hand; a missing key also means off). Leave `erp_url` at
its default `http://127.0.0.1:1`: it is unreachable on purpose, the station works offline and the
top bar only counts the cartons waiting to sync.

Then seed the item the station should weigh. `--code` is required and must be the item code exactly
as it is in ERPNext, so the cartons stay valid if the station is connected later:

    cd ~/packstation
    venv/bin/python -m packstation.seed --config config.json --code "<ERPNext item code>" \
        --item "Round 500ML T/T" --target 500 --tolerance 10 --packs 24 --items-per-pack 100

`--items-per-pack` (default 1) is how many pieces one weighed pack holds; with ERPNext it comes
from the Pack Station's "Items per Pack". Each carton keeps the value it was opened with, and its
quantity is packs times items per pack: the screen shows "3 packs - 300 pieces", the label prints
"QTY: 300 pcs" and "PACKS: 3 x 100 - by weight check".

Upgrading to the quantity release: upgrade the ERPNext app and the station together (ERPNext refuses
cartons without `items_per_pack` and `qty`; the station queues and retries them). Close or void any
open carton first: a carton opened before the upgrade counts 1 item per pack, so if the product
really holds more per pack its quantity would be too low (ERPNext adds a review note when the
station's Items per Pack differs). Cartons closed before the upgrade also count 1 per pack.

### Several items (product switching)

A Pack Station's item and settings are its default. Further items go in the Pack Station's
"Items" table (item, target, tolerance, packs per carton, items per pack, enabled); each row is
checked like the station itself (target above 0, tolerance above 0 and below the target, counts
above 0, each item once, the Item must exist). Without ERPNext, list a second item with `--add`
(the default stays; seeding without `--add` replaces the default and keeps the added items):

    venv/bin/python -m packstation.seed --config config.json --add --code "<ERPNext item code>" \
        --item "Plastic Container Rect 750ML W/T" --target 3800 --tolerance 80 --packs 12 \
        --items-per-pack 50

With more than one item the top bar shows the active item; tap it, pick an item, confirm
"Switch to <item>? Target 3.800 kg +- 0.080". Switching works only between cartons: while a carton is
open or a label waits, the button says "Finish the carton to switch" / "Print the label to switch".
The choice survives a restart and each switch is logged (journal line "Active item changed from
X to Y", and the `item_switches` table: time, old item, new item). Every carton keeps the item and
settings it was opened with. A config refresh never changes the chosen item; if the item is
removed or disabled in ERPNext, the station keeps it until the carton boundary, then falls back to
the default and says so under the target line. The notice stays until the first carton of the
default item closes, or until the operator taps it ("tap to hide"). Over the socket: `{"cmd": "select_item", "item": "<code>"}`.

After seeding, restart the service:

    systemctl --user restart packstation.service
    systemctl --user status packstation.service packstation-ui.service

The operator app is started at desktop login by the autostart line and kept alive by systemd.
To start it now from an SSH shell: `systemctl --user start packstation-ui.service`.

Drive the simulated scale from SSH (the scale is unavailable until the first command):

    python3 ~/packstation/sim_weight.py 500      # set a weight in grams, a pack counts after the hold
    python3 ~/packstation/sim_weight.py 0        # lift the pack
    python3 ~/packstation/sim_weight.py --sweep  # ramp 0 -> 4500 -> 0 g

Count a full carton: set the target weight, wait 2 s, set 0, repeat; then press "Close carton and
print label" on the screen. Screenshot: `grim /tmp/shot.png`.

Timing measured on the Pi 4 (`deploy/measure_latency.py`, 10 packs, simulate mode): the weight is
seen at the next 100 ms tick (0.10 s), the 1.0 s hold then runs, and the pack is counted
1.11 s after the weight was set (max 1.13 s). The database commits cost 4-11 ms. A weight
held for less than about 1.2 s does not count as a pack, so wait 2 s for margin. The helper
needs a service started with `--simulate-scale` (or `--simulate`) and a socket path, for example:

    venv/bin/python ~/packstation/source/deploy/measure_latency.py \
        --socket /run/user/1000/packstation/ui.sock

(this counts real packs into the live carton; point it at a throwaway service for a clean test).

## Operator login

Every new station requires a login: the installer writes `"login_required": true` into a new
config. A config without the key (a station upgraded from before login) keeps working without a
login, so an upgrade never stops the line; add `"login_required": true` once its operators are set
up in ERPNext. Operators are Pack Operators in ERPNext (operator id, name, Operator or Supervisor, all
stations or a list, enabled); set each PIN (4 to 6 digits) and, optionally, the ID badge with
**Set PIN** / **Set Badge** on the operator form. ERPNext keeps only salted PBKDF2 hashes; the
station pulls them with its item config (every 10 s and on Refresh) and checks logins offline, so
a station must have reached ERPNext once. A fresh station that never did shows "No operators loaded
- connect to ERP once" with a "Refresh from ERP" button.

- Log in: tap your name, type the PIN on the keypad on the screen, OK. Or scan your badge (a USB
  barcode scanner that types the code and Enter; nothing to configure). A badge scanned while
  someone else is logged in takes over the station.
- Five wrong PINs in a row lock that operator for 60 s (shown as a countdown; survives a restart).
- Ten unknown badges within a minute pause badge login at the station for 60 s ("Too many unknown
  badges - badge login paused for 60 s, use your PIN"); PIN login keeps working, a recognised badge
  does not reset the count (only the minute passing does), and the pause survives a restart.
  An operator with only a badge cannot log in during the pause: give every operator a PIN too.
  ERPNext refuses new badge codes shorter than 8 characters; badges set earlier keep working.
- The same operator scanning their badge again while logged in changes nothing (the pack on the
  scale still counts).
- While nobody is logged in the screen shows the weight, but no pack is counted and no carton opens.
  A pack already on the scale at login must be lifted first.
- Log out with the name button on the top bar: the first tap asks "Tap again to log out", a second
  tap within 3 s logs out. The screen locks after `auto_lock_minutes` (default
  15, `0` = never) without a pack or a touch. A service restart also locks.
- An open carton survives a logout or lock and stays the opener's; the next operator to log in
  continues it (journalled as a handover). Each carton records who opened it and who closed it, and
  ERPNext stores both (Packed By, Closed By). Reprints record who asked.
- Switching items and "Label done by hand" need a Supervisor: a logged-in supervisor does it
  directly; otherwise a supervisor taps their name and types their PIN (or scans their badge) on the
  confirmation. The supervisor is recorded. With no supervisor set up for the station the
  confirmation says "No supervisor is available at this station - ask the line manager": keep at
  least one supervisor (with a badge) per shift, or a dead printer stops the line. Devices and Refresh work for every logged-in operator
  (Devices only shows on the login screen once someone is logged in; Refresh works there).
- `"label_show_operator": true` prints "PACKED BY: <name>" on the label (default off).
- The journal is the `operator_events` table in `station.db` (logins, logouts, idle locks, wrong
  PINs, lockouts, handovers, supervisor actions); PINs and badge codes are never stored or logged.
  `station.db` is made readable by its owner only, because it holds the hashes; the socket is
  mode 600 in a mode 700 directory, because it carries PINs.

Demo and simulator without operators: set `"login_required": false` in `~/packstation/config.json`
(or leave the key out) and restart the service; the station then works exactly as before login
existed (cartons carry no operator). Over the socket:
`{"cmd": "login", "operator_id": "<id>", "pin": "<pin>"}`, `{"cmd": "login_badge", "code": "<code>"}`,
`{"cmd": "logout"}`; while nobody is logged in every carton or device command is refused with
"Log in first" (`sim_weight` still works).

Upgrading to the login release: upgrade the ERPNext app (`bench migrate`) before or with the
stations. An older ERPNext app has no operator list: the station logs "Operator list not pulled" and
keeps its cache, and the older app ignores the new `operator_id` / `closed_by_id` carton fields.

## Connecting the scale and the printer (Devices)

Tap the scale or printer icon in the top bar (or "Connect device", shown when a real device is
missing) to open Devices. Each row shows the state (Connected, Searching, Not found, Error,
Simulated), the connection in use and the reason or the live reading, with three buttons:

- Test: the scale shows its reading now; the printer prints a label marked
  "*** TEST LABEL - NOT A CARTON ***" with the code TEST-NOT-A-CARTON. It goes through the same
  renderer, label size and printer connection as a carton label, but is never stored, synced or
  counted. It is refused while a carton label waits ("Print the label for <code> first").
- Reconnect: opens the same connection again.
- Change: Scale = USB serial (RS-232) | Bluetooth | Simulated; Printer = USB | Bluetooth |
  Simulated. USB lists the ports found (`/dev/ttyUSB*`, `/dev/ttyACM*`, `/dev/serial/by-id/*`,
  `/dev/usb/lp*`); Bluetooth scans for about 10 s and lists device names only; "Use this" pairs
  only the device chosen, unless it is paired already (see the pairing PIN keypad below), then
  `trust`, and talks to it over RFCOMM channel 1 without `rfcomm bind`.

The choice is applied at once (no restart) and saved in `config.json` as `scale_kind` /
`printer_kind` plus `scale_port` / `printer_path` or `printer_port` (written atomically, mode
kept). A saved kind wins over the installer's `--simulate` flags; delete the `*_kind` keys to go
back to the flags. Simulated is offered only on a station started with `--simulate` (or
`--simulate-scale` / `--simulate-printer` for that device); on a real station the button shows
"Simulated - off" and the service refuses it whatever asks, because a simulated printer reports
every label as printed. A saved `simulated` kind on a station started without that flag is
ignored with a log line ("Ignoring the saved simulated printer") and the configured real device
is used. With operator login on, changing a device needs a supervisor (the logged-in supervisor,
or a supervisor's PIN or badge on the prompt); Reconnect of the same device does not. Every
change is journalled (`device_change` in `operator_events`: who, old and new kind and port).
Refused: a scale of another kind while a carton is open, any printer change while a label prints,
and a change between a real and a simulated printer while labels are unprinted. Ports must look like a serial, USB printer or Bluetooth device; anything else is
refused. Over the socket: `{"cmd": "devices"}`, `{"cmd": "scan_devices"}`,
`{"cmd": "test_device", "device": "scale"}`,
`{"cmd": "set_device", "device": "printer", "kind": "usb", "port": "/dev/usb/lp0"}`.

At start the operator app opens Devices by itself when a configured real device is missing; it
never does in simulation. Bluetooth works for the `pi` user without sudo on Raspberry Pi OS
(trixie). If it does not, the Bluetooth page shows the one-time command for the installer, for
example `sudo apt-get install -y bluez`, `sudo rfkill unblock bluetooth && sudo systemctl enable
--now bluetooth` or `sudo usermod -aG bluetooth pi` (then log in again).

### Pairing PIN keypad

"Use this" on a Bluetooth device that is not paired yet pairs it through `bluetoothctl`'s own
agent, started as `bluetoothctl --agent KeyboardOnly` (an argument list, never a shell string).
bluetoothctl answers asynchronously, so each step waits for its answer: "Agent registered",
`default-agent` -> "Default agent request successful", `pair`, then `trust` -> "trust
succeeded" before `quit`; a refused step stops with its reason, and a device that pairs but
cannot be trusted is reported (also on the no-PIN path). Only whole agent and result lines count: colours
are stripped, lines carrying a device event (`[NEW]`/`[CHG]`/`[DEL]`, where device names appear)
are ignored, the prompt (`[<name>]> `) is removed, a result must be a finished line and the trust
answer must name the device being paired - so a nearby device named "Pairing successful" or
"Enter PIN code" cannot steer the pairing. A device
that needs no input pairs without a question. When the device asks for a PIN (legacy pairing)
or a passkey, Devices shows an on-screen keypad (56 px keys, no system keyboard): "Enter the PIN
for <name>", a hint (often 0000 or 1234 - see the device's manual), the seconds left, OK and
"Cancel pairing". A PIN is 4 to 8 digits on the keypad (the service accepts 1 to 16), a passkey
6 digits. The PIN goes only to the agent's input: it is not logged, not saved in `config.json`
or the journal, and the station state carries only the request (`pairing`: device, address,
kind, seconds_left). Cancel, closing the dialog, or no answer within 60 s cancels the pairing at
BlueZ (`cancel-pairing <address>`) and nothing is changed; a timeout is reported as "No PIN
entered in time - pairing cancelled". A wrong PIN fails with BlueZ's reason
(for example `AuthenticationFailed`); tap Use this again. A device that is already paired is never
paired again. Over the socket: `{"cmd": "pairing_pin", "pin": "0000"}` and
`{"cmd": "pairing_cancel"}` (only while a request is shown). The keypad is unit-tested with a fake
agent; no PIN device has been paired on the Pi yet.

## The real scale: OPAL004 over Bluetooth

The customer's scale is a Bluetooth Classic SPP device named OPAL004 (`00:25:00:00:F3:A3`,
RFCOMM channel 1). Protocol, measured on the Pi: it streams about ten lines a second, each an
ASCII weight in kilograms with three decimals and CRLF, for example `0.125\r\n` - 5 g steps, no
header, no unit, no stability flag; an empty platform shows `0.000` with an occasional `0.005`.
The station reads it with `scale_protocol` `opal_kg` (the default for a Bluetooth scale; a wired
scale keeps `weight_unit`, the labelled `ST,GS, 1.012 kg` line). `opal_kg` rounds kilograms to
whole grams, accepts surrounding spaces, an optional `kg`/`g` suffix and a negative value (tare
drift: anything under 50 g is an empty platform). Without a unit it requires exactly three
decimals, so a line cut short (`25` from `4.525`) is refused; the Bluetooth transport also drops
the first line after every connect, because the scale was already streaming. Both transports
split lines on CRLF, LF or CR. Any other line is a parse failure: logged at most once every
10 s, it never refreshes the reading, so a scale sending only garbage goes stale and Devices
shows Error "Scale data not understood". Captured lines are in `tests/fixtures/opal004.txt`.

Steadiness (the scale sends no stability flag): a reading counts as stable once the last half
second of readings (at least a quarter second of them) stays within 20 g. On top of that the
1.0 s hold must itself be steady: every reading of the hold within ± `scale_stable_band_g` of
the hold's centre (default 10 g, i.e. flicker of two 5 g divisions either way), and the mean of
the first half of the hold within half the band of the second half's. A pack still being filled
or creeping therefore does not count while it moves; it counts about a second after it settles,
at the hold's mean weight. Flicker of ±5 g or ±10 g completes the hold in about 1.3 s; noise of
±12.5 g does not (raise the band if a scale is that noisy). `scale_stable_band_g` in
`config.json` is a whole number of grams from 1 to 50; the counter never uses more than half the
item's tolerance (with tolerance 50 g up to 25 g; with tolerance 20 g at most 10 g). 5 g is the
OPAL scale's division, the lowest useful value.

Set up (the scale is already paired on the demo Pi; never `bluetoothctl remove` it):

1. Switch the scale on. In Devices tap Scale > Change > Bluetooth > Scan, choose OPAL004, Use
   this. Or in `~/packstation/config.json` set `"scale_kind": "bluetooth"`,
   `"scale_port": "00:25:00:00:F3:A3"` (optionally `"scale_protocol": "opal_kg"`) and restart
   `packstation.service`.
2. Check it without the station: stop the service (`systemctl --user stop packstation.service`,
   the scale takes one connection), then
   `~/packstation/venv/bin/python ~/packstation/source/deploy/scale_probe.py --address
   00:25:00:00:F3:A3 --seconds 10` prints the parsed grams, the lines per second and the longest
   gap. It never pairs or removes anything; add `--release-link` to let it clear an EBUSY link.
   Start the service again afterwards.

The link is kept by the scale's reader thread; weighing and the interface never wait for it:
- EBUSY: after pairing, BlueZ can leave an ACL link up and RFCOMM `connect()` fails with
  "Device or resource busy". The station then runs `bluetoothctl disconnect <address>` (argument
  list, 10 s timeout) and retries with back-off (0.5, 1, 2, 4, then every 5 s). Devices shows
  Searching "Bluetooth link busy - releasing it and retrying", and Error with the recovery
  command if it stays busy. A stuck link is cleared by `bluetoothctl power off` then
  `bluetoothctl power on` (this also drops a Bluetooth printer; the station reconnects).
- Link loss: a socket error, the scale closing the connection, or no bytes for 2 s (it normally
  sends ten lines a second) closes the connection and connects again with the same back-off.
- States in Devices: Searching (connecting, reconnecting, or connected and waiting for the first
  weight), Connected (live reading), Not found (switched off or out of range: "is it switched on
  and in range?"), Error (with the reason).
- Mid-carton: while the scale is away the screen shows "Scale not connected - carton kept with N
  packs - packing resumes when the scale is back"; the open carton stays as it is, nothing is
  counted and the carton buttons are off. When readings return, packing continues on the same
  carton; a pack that was already counted and is still on the platform is not counted again.

## Scale readings

The service only accepts a pack while readings keep arriving and are marked stable for the whole
1.0 s hold, and the hold is steady (within ± `scale_stable_band_g`, default 10 g, of its centre,
with no drift; see the OPAL section). `scale_stale_after_s` in `config.json` (default 0.5, must be above 0 and below the
1.0 s hold; the service refuses to start otherwise) is how old a reading may be before the scale
counts as not connected. Set it per scale model to a little over the scale's reporting interval.
OPAL004 reports every 100 ms, so the default 0.5 s is right for it.
An unstable (settling) reading restarts the hold but is not a scale fault.

## Printer and labels

- The label size is `label_width_mm` x `label_height_mm` in `config.json` (default 100 x 75 mm,
  whole mm, width 25-120, height 20-300, and the whole row at most `label_head_width_mm`,
  default 104 mm); set it to the media loaded in the printer and restart
  the service. The layout scales to the size; on a short label the station line is left out
  first, then the closed time. Below 50 x 30 mm the compact layout is used (see the Helett
  section below). Several labels across the roll: see `label_columns` below.
- The label prints the closed time in the station's local time zone (set it with
  `timedatectl`), and the item name the carton was opened with, even if the item changes later.
- A write to the printer gives up after 5 s ("Printer device ... did not accept data"); the
  weighing screen keeps running while the printer is busy.
- A carton whose label did not print blocks further packing. Fix the printer and press "Reprint
  label". If the printer cannot be fixed, a supervisor can press "Label done by hand" (only
  shown then) and confirm twice: the carton counts as printed, the supervisor reason and time are
  stored in the database (`label_skipped_reason`, `label_skipped_at`), and packing resumes. The
  carton must then be labelled by hand.
- ERPNext learns each label outcome: the Carton's Label Status (Pending, Printed, Skipped), Label
  Printed At, Label Skipped By and Label Skip Reason. A label done before the carton syncs travels
  with it; otherwise the station sends it once afterwards (`update_label`, retried like a carton
  while ERPNext is unreachable). **Upgrade the ERPNext app BEFORE the stations.** Known gap: a
  station running this code against an older app gets Frappe's 417 "Failed to get method" for
  `update_label` (not a 404), marks those outcomes `rejected 417` and does not resend them, so
  they stay Pending in ERPNext. Recovery: after upgrading the app, run
  `sqlite3 ~/packstation/station.db "UPDATE cartons SET label_synced = NULL WHERE label_synced LIKE 'rejected%'"`
  and restart the service. (To be fixed: treat 417 like 404 and retry.) The guest
  `lookup_carton` does not show who skipped a label or why.
- "Void carton" is journalled (`void` in `operator_events`: operator, carton code, pack count and
  reason); the voided carton is never synced.
- "Station not responding" over the whole screen means no state arrived from the service for
  3 s; the buttons are off until it recovers. Check `journalctl --user -u packstation.service`.
- Changing between a real and a simulated printer is refused while any closed carton is still
  unprinted. Print or skip those labels first, or start from a fresh database.

## The real printer: Helett H30C Pro over Bluetooth (TSPL, 35 x 25 mm, three across)

- Bluetooth: use the CLASSIC address `DC:1D:30:0E:A2:92` (name `H30C Pro_A292`, Serial Port
  profile, RFCOMM channel 1). The printer also advertises a Bluetooth LE address (a name ending
  in `-LE`): that one is for phone apps and cannot take an RFCOMM connection; do not pair it.
  The printer is paired once (`bluetoothctl pair DC:1D:30:0E:A2:92`); never remove or re-pair it
  to fix a busy link (see below).
- Language: TSPL. `ESC ! ?` (bytes `1B 21 3F`) answers one status byte, `00` = ready. ZPL
  (`~HS`) gets garbage back, so `label_language` must be `tspl`.
- Media: DIRECT THERMAL labels, 35 x 25 mm, three across one roll. Thermal-transfer stock (which
  needs a ribbon) prints NOTHING: the printer feeds blank labels and reports no error. Test a
  label before loading it: scratch it hard with a fingernail; direct thermal turns grey/black,
  thermal-transfer stays white. The stock loaded on 2026-12-09 failed this test (even the
  printer's own SELFTEST came out blank), so no real print could be checked yet.
- One print is one ROW: the same carton label three times (identical code and QR), printed
  once. A reprint prints the row again. Peel all three; spares can go on the other sides of the
  carton.
- `config.json` on the Pi:

```
"printer_kind": "bluetooth", "printer_port": "DC:1D:30:0E:A2:92", "printer_channel": 1,
"label_language": "tspl",
"label_width_mm": 35, "label_height_mm": 25, "label_columns": 3,
"label_column_pitch_mm": 37, "label_margin_left_mm": 1, "label_row_gap_mm": 3,
"label_density": 8, "label_speed": 4, "label_direction": 0, "label_head_width_mm": 104
```

  **Head width conflict (open): with this config as written the station will not start.** This row is 111 mm (1 + 37 + 37 + 35 + 1), and three 35 mm
  labels alone are 105 mm, but `label_head_width_mm` defaults to 104 mm (832 dots, a typical
  4-inch head). The station REFUSES to start with a row wider than the head, rather than let
  the right side of the third label (quantity, weight, time) silently not print. The H30C Pro's
  real printable width is NOT verified: read it from the printer manual, the seller's spec
  sheet or the SELFTEST page, and set `label_head_width_mm` to it. If it really is 104 mm, a
  3-across 35 mm roll cannot be printed whole on this printer: use 2 columns or a 2-across roll.
  The Pi runs the code before this check (2e8be9e); do not upgrade it until this is settled.

  `label_columns` 1-4 (default 1: one label per print, as before), `label_column_pitch_mm`
  left edge to left edge (default label width + 2 mm), `label_margin_left_mm` from the roll's
  left edge to the first label (default 1 mm; with one column it is not used unless
  `label_row_width_mm` is set), `label_row_width_mm` the TSPL page width (default margins +
  columns: 1 + 37 + 37 + 35 + 1 = 111 mm; at most 120), `label_row_gap_mm` the gap between rows
  (TSPL `GAP`, default 3 mm; `0` means continuous media with no gaps; it must match the roll,
  and the printer remembers it), `label_density` 0-15 (darkness, default 8), `label_speed` 1-6
  inches per second (default 4), `label_direction` 0 or 1 (TSPL `DIRECTION`: 1 prints rotated
  180 degrees relative to the feed; default 0), `label_head_width_mm` the printable width of the
  print head (default 104 mm, unverified for this printer, see above; 25-120). Pitch and margin were not measured on the roll: measure them
  (calibration below) and adjust. Restart `packstation.service` after a change.
- Compact layout (each 35 x 25 mm cell, 280 x 200 dots): QR code of the carton code top left
  (4-dot modules, 4-module quiet zone), the carton code under it (font 2, split on two lines at
  the hyphen when too long, never cut), beside the QR code the pieces, packs, PARTIAL, weight
  and closed time (local), the item name last. Nothing comes nearer than 1 mm to a label edge.
  The code, the quantity, PARTIAL and the weight are never smaller than TSPL font 2 (12 x 20
  dots, about 2.5 mm tall); only the pack count and the closed time may use font 1. When space
  runs out the closed time moves under the code, the pack count shrinks, then the item name is
  left out. Previews: `docs/img/label-35x25-3up.png` (full) and
  `docs/img/label-35x25-3up-partial.png` (partial).
  Preview: `.venv/bin/python deploy/label_preview.py --out row.png` draws the row from the real
  TSPL program at 203 dpi (`docs/img/label-35x25-3up.png`).
- Status: before each label the station asks `ESC ! ?`; head open, paper jam, out of paper,
  paused, printer error (and bit 0x40, possibly cover open) stop the label with that reason, the
  raw status byte and what to do, e.g. "Printer reports: paper jam, out of paper (status 06) -
  reseat the roll, press feed or calibrate (check label_row_gap_mm), then Retry" (and the usual
  Retry / Printer setup / supervisor skip). A fault reported after the label says the row may
  have printed partly: look at the labels before Retry, or skip. Asked again after the label, so every byte reached the
  printer before the connection closes. No answer is not an error (the label is sent).
  Seen on 2026-12-09 with the blank-printing roll: after a row fed, the printer answered `06`
  (paper jam + out of paper), so the next label was refused with that reason; usually the gap
  sensor lost the row. Other cause: a GAP that does not match the roll (wrong
  `label_row_gap_mm`, or continuous media with a non-zero gap). Reseat the roll, check the gap,
  calibrate (below), then Retry.
- GAP change: before Task 13 every TSPL job sent `GAP 0,0` (continuous media); now it sends
  `GAP <label_row_gap_mm> mm,0 mm` (default 3 mm) plus `DENSITY` and `SPEED`. On die-cut labels
  that is right; a station on continuous paper must set `"label_row_gap_mm": 0`.
- "refused the connection on channel N": the wrong `printer_channel` (1-30, Helett: 1) or the
  '-LE' address.
- Link: every label opens its own connection, so a printer switched off and on is found again
  by the next label (or Retry). "Device or resource busy" (BlueZ kept a link up) runs
  `bluetoothctl disconnect DC:1D:30:0E:A2:92` and tries again, twice; if it stays busy the error
  says `bluetoothctl power off; bluetoothctl power on` (this also drops the scale for a moment;
  it reconnects). The whole send gives up after 10 s (twice the 5 s transport timeout), inside
  the screen's print deadline.
- Printer checks without the station (stop `packstation.service` first: the printer takes one
  connection). SELFTEST prints the printer's settings page (on blank-staying media it is blank
  too):
  `~/packstation/venv/bin/python -c "import socket; s=socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM); s.settimeout(5); s.connect(('DC:1D:30:0E:A2:92', 1)); s.sendall(b'\x1b!?'); print(s.recv(1)); s.sendall(b'SELFTEST\r\n'); s.close()"`
- Calibration (once per roll type): with the printer on and the roll loaded, hold the feed
  button until it beeps (gap sensor calibration on most Helett models) or send
  `GAPDETECT\r\n` the same way as SELFTEST; it feeds a few rows and learns the row and gap
  length. Then print a test label from Devices -> Printer -> Test and check that each of the
  three labels sits inside its cell; shift with `label_margin_left_mm` / `label_column_pitch_mm`
  (8 dots per mm). Check the THIRD label's right side explicitly: if it is cut off, the head is
  narrower than `label_head_width_mm` says. If the print is upside down relative to the roll,
  set `"label_direction": 1` (this moves x = 0 to the other edge, so re-check the margin).

### Close and print animation

- When a carton closes (full or early) the screen plays "Closing carton" (packs drop in, the lid
  closes), then "Printing label" (the label card, showing code, item, packs and pieces, weight
  and closed time, slides out of the printer slot), then "Label printed - stick it on the
  carton" with the code in large text. "Reprint label" plays the slide-out as "Reprint n".
- The stages follow the station: "Printing label" stays until the printer reports done; each
  stage shows at least 1.2 s. Packing is never held up by the animation: the printed card closes
  on a tap, after 6 s, or as soon as the next pack goes on the scale.
- If the label fails the screen shows the printer error at once with "Retry print", "Printer
  setup" and (for a carton label) the supervisor "Label done by hand". A failed reprint has
  "Close" instead. Any printer fault counts as a failed label, never as "still printing".
- If the printer gives no result within its deadline plus 5 s (15 s + 5 s when the printer has
  no deadline of its own) the screen says "Printer not responding" with Retry, Printer setup,
  the supervisor skip (usable once the station reports the label unprinted) and "Close"; when
  the print ends later, its result is shown. A serial printer that stops taking data is given up
  after its 5 s deadline and the unsent rest is dropped, so the port never hangs.
- A restarted or reconnected screen continues from the station state (printing or an unprinted
  label), it never replays a finished label.
- Still pictures instead of movement: set `"reduce_motion": true` in `config.json` and restart the
  service.
- Frame rate: `deploy/measure_animation.py` plays the animations for 5 s full screen and prints
  frames per second (stop nothing; it opens its own window over the operator screen):

      WAYLAND_DISPLAY=wayland-0 XDG_RUNTIME_DIR=/run/user/1000 QT_QPA_PLATFORM=wayland \
          ~/packstation/venv/bin/python ~/packstation/source/deploy/measure_animation.py

  Measured on the Pi 4 at 800x480: about 61 frames per second per animation (the display rate),
  2 ms to draw a frame. After two animations in a row below 25 frames per second the screen
  switches itself to a light animation (a few steps) and logs "Label animation too slow" in
  `journalctl --user -u packstation-ui.service`; every fourth animation then runs at full speed
  as a test, and a good one switches back ("fast again").
- The operator app ignores state fields it does not know, so from this version on an older app
  keeps working with a newer service. Older apps (before this version) need the service and the
  app upgraded together, which `install.sh` always does.

## Boot behaviour

The Pi logs in to the desktop automatically, so the user service and the app start with the
session. To start the service at boot without any login, a human must run once:

    sudo loginctl enable-linger pi

## Logs and troubleshooting

    journalctl --user -u packstation.service -f
    journalctl --user -u packstation-ui.service -f
    systemctl --user restart packstation.service packstation-ui.service

Cartons live in `~/packstation/station.db`; nothing is lost if the service restarts mid-carton.
