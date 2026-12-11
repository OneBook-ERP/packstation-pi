# Operations

How to install, update and look after a station today. The commands assume the Pi from the demo:
hostname `station-01`, user `station`, files under `~/packstation`. Replace the address with
yours. The Mac below is the development computer that holds this repository.

Items marked "not verified" are things this page could not confirm from the code. The
[demo runbook](demo-runbook.md) has older and more detailed notes on the same subjects.

## What is on the Pi

| Path or unit | What |
|---|---|
| `~/packstation/venv` | Python virtual environment with the installed `packstation` package (in its `site-packages`). |
| `~/packstation/config.json` | Station settings and ERP credentials (mode 600). |
| `~/packstation/station.db` | The local database (path set by `db_path`). |
| `~/.config/systemd/user/packstation.service`, `packstation-ui.service` | The two units. |
| `~/.config/labwc/autostart` | One managed line that starts the UI at login. |

## Installing a new Pi

1. Raspberry Pi OS with the desktop (Wayland, labwc), a user that auto-logs in, Python 3 with
   `venv`. Not verified: the exact image used on `station-01`.
2. From the Mac, in the repository's `station` folder:

```bash
ssh station@station-01.local 'mkdir -p packstation/source'
rsync -a --delete pyproject.toml README.md src deploy station@station-01.local:packstation/source/
ssh station@station-01.local 'cd ~/packstation/source && bash deploy/install.sh'
```

The installer creates the venv and installs the package, writes `config.json` only if missing
(mode 600), installs and enables the two user units, adds the autostart line, and restarts the
units. Add `--simulate` (both devices), `--simulate-scale` or `--simulate-printer` for a demo
without hardware. Give the same flags every time: the installer rewrites the unit file.

3. Edit `~/packstation/config.json`: `station_code`, `erp_url`, `api_key`, `api_secret`, devices,
   label settings (see [architecture.md](architecture.md#configjson-reference)). Restart.
4. Pair the scale and printer from the Devices screen.

Limit: the installer runs `pip install` on the source. The current Pi's virtual environment has
no build tools, so that step cannot rebuild the package there. That is why updates use the copy
method below. Whether a clean install on a fresh Pi with internet works end to end is not
re-verified here. The installer's tests pass.

## Updating a Pi today (copy into site-packages)

The Pi runs an installed copy of the package, not the repository. The update is a file copy plus
a restart.

```bash
# on the Mac, in the station folder, after the tests pass
rsync -a --delete src/packstation/ \
  station@station-01.local:packstation/venv/lib/python3.13/site-packages/packstation/
ssh station@station-01.local \
  'XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user restart packstation.service packstation-ui.service'
```

The Python folder name (`python3.13`) is from the plan, which says the Pi runs 3.13.5. Check with
`ls ~/packstation/venv/lib` first.

Limits of this method:

| Limit | Effect |
|---|---|
| No rollback | The old files are overwritten. Keep a copy first: `cp -a` the folder on the Pi before copying. |
| The package metadata is not updated | The software version sent to ERPNext (`software_version`) is read from the installed metadata and keeps showing the old number. |
| New Python dependencies are not installed | A change in `pyproject.toml` dependencies needs an install with network and build tools. |
| The unit files and the installer are not touched | Copy `deploy/*.service` by hand and run `systemctl --user daemon-reload` when they change. |
| No check that the Pi and the repository match | Compare by file listing or checksum if in doubt. |
| By hand, per Pi | Does not scale to 35 stations. Remote update and rollback is Phase 4 (not built). |

After copying, watch the logs for a minute (see Logs).

## Network address options (`erp_url`)

| Option | Use |
|---|---|
| Dev Mac by IP, now `http://192.168.0.109:8102` | Works, but the address changed once already (from 192.168.1.x). If the Mac gets a new address, sync stops until the config is changed. |
| Dev Mac by name, `http://<mac-name>.local:8102` | Works (tested). Survives address changes. Needs mDNS on the network. |
| A router reservation for the Mac | Keeps the IP fixed. Not done. |
| Production | The fixed Onebook URL, over https. Needs the customer's Onebook plan to allow a custom app and API users (an open question, see [open-points.md](open-points.md)). |

Change it, then restart the service:

```bash
python3 - <<'PY'
import json, pathlib
p = pathlib.Path.home() / "packstation" / "config.json"
c = json.loads(p.read_text()); c["erp_url"] = "http://192.168.0.109:8102"
p.write_text(json.dumps(c, indent=2) + "\n")
PY
chmod 600 ~/packstation/config.json
systemctl --user restart packstation.service
```

Check from the Pi that the ERP answers: the top bar shows the sync count and config age, and the
Refresh button reports "Could not reach the ERP" when it fails.

## Enabling operator login

1. In ERPNext open the Pack Operator and press the **Set PIN** button. A PIN is 4 to 6 digits.
   The ERP stores only a hash. Give the PIN to the operator by a private route. Do not write
   PINs in a repository, a ticket or a chat.
2. Make sure the operator is allowed at this station in ERPNext (the station only receives
   operators set up for it). Badges: the ERP stores a hash of the badge code; how the code is entered in ERPNext is in the ob-packstation repository, not checked here.
3. On the Pi set `"login_required": true` in `config.json` (the shipped example already does).
4. `systemctl --user restart packstation.service`. The service pulls operators within about 10
   seconds, or press Refresh on the screen once.
5. Check: the login screen shows name tiles; a wrong PIN shakes the dots; 5 wrong PINs lock that
   operator for 60 seconds.

If the screen says "No operators loaded - connect to ERP once", the station has not reached the
ERP yet. If it says "No operators are set up for this station in ERPNext", fix it in ERPNext.
To run without login (demos), set `"login_required": false`.

Status: the login code is built and unit tested. The first test on the real Pi is under way, so
treat badge scanning, lockout and idle lock on hardware as not fully verified yet.

## Box weigh

After the last pack (or a supervisor's early close) the station asks for the closed box, weighs it
and prints the label by itself. Box weigh is on for an item exactly when its Box Tolerance in
ERPNext is above 0; an item left at 0 keeps the older flow with the **Close carton and print label**
button. The settings are made in ERPNext (see the ob-packstation operations guide, "Setting up an
item for box weigh"), never on the station.

### Upgrade order

1. Upgrade the ERPNext app and run `migrate` first. A station upgraded before its app sends box
   data the old app drops (the box weight then stays only on the Pi, and the station logs once
   `The ERP did not store the box weight (older ob_packstation app)`), and, with an old app, the
   station reads no box settings, so box weigh stays off and packs are held 10 s until the app is
   upgraded.
2. Back up `station.db` (see Backups).
3. Copy the station package and restart (see Updating a Pi today). The new columns are added to the
   database at start. A carton that was open before the upgrade finishes with the Close button
   (it has no box tolerance) and holds each pack for 10 s. Cartons closed before the upgrade
   reprint with the net weight, exactly as before, and sync with `box_weighed` false.
4. Set up the items in ERPNext, then press Refresh on the station. The values apply from the next
   carton.

### Measuring the packing weight

The packing weight is the weight of the empty carton plus its cover, per item.

1. Log in at the station as a supervisor and open Devices, **Test** on the scale. Its reading is
   in grams.
2. Put an empty carton with its cover on the scale, hold steady, note the reading. Repeat with
   a few cartons and use the typical value.
3. Enter it as Packing Weight (g) on the item's Pack Item Standard row in ERPNext, with a Box
   Tolerance (see the app guide), then press Refresh on the station.

Real packing weights, the heaviest box and the scale's capacity are not measured in these docs
(unverified; part of the hardware test on `station-01`).

### What the operator sees

| Screen text | Meaning |
|---|---|
| `Carton complete - clear the scale, close the box, then put the box on the scale` | The last pack is still on the platform, or the station restarted. Lift it, close the box. |
| `Put the closed box on the scale` | Platform empty, waiting for the box. |
| `Box OK - hold steady 3 s` | The box is in range. Keep it still until the count ends; the label prints by itself. |
| `Box too light by N g - check the box and weigh again` / `too heavy` | Check the box (a missing or extra pack, wrong carton or cover) and lift it off and put it on again as often as needed. |
| second line `Still wrong after checking? A supervisor can accept the box`, button **Accept box (supervisor)** | The wrong reading is steady. Only a supervisor can accept it. |
| `Scale not connected - box weigh waits for the scale - carton kept with N packs` | Nothing is accepted without a reading. The line below says `Box waiting since HH:MM - only Void carton works until the scale is connected again`. |
| range line ending `waiting since HH:MM` | When the carton entered the box step. |

A supervisor override: tap **Accept box (supervisor)**, pick one of four reasons (`Different carton
or cover used`, `Box damaged or wet`, `Packs re-checked by hand`, `Other - supervisor will
explain`), confirm `Accept this box at N kg?`, then the supervisor's PIN or badge (not needed if a
supervisor is logged in). The label prints the box reading. The carton in ERPNext shows Box
Override, the reason and the supervisor; the journal (`operator_events`) has a `box_override` line
with the reading, expected weight, tolerance and reason. A power cut during the box step keeps the
carton and its packs; after the restart the box is lifted and put on again. A passing station
error during the box step (the status line shows `Station error: ...` for a moment) does the same:
the box weigh starts again from `Carton complete - clear the scale ...`, so the operator lifts the
box off and puts it back on. Nothing is lost.

A carton stuck in `weighing` (the box is gone, the scale cannot be fixed) is voided by a
supervisor with **Void carton (supervisor)**; it was never sent to the ERP. The void button stays
on while the scale is not connected. A supervisor may also change the scale (another kind or port)
in the Devices screen while the box waits; the carton keeps its packs and the box is weighed again
from an empty platform on the new scale. While packs are still going in, only the port may change,
not the kind of scale.

## Label sizes

Label settings are in `config.json` (full list in [architecture.md](architecture.md#configjson-reference)).

Current loaded stock: 50x25 mm, one across, direct thermal.

```json
"label_language": "tspl",
"label_width_mm": 50, "label_height_mm": 25,
"label_columns": 1, "label_row_gap_mm": 3
```

The gap value 3 is the code default, not a measurement of this roll. The size and TSPL language
are what the project verified on the printer. Earlier stock was 35x25 mm three across
(`label_columns` 3, `label_column_pitch_mm` 37, `label_margin_left_mm` 1).

To change the size:

1. Set the width and height of one label, the number of columns, the pitch and the margin, and
   `label_row_gap_mm` to match the roll. Use 0 only for continuous paper.
2. Make sure the whole row fits `label_head_width_mm`. The station refuses to start otherwise.
3. Preview before printing: `.venv/bin/python deploy/label_preview.py --out row.png` in the
   repository (from the real TSPL program at 203 dpi).
4. Restart `packstation.service`, print a test label from the Devices screen.
5. If labels drift or skip, calibrate the printer's gap sensor and check the gap value.

Only direct thermal stock prints on this printer without a ribbon. Test a new roll by scratching
it with a fingernail: it should go grey. Blank-printing stock was seen once and looks like a fault.

## Pairing devices

Use the Devices screen on the Pi: choose Bluetooth, scan, pick the device, pair (type a PIN on
the on-screen keypad if asked), then Test. The choice is saved to `config.json`.

- Printer: use its classic Bluetooth address (name like `H30C Pro_xxxx`). The entry whose name
  ends in `-LE` is for phone apps and does not work. Do not remove and re-pair the printer to
  clear a busy link.
- Scale: OPAL004 over Bluetooth, reads kilograms.
- "searching - Not tested yet" on a printer after a restart is expected until the first print or
  Test.
- Entering a pairing PIN is a supervisor action and is refused while the screen is locked. The
  station waits 60 s for the PIN; if the supervisor's login locks itself in that time (auto lock),
  the PIN is refused and the pairing times out. Log in again and pair again.

From a terminal: `bluetoothctl devices`, `bluetoothctl info <address>`.

## Screen sharing (wayvnc)

The Pi shares its screen with wayvnc as a systemd user service for the user `station`, with TLS,
on port 5900. The password is not in any repository. Keep it in the team's password manager.

wayvnc 0.10 (Raspberry Pi OS Trixie package `wayvnc`, with `grim` for screenshots) is installed on
the Pi. The service is not part of `deploy/`: it is set up by hand, once per Pi. As set up on
station-01:

- `~/.config/wayvnc/config`, file mode 600: `address=0.0.0.0`, `port=5900`, `enable_auth=true`,
  `username=station`, a generated 14-character `password`, and `private_key_file` and
  `certificate_file` pointing at a self-signed certificate (`key.pem`, `cert.pem` in the same
  folder, 10 years, made with `openssl req -x509 -newkey rsa:3072 -nodes`).
- `~/.config/systemd/user/wayvnc.service`: runs `/usr/bin/wayvnc` with `WAYLAND_DISPLAY=wayland-0`
  and `XDG_RUNTIME_DIR=/run/user/1000`, `Restart=on-failure`, enabled so it starts after a reboot.

It listens on every address of the Pi, so it is only as private as the network the Pi is on.
Check it with `systemctl --user status wayvnc.service`. Use a VNC client that supports the
encryption (TigerVNC or RealVNC Viewer); the macOS built-in Screen Sharing may not.

Connect from the Mac with a VNC client to `station-01.local:5900` (accept the certificate on
first use, then enter the password). Anyone on the same network who knows the password can see
and tap the screen, so share the address only inside the plant network.

Stop sharing:

```bash
systemctl --user stop wayvnc.service
systemctl --user disable wayvnc.service    # so it does not return after a reboot
```

Remove it completely: also delete the unit file and the `~/.config/wayvnc` folder (this deletes
the TLS key and the stored password).

## Screenshot with grim

```bash
ssh station@station-01.local \
  'WAYLAND_DISPLAY=wayland-0 XDG_RUNTIME_DIR=/run/user/$(id -u) grim /tmp/screen.png'
scp station@station-01.local:/tmp/screen.png .
```

`wayland-0` is the display name the UI unit uses. The screen may show operator names: do not
publish screenshots taken at a logged-in screen.

## Logs

```bash
journalctl --user -u packstation.service -n 200 --no-pager
journalctl --user -u packstation-ui.service -n 200 --no-pager
journalctl --user -u packstation.service -f          # follow
systemctl --user status packstation.service packstation-ui.service
```

Whether the journal is kept after a reboot on the Pi is not verified. The logs never contain PINs,
badge codes or the API secret (the code strips credentials from error text). If you get "No
journal files were found", the journal is not persistent for that user.

## Backups

Two files matter: `config.json` (settings and ERP credentials) and `station.db` (cartons not yet
synced exist only here). Back up the database with SQLite's own copy, not a plain file copy,
because the database is in WAL mode and may be written to.

```bash
ssh station@station-01.local 'python3 - <<PY
import sqlite3, pathlib
home = pathlib.Path.home() / "packstation"
src = sqlite3.connect(home / "station.db"); dst = sqlite3.connect(home / "station-backup.db")
src.backup(dst); dst.close(); src.close()
PY'
mkdir -p backup-station-01
scp station@station-01.local:packstation/station-backup.db station@station-01.local:packstation/config.json ./backup-station-01/
```

Treat the backup folder as secret: `config.json` holds the API secret and the database holds
operator hashes. Do not put it in a repository. Once everything is synced the carton history is
also in ERPNext. Restore: stop `packstation.service`, copy the files back, keep mode 600, start.

## Troubleshooting

| What you see | Likely cause | What to do |
|---|---|---|
| Screen says "Log in to start packing" | Login is on and nobody is logged in. | Log in. Packs are not counted until then. |
| "No operators loaded - connect to ERP once" | The station never reached the ERP. | Check `erp_url`, the network and the API key, then Refresh. |
| "No operators are set up for this station in ERPNext" | The ERP list for this station is empty. | Add operators to this station in ERPNext, with PINs. |
| Top bar says N waiting to sync | Network or ERP down, or wrong address. | Nothing is lost. Fix the network or `erp_url`. It resumes by itself. |
| "N need attention" | The ERP refused a carton (a 4xx other than the retry cases). | Look at the log for the reply text. Fix the cause in ERPNext. |
| Refresh says "Could not reach the ERP" | Wrong address, Mac asleep, new IP, firewall. | Ping the address from the Pi. Try the `.local` name. |
| Service will not start, "Invalid configuration" | A bad or missing config value, or a label row wider than `label_head_width_mm`. | Read the message in the log. Fix `config.json`. |
| Service refuses to start with a different printer mode | Unprinted cartons exist from the other printer mode. | Print or skip those labels first, or start from a fresh database. |
| Printer shows "searching - Not tested yet" | Normal after a restart with a Bluetooth address. | Print a label or press Test. |
| Printer error "paper jam, out of paper" with paper loaded | Gap sensor lost the labels, or the gap setting does not match the roll. | Reseat the roll, check `label_row_gap_mm`, calibrate, Retry. |
| Label comes out blank | Thermal-transfer stock in a direct thermal printer. | Use direct thermal stock. |
| Label text is cut or off to one side | Row wider than the printable area, or wrong pitch or margin. | Preview, then adjust pitch, margin and head width. |
| Scale shows unavailable | Scale off, out of range or not connected. | Switch on, check Devices. Bluetooth reconnects by itself. |
| Weight flickers and packs do not count | Unsteady surface, or the pack was lifted before the hold ended (10 s by default). | Steady the scale and keep the pack on until the count ends. The `scale_stable_band_g` setting exists, but change it only with reason. |
| Box keeps saying too light or too heavy | Packing weight or box tolerance in ERPNext does not match the real carton and cover, or a pack is missing or extra. | Check the box. Re-measure the packing weight (see Box weigh). |
| Label does not print after the box was weighed | The carton closed but the printer failed. | Packing is blocked; tap **Print label** (an operator may). Printed labels can be reprinted only by a supervisor. |
| No Devices entry, **Connect device** or **Printer setup** missing | Operators cannot reach the devices. | A supervisor logs in at the station. |
| The screen shows only a carton and cannot pack | A carton waits in `weighing` for its box. | Weigh the box, or a supervisor voids the carton. |
| Screen is black or frozen | UI crashed or the desktop session is not running. | `systemctl --user status packstation-ui.service`. Weighing continues in the service. |
| Cannot share the screen | wayvnc not running. | See the wayvnc section. |
| ERPNext shows an old software version | The copy update does not refresh the package metadata. | Expected today. |
