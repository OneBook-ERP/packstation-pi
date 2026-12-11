# Context: why this exists and how it fits

For anyone new to the project, technical or not. Read this before the architecture page.

## Why this exists

The customer (SPPI) makes aluminium containers. Finished containers are packed and sent out in
cartons. Today a silo system does the weighing: a Punit scale, a small tablet and a label
printer. It shows the weight, tells the operator to add or remove pieces, counts the packs and
prints a carton label with a unique code. That system does not talk to ERPNext, so nobody can
see in the ERP what was packed, where, by whom.

This project replaces it with a station that feeds ERPNext directly (Onebook ERP in
production). The cartons then show up as records and, with the companion app, as stock.

## The customer process

1. A continuous press makes containers.
2. Containers go to weighing stations.
3. The operator puts a pack on the scale. Pieces are not counted by hand: they are counted by
   weight. About 102 containers weigh 1 kg, so a pack with the right weight has the right number
   of pieces. (This figure is from the customer. The station itself does not use it. It uses the
   target weight per item, which comes from ERPNext.)
4. When enough packs are accepted, they go into one carton. The station counts them.
5. For an item set up for box weigh, the operator closes the box and puts it on the scale. The
   station weighs it against what it should weigh (the packs plus the packing material). The
   label prints by itself when the box is right, or when a supervisor accepts a wrong box with a
   reason. Items without box weigh keep the older flow: the operator presses a close button.
   The station prints a label with a unique carton code. The label goes on the carton.
6. The carton is recorded in ERPNext.

The label is the proof of quantity. If a buyer disputes the count, the code on the label leads
to the carton record, with every pack weight and the time.

## Goals

- The operator weighs each pack and gets a plain instruction: add, remove or accepted.
- Every carton has a unique code, printed on its label and recorded in ERPNext.
- The station keeps working when the network or ERPNext is down, and syncs later without
  duplicates.
- One station for the demo, designed so 35 can run (the customer's target) without a rewrite.

## Non-goals and anti-goals

Non-goals (not built, on purpose):

- Dashboard and Dispatch tabs on the station. On hold, not part of this project now.
- Editing item settings, holds, tolerances or label settings on the station. They are ERPNext master data (or `config.json`); no screen edits them.
- Taring or zeroing the scale from the station.
- Legal-for-trade scale certification. This is a production check, not a sale.
- Stock postings from the station. Stock is posted by ERPNext (the other repo).
- Remote update and rollback of the Pi software. Planned as Phase 4. Today updates are by hand
  (see [operations.md](operations.md)).

Anti-goals (a failure even if it technically works):

- Weighing or printing that waits for the internet or ERPNext.
- A label whose code is not in ERPNext, or a code that appears on two cartons.
- A label printed for a box that was never weighed (when its item weighs boxes), or with a weight that was not read off the scale.
- An operator able to accept a wrong box, close early, void, or change a device.
- A setup that needs a site visit for every software change.

## Key decisions and the reasons

| Decision | Reason |
|---|---|
| Native PySide6 (Qt) operator app, not a web page | Fast and steady on a Pi 4 at 800x480 with touch, no browser to babysit, works with no network. |
| One Raspberry Pi per station, with its own database | A station must run alone. A failure at one station never affects the others. 35 stations means 35 small independent units. |
| The service and the screen are separate processes | A screen crash must never stop weighing. The service keeps the state; the screen only shows it and sends taps. |
| Offline first, with idempotent sync | The floor network is not reliable. Cartons are stored first and sent later. ERPNext ignores a carton code it already has, so retries never create duplicates. |
| Weigh the closed box before the label | The label is the proof of quantity, so the closed box is weighed against the packs plus the packing material. A carton with a missing pack, an extra pack or the wrong carton or cover does not get a label unless a supervisor accepts it with a reason, and that is recorded. It is on per item (box tolerance above 0), so an item whose packing weight nobody measured is not affected. |
| Print every label | The label is the proof of quantity, so a carton is not finished until its label printed. Packing is blocked until the label is printed or a supervisor records that it was labelled by hand. |
| The carton code is made on the Pi | It has to exist before the network does. Ten characters from an alphabet without look-alike letters, after the station code. |
| Login by name tile plus PIN, or a badge scan | Operators are on a shared touch screen with gloves and fast hands. Names are shown as tiles, then a keypad. A badge scanner types the badge code like a keyboard. ERPNext holds only hashes, and the station gets hashes, so login also works offline. |
| Target and tolerance come from ERPNext per item | Never hard-coded. Changing a product is a master data change. |
| Dashboard and Dispatch tabs on hold | Decided to focus on the weighing, printing and login flow first. |

## Hardware

| Part | Notes |
|---|---|
| Raspberry Pi 4, hostname `station-01` | Raspberry Pi OS, user `station`. Runs a Wayland desktop (labwc). |
| 800x480 touch screen | Fixed size the UI is designed for. |
| Scale OPAL004 | Bluetooth. The station reads kilograms as text lines. |
| Label printer Helett H30C Pro | Bluetooth, 203 dpi, speaks TSPL. Loaded and verified with 50x25 mm labels. 35x25 mm labels, three across, were used earlier. Direct thermal stock only. |
| Optional USB badge scanner | Acts as a keyboard. Built in code; not confirmed on the real Pi in these docs. |

## Glossary

| Term | Meaning |
|---|---|
| Pack | One weighed bundle of containers. Accepted when its weight stays steady in range for the pack hold (10 seconds by default, set per item in ERPNext). |
| Pack hold, Box hold | How long a pack, or the closed box, must stay steady inside its window before it counts (default 10 s and 3 s, whole seconds). Per item, with site defaults in ERPNext. The screen counts it down. |
| Box weigh | Weighing the closed box after the last pack (or an early close) and comparing it with the expected gross weight. On for an item exactly when its Box Tolerance is above 0. |
| Packing weight | Weight of the empty carton and cover, in grams, per item. Added to the packs to get the expected gross weight. |
| Expected gross weight | The sum of the accepted pack weights plus the packing weight. |
| Box tolerance | How many grams the closed box may differ from the expected gross weight (10 to 2000 g, and below the lightest accepted pack). 0 switches box weigh off for the item. |
| Net and gross | Net is the sum of the pack weights; it is what stock, Shift Run output and productivity use. Gross is the box reading, and it is what the label prints when the box was weighed. For a carton that was not box weighed, gross equals net. |
| Box override | A supervisor accepting a box outside its window, with one of four reasons. Recorded on the carton, with the supervisor. |
| Item | The product being packed. Has a target weight, a tolerance, packs per carton, and pieces per pack. |
| Carton | A box holding the configured number of packs. Closed when full, or early as a partial carton. Has a unique code. |
| Partial carton | A carton closed before it is full. The label says so and shows the real count. |
| Station | One weighing place: Pi, screen, scale, printer. Has a station code such as `S01`. |
| Operator | A person logged in at a station. Role is Operator or Supervisor. |
| Supervisor | An operator who may confirm special actions: close a carton early, void a carton, accept a wrong box, reprint a label that already printed, record a label done by hand, and use the Devices screen. |
| Shift | A working period. Shift runs and stock reports live in the ERPNext app, not on the station. |
| Sync | Sending closed cartons and label results to ERPNext, and pulling item and operator data back. |

## The two repositories

| Repository | Holds |
|---|---|
| OneBook-ERP/packstation-pi (this one) | Everything on the Pi: weighing, screen, printing, local store, sync worker. |
| OneBook-ERP/ob-packstation | The ERPNext app: Pack Station, Carton and Pack Operator records, the station API, shift runs, stock posting, reports, floor plan. |

The contract between them is the HTTP API below. Upgrade the ERPNext app before the stations: an
old app without an endpoint is tolerated (see the notes), but a new field is only used once the
app knows it.

### The station API

All calls go to `<erp_url>/api/method/ob_packstation.api.<name>` with the header
`Authorization: token <api_key>:<api_secret>`. Timeout 10 seconds. The station is identified by
its API user on the ERP side; the station code is also sent in the carton body.
Defined in `src/packstation/sync.py`.

| Endpoint | Verb | Station sends | ERP answers (in `message`) | When |
|---|---|---|---|---|
| `get_station_config` | GET | Query values: `sync_pending` (number of cartons waiting), `scale_state`, `printer_state`, `software_version` (text, up to 64 characters). Only these, only when known. | `item`, `item_name`, `target_weight_grams`, `tolerance_grams`, `packs_per_carton`, `items_per_pack` (optional, default 1), `packing_weight_grams`, `box_tolerance_grams`, `pack_hold_seconds`, `box_hold_seconds` (optional: missing means 0, 0, 10, 3), and `items`: a list of the same fields for every item this station may pack. | Every 10 s when due, and on the operator's Refresh button. |
| `get_station_operators` | POST (empty body) | Nothing. POST so a caching proxy never keeps hashes. | `operators`: list of `operator_id`, `full_name`, `role`, `pin_salt`, `pin_iterations`, `pin_hash`, `badge_hash`; plus `badge_salt`, `badge_iterations`. | Right after each config pull that got any answer. |
| `receive_carton` | POST | `{"carton": {...}}` with fields below. | `created` (true or false) and, when it took the label, `label_status`. | Each closed, unsynced carton, oldest first. |
| `update_label` | POST | `carton_code`, `label_status` (Printed or Skipped), `label_printed_at`, `skipped_by`, `reason`. | Status code only. | Once per carton whose label result the ERP does not have yet. |
| `update_reprint` | POST | `carton_code`, `reprint_count`. | Status code only. | After a reprint. The ERP keeps the higher count, so repeating is harmless. |

Carton fields in `receive_carton`: `carton_code`, `station_code`, `item`, `item_name`,
`pack_count`, `packs_per_carton`, `items_per_pack`, `qty`, `total_weight_grams`,
`target_weight_grams`, `tolerance_grams`, `is_partial`, `closed_at`, `reprint_count`,
`operator_id`, `closed_by_id`, the box fields below, the label fields (`label_status`, `label_printed_at`,
`label_skipped_by`, `label_skip_reason`, only once the label printed or was skipped), and
`packs`: a list of `sequence`, `weight_grams`, `weighed_at`.

Box fields in `receive_carton`, sent with every carton: `box_weighed` (true only when the box reading was taken), `packing_weight_grams`, `box_tolerance_grams` (both as copied when the carton opened), `expected_gross_grams` and `gross_weight_grams` (both null unless box weighed), `box_override` (true when a supervisor accepted the box), `override_reason` and `override_supervisor` (null unless overridden). `total_weight_grams` stays the net. The reply gains `box_weighed`, the value the ERP stored. Fixture files shared with the app repo: `tests/fixtures/box_contract/` (checked by `tests/test_box_contract.py`).

Version skew. Upgrade the ERPNext app before the stations.

| Combination | What happens |
|---|---|
| New app, old station | The carton has no box keys and is stored as not box weighed, gross equal to net. |
| Old app, new station | The config has no box keys: box weigh off, holds 10 s and 3 s. A carton that carries box data is synced, but the old app ignores the keys (expected from the app's design; not re-run against an old app here), so the box data stays only on the Pi, and the station logs once `The ERP did not store the box weight (older ob_packstation app)` when the reply has no `box_weighed`. |

How the station treats the answers:

| ERP answer | Station does |
|---|---|
| 200 | Carton marked synced. |
| 5xx, 401, 403, 404, 408, 425, 429, or no answer | Keeps the carton, waits and retries. Delay starts at 5 s, doubles, caps at 300 s. |
| Any other 4xx on a carton (the app refuses, among others, `box_weighed` true without a gross above 0, a `box_weighed` or `box_override` that is not true or false, and an override without a reason) | Carton is quarantined (never retried by itself) and the reply text is stored. The top bar shows how many "need attention". The local command `retry_failed` puts them back in the queue; the screen has no button for it. |
| 404 on `update_label` | Treated as "ERP app too old": label results stay pending, logged once. |
| Invalid item data (target at or below 0, tolerance not between 0 and the target, packs per carton not a whole number above 0, a hold or packing weight outside its limits, a box tolerance that is not 0 or 10 to 2000 g and below the lightest accepted pack) | The pull is refused and the cached item stays. A bad extra item is left out; the others stay. |

Unknown to this document: how the ERP maps the API user to the Pack Station record, and exactly
what it does with `qty`. Read the ob-packstation repository for that.
