# Weigh-and-Pack Station: Design

Date: 2026-12-08. Status: approved by the user on 2026-12-08, with the defaults below.

## 1. Intent and why

A customer makes disposable aluminium and plastic containers (250/500 ml
tins). Finished product is packed in packs of about 4.5 kg, and 10 acceptable
packs go in one carton. The customer today uses a Punit Instrument weighing
scale tied to a small tablet and a barcode printer. It shows weight, tells the
operator to add or remove pieces, counts packs, and prints a carton label with
a unique code. That label is the proof if a buyer disputes the quantity.

That system is a silo: it does not talk to ERPNext. We are building the
equivalent as hardware plus software that **feeds ERPNext natively**. We are
also procuring and assembling the hardware ourselves.

The first customer will run **35 stations**. We are building a **one-station
demo** now. The design must scale to 35 without a rewrite.

## 2. Goals, non-goals, anti-goals

**Goals**
- Operator weighs each pack, gets a clear add/remove/accept instruction, and
  after 10 accepted packs prints a carton label carrying a unique code.
- Every pack weight and every carton is recorded in ERPNext and can be looked
  up by the label's code as proof of quantity.
- Keeps working when the internet or ERPNext is unreachable, and syncs later
  without duplicates.
- Scales to 35 stations with central configuration and remote updates.

**Non-goals (for the demo)**
- Stock Entry, Work Order, Delivery Note or other ERPNext stock postings.
  The carton record is the deliverable; stock links come later.
- A supervisor screen across stations, an MQTT broker, user/shift management.
- Legal-for-trade scale certification. This is a production check, not a sale.

**Anti-goals (a failure even if it technically works)**
- Weighing or printing that stops because ERPNext or the internet is down.
- A carton label whose code is not in ERPNext, or that appears twice.
- A fragile setup that needs a site visit for every software change.

## 3. Constraints

- ERPNext runs on **Onebook Cloud, a managed Frappe Press service**. We cannot
  assume shell access. A custom Frappe app has to be delivered from a Git
  repository connected to the site. (Assumption: confirm app installation and
  API token creation are allowed on this plan.)
- **Development site:** `waorder.localhost` on the local Pilot bench `ssie`
  (`/Users/harris/pilot/benches/ssie`), served on port 8102. It already holds
  the customer's items. Frappe 16.50 and ERPNext 16.52 (version-16), with
  `ob_waorder` and `yourwhatsapp` installed. Use Pilot
  (`uv run pilot -b ssie frappe --site waorder.localhost ...` from
  `/Users/harris/pilot`) and follow the rules in `/Users/harris/pilot/CLAUDE.md`.
  Onebook Cloud's version is unconfirmed and must match version-16.
- Pack target 4.500 kg, accept 4.400-4.600 kg (inferred from the requirement
  "4.5 kg, 100 g tolerance"; target and tolerance are per-item master data
  and must not be hard-coded). 10 packs per carton (also configurable).
- The station is a Raspberry Pi 4 (8 GB) with a 7" touch display (800x480).
  Test results: Pi 4 is clean on power, about 27 MB/s SD write.
  The Pi 3 B+ (1 GB) showed under-voltage and is for development only.
- Both the scale and the printer may connect **either by wire or by
  Bluetooth** (see section 6).

## 4. Approaches considered

**Where the station logic runs**
- A. **Raspberry Pi-class device per station** (chosen). Local database and
  queue, USB printers work, easy remote updates. Costs more per station, but
  the device is about 15% of a station's hardware cost.
- B. ESP32 as a thin bridge plus a tablet holding the logic. Cheapest hardware,
  but state is at risk if the tablet restarts, the firmware is harder to
  update remotely, and cheap label printers are USB-only.
- C. One local server for all 35 stations. Easy to manage, but a single point
  of failure and it needs a full wired network.

**Screen technology**
- Local native app (PySide6/Qt) (chosen by the user). Fewer moving parts and
  faster start than a browser.
- Web UI in Chromium kiosk. Allows a remote supervisor view, which we give up
  for the demo.

## 5. Architecture

```
 Scale (RS-232 or Bluetooth) --+
                               +--> Station service (Python, systemd) --> SQLite
 Printer (USB or Bluetooth) <--+          |    ^                            |
                                          v    |                            v
                              Qt operator app (PySide6)             Sync worker --HTTPS--> ERPNext
                              fullscreen on touch display           (retries, idempotent)  (Onebook Cloud)
```

**Station service** (headless, owns all state and devices)
- Reads weight from the scale, decides stable/in-range/too light/too heavy,
  counts accepted packs, closes cartons, generates the carton code, renders and
  prints the label, writes everything to SQLite, and exposes a local interface
  to the Qt app.
- The Qt app is a separate process that only displays state and sends taps
  (close carton, reprint). If the UI crashes, weighing continues.

**Qt operator app**
- Fullscreen on 800x480. Large live weight, colour-coded state (grey empty,
  amber too light, red too heavy, green in range, blue carton full), a plain-words instruction
  ("add about 350 g"), pack counter and progress bar, and a close-carton
  button. A prototype of this exists in `spikes/operator-ui/app.py` and is
  throwaway. The behaviour it shows is the intended one: accept a pack after
  its weight stays in the window for about 1 second, then require an empty
  platform before the next pack counts.

**Sync worker**
- Pushes finished cartons (and their pack weights) to ERPNext over HTTPS with
  an API token. Every carton carries a client-generated unique ID, so retries
  can never create duplicates. Pulls master data (item, target weight,
  tolerance, packs per carton) periodically and caches it locally.

**ERPNext side**: a custom Frappe app (new, separate from `onebook`) that
adds three doctypes and a small API.
- *Pack Station*: one per physical station, with an API user/token and its
  assigned item.
- *Carton*: unique code, station, item, pack count, total weight, closed time,
  label printed time, sync time.
- *Carton Pack*: child rows with each pack's weight and timestamp.
- Whitelisted endpoints to fetch configuration and to receive a carton.
  Receiving is idempotent on the carton's unique ID.
- A public or lookup view by code, so a customer dispute can be answered by
  entering the label code.

## 6. Device connectivity (open: we can use either)

The user can use the scale and printer **over RS-232 or USB, or over
Bluetooth**. The design therefore needs a transport layer behind the station
service so a device can be swapped without changing the logic.

- **Scale:** prefer RS-232 through a USB-serial adapter (continuous stream, no
  pairing). Bluetooth is supported as a fallback where the scale offers it.
  Whatever scale we buy, we need its serial protocol (sample line, baud rate,
  stable flag) before implementing a parser.
- **Printer:** the Helett H30C Pro (4x6, 203 DPI, USB and Bluetooth) is in
  hand but currently beeping with a dead feed button, so its command language
  is **untested**. The label is generated as an abstract layout and rendered by
  a printer driver that can output ZPL, TSPL, or an image sent through CUPS.
  If the Helett cannot be made to work, a TSC TE244 or Zebra ZD421 is the
  fallback.
- Bluetooth is a convenience for the demo. Production stations should use the
  wired link to avoid pairing failures across 35 stations.

## 7. Offline and failure behaviour

- Internet or ERPNext down: the station keeps weighing and printing. Cartons
  queue in SQLite and sync later. The carton code is generated on the device.
- Local WiFi down: the touch display is wired to the Pi, so weighing is
  unaffected. WiFi matters only for sync and remote access.
- Power loss: state is in SQLite with durable writes. A half-built carton
  resumes after reboot. (A read-only filesystem for production is future work.)
- Scale disconnected mid-pack: the screen shows a clear "scale not connected"
  state and blocks accepting packs.

## 8. Production vs development

- Development uses Raspberry Pi OS with desktop. Production uses Raspberry Pi
  OS Lite plus a minimal Wayland compositor running the Qt app fullscreen,
  built as one prebuilt image cloned to each station. The same software
  versions in both.
- 35-station extras, after the demo: Tailscale for remote access, a simple
  update mechanism, read-only root filesystem, hardware watchdog, name-brand or
  industrial storage.
- Station ID and credentials are the only per-station settings.

## 9. Decided versus left to the builder

**Decided with the user**
- Raspberry Pi per station, native PySide6 screen, separate station service.
- Onebook Cloud (managed Press) hosts ERPNext, so the custom app is delivered
  by Git.
- Demo scope is one station. Target is 35.
- Scale and printer may be wired or Bluetooth.

**My calls (please check)**
- Tolerance window, target and packs-per-carton are master data in ERPNext.
- The ERPNext deliverable is the Carton record, with no stock postings yet.
- A new separate custom Frappe app (working name `ob_packstation`, matching
  `ob_waorder`) holding all site-level code and customisation, rather than
  extending `ob_waorder` or the `onebook` app.
- Pack acceptance after about 1 second in range, then an empty-platform reset.
- SQLite as the local store; Python as the station language.
- Idempotent sync keyed on a client-generated carton ID.

**Decided with the user after the builder check (they chose "go with your defaults")**
- Carton code: short, station-prefixed, QR-readable. A public read-only lookup
  by code shows item, pack count, total weight and date, not individual pack
  weights. No customer-mandated format is known.
- Out-of-range packs are not logged. A partial carton can be closed only by an
  explicit action, and the label shows the real pack count. No undo; a
  mistaken pack means voiding the carton and restarting.
- Each station is fixed to one item for the demo. Item switching comes later.

**More calls made after the builder check (please check)**
- Each Carton snapshots the target weight and tolerance it was weighed under,
  so a later master-data change cannot alter the proof. Changes apply from
  the next carton, not mid-carton.
- The demo runs from a git checkout on the Pi. The station software is laid
  out as an installable package plus a systemd unit so an updater can be
  added later. No updater for the demo.
- Carton has an Item link and optional extension fields (company, warehouse,
  batch, work order) so stock postings can be added later without migration.
- A reprint reuses the same carton code and is logged (count and time). It
  never generates a new code.
- Default label content: carton code (QR plus text), item, pack count, total
  weight, date and time, station.
- Before building the Frappe app and the sync worker, run a short spike to
  confirm Onebook Cloud allows a custom app and API tokens. If it does not,
  the fallback is Custom Fields and Server Scripts on stock ERPNext, and we
  come back to you before changing the design.

**Left to the builder**
- Exact Python libraries (async model, IPC between service and Qt app).
- Label layout and the unique-code format (it should embed the station and a
  short random or sequential part, and be QR-readable).
- Retry/backoff details and the exact API shapes.
- How the station authenticates (per-station token).

## 10. Open items needing hardware or confirmation

1. Scale model and its serial protocol (purchase pending).
2. Whether the Helett printer works (command language unknown, hardware fault).
3. Onebook Cloud: custom-app installation and API-token creation allowed;
   Frappe version.
4. The customer's real pack weight and tolerance, and whether the carton code
   must follow a specific format.
