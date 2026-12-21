# Master box weigh, item hold times and supervisor-only configuration

Status: design, 2026-12-12. Decisions the user approved are stated as facts. Calls I made are marked
**Ruling:** with the reason and what it costs if it is wrong. Repos: station
`/Users/harris/projects/frappe-box/station` (package `packstation`), ERPNext app
`/Users/harris/pilot/benches/ssie/apps/ob_packstation`. Every "today" statement was checked against the
code on 2026-12-11 (station 1229 tests, app 655 test functions).

## 1. Intent

The label is the proof of quantity. Today the label weight is the sum of the accepted pack weights; the
closed box itself is never weighed, so a carton missing a pack, holding an extra pack or packed with the
wrong carton or cover still gets a label. The station must weigh the closed box, compare it with what it
should weigh, and print the label only when the box is right, or when a named supervisor accepts it with a
reason. At the same time the hold times become item settings (today one constant), and everything that is
configuration on the station is closed to operators.

### What the code does today (the baseline)

- `weighing.PackCounter` accepts a pack after a steady hold of `HOLD_MS = 1000`; `config.py` requires
  `0 < scale_stale_after_s < HOLD_MS / 1000`.
- When the Nth pack is accepted the verdict becomes `carton_full` and the operator presses **Close carton
  and print label** (`ui/app.py`, command `close_carton`). The label prints at once with
  `sum(pack weights)` as `WEIGHT`. **Close early** (`close_partial`) and **Void carton** (`void`) need only a
  confirmation, no supervisor. **Reprint label** needs nothing.
- Supervisor-confirmed today (`_authorize_supervisor`): `select_item`, `skip_label`, and `set_device` when it
  changes the device. The Devices screen opens for anyone logged in (top bar icons, **Connect device**,
  **Printer setup** on a failed label, and once automatically at start); `scan_devices`, `test_device` and the
  pairing commands need no supervisor, and `devices`/`scan_devices`/pairing even work on the login screen.
- The station has no screen that edits label settings, holds or tolerances: label settings live in
  `config.json`, item settings come from ERPNext.
- ERPNext: the weighing settings (target, tolerance, packs per carton, items per pack) live on **Pack
  Station** (default item) and **Pack Station Item** rows, not on Pack Item Standard. **Pack Item Standard**
  is a child table of **Pack Station Settings** with `item` and a required `ratio`. Carton
  `total_weight_grams` must equal the sum of its pack rows (`Carton.validate_totals`); Shift Run `net_kg`,
  Material Balance, Productivity and the Floor Plan all read `total_weight_grams`.

## 2. Goals, non-goals, anti-goals

Goals
- After the last pack (or a supervisor's early close) the station asks for the closed box, judges it against
  `expected = sum of the accepted pack weights + the item's packing material weight`, within the item's box
  tolerance, after a steady box hold, and prints the label automatically with the box reading.
- Out of range: the screen says how many grams over or under and keeps waiting; the operator re-weighs
  freely. Only a supervisor can accept a box that does not pass, with a reason; all of it is journalled and
  synced.
- Pack hold (default 10 s) and box hold (default 3 s) per item, with site defaults.
- Configuration on the station needs a supervisor, checked in the service, and is hidden from operators.
- Power loss never loses a carton, prints without a weight, or counts a pack twice.

Non-goals
- Editing item settings on the station (they stay ERPNext master data).
- Taring or zeroing the scale from the station.
- A per-station packing weight or box tolerance (site-wide per item only, see Ruling 2).

Anti-goals (a failure even if it works)
- A label printed for a box that was never weighed (when the item weighs boxes) or with a weight that was not
  read off the scale.
- An operator able to accept a wrong box, close early, void, or change a device.
- Packing material counted as aluminium output (Shift Run, Material Balance, stock).

## 3. Approaches considered

| Question | Options | Choice |
|---|---|---|
| Where the box weigh lives | (a) extend `PackCounter` with a box phase; (b) a separate `BoxWeigher` in `weighing.py` sharing an extracted steady-hold helper, driven by the service from the carton's status | (b). The pack counter stays as tested (test_hold_stability, test_weighing unchanged); the box has a different window, hold, band and an "empty first" rule, and its state must survive a restart, which only the stored carton status can give. |
| Where the carton phase is kept | (a) in memory; (b) a new carton status `weighing` in SQLite | (b). Restart recovery and "never printed without a weight" come from the store, as packs do today. |
| Hold times | per item vs per station | Per item (approved), site defaults on Pack Station Settings (Ruling 3). |
| Where an override is authorised | (a) UI only; (b) service: `accept_box` refuses without a supervisor, like `skip_label` | (b), reusing `_authorize_supervisor` (logged-in supervisor, or a supervisor PIN/badge sent with the command). |
| Listing overridden boxes | new report vs a filter on Carton Register | A filter and columns on Carton Register (cheapest; same roles, same date range). |

## 4. Decided design

### 4.1 Item settings and fallbacks

ERPNext **Pack Item Standard** (child of Pack Station Settings, one row per item, site-wide) gains:

| Field | Type | Blank / 0 means | Limits |
|---|---|---|---|
| `packing_weight_grams` | Int | 0 g of packing | 0 to 20000 |
| `box_tolerance_grams` | Int | box weigh **off** for the item | 0, or 10 to 2000, and below the lightest accepted pack (`target - tolerance`) on every enabled station that packs the item |
| `pack_hold_seconds` | Int | site default | 0, or 1 to 60 |
| `box_hold_seconds` | Int | site default | 0, or 1 to 30 |

`ratio` becomes optional: 0/blank means the Default Input to Output Ratio (otherwise at least 1, as today).
**Pack Station Settings** gains `default_pack_hold_seconds` (Int, default 10, 1 to 60) and
`default_box_hold_seconds` (Int, default 3, 1 to 30); unset (a Single saved before the fields existed)
reads as 10 and 3 through `shift_run.apply_defaults`. Resolution per item: item value, else site default,
else built-in 10 / 3.

**Ruling 1: box weigh is on for an item exactly when its box tolerance is above 0.** There is no site-wide
default box tolerance or packing weight. Reason: a site default would switch box weigh on for items whose
packing weight nobody measured, and every box would fail. Cost if wrong: after the upgrade nothing changes
until a manager fills the two fields per item (one row each); an item left at 0 keeps today's Close-button
flow.

**Ruling 2: packing weight and box tolerance are site-wide per item (Pack Item Standard), not per station.**
Reason: the carton and cover belong to the item, and 35 stations would otherwise need 35 edits. Cost if wrong:
two lines packing the same item in different cartons cannot be told apart; the fix is two more fields on Pack
Station Item later.

**Ruling 3: site defaults for the holds live on Pack Station Settings, not per Pack Station.** Reason: the hold
depends on the scale and the product, not on the place; one value to change. Cost if wrong: one Int field on
Pack Station later.

**Ruling 4: holds are whole seconds.** Cost if wrong: a 1.5 s box hold is not possible.

**Ruling 5: the box tolerance must be at least 10 g (two OPAL divisions) and below the lightest accepted
pack.** Reason: below 10 g the steady band (half the tolerance) is under one scale division and a box could
never hold; at or above a pack weight a box missing a pack would pass. Checked in ERPNext when Pack Station
Settings or a Pack Station is saved, and again on the station when the config is pulled.

### 4.2 The carton state machine (station)

Carton `status` in SQLite: `open`, `weighing` (new), `closed`, `voided`. A carton snapshots, when it opens,
its target, tolerance, packs per carton, items per pack (as today) and now `packing_weight_g`,
`box_tolerance_g`, `pack_hold_s`, `box_hold_s`. Config changes apply from the next carton.

```mermaid
stateDiagram-v2
    [*] --> open: first pack accepted
    open --> open: pack accepted (not the last)
    open --> weighing: last pack accepted [box weigh on] (same write as the pack)
    open --> weighing: supervisor closes early [box weigh on]
    open --> closed: Close carton button when full / supervisor early close [box weigh off] (today's flow)
    weighing --> weighing: box out of range, lifted, replaced, scale lost, restart
    weighing --> closed: steady box inside the window for the box hold (gross = hold mean)
    weighing --> closed: supervisor accepts the steady box reading with a reason (override)
    open --> voided: supervisor void
    weighing --> voided: supervisor void
    closed --> closed: label printed / failed / retried / reprinted / skipped by supervisor (as today)
```

Inside `weighing` the box verdicts are:

| Verdict | When | Operator text (status line) |
|---|---|---|
| `box_clear` | The platform has not read empty since the box step began (the last pack is still on it, or after a restart) | `Carton complete - clear the scale, close the box, then put the box on the scale` |
| `box_empty` | Platform empty | `Put the closed box on the scale` |
| `box_too_light` / `box_too_heavy` | Loaded, outside expected ± box tolerance | `Box too light by 120 g - check the box and weigh again` / `Box too heavy by 130 g - check the box and weigh again` |
| (same, steady for the box hold) | as above and steady | the same text plus a second line `Still wrong after checking? A supervisor can accept the box`, and the **Accept box (supervisor)** button appears |
| `box_in_range` | Inside the window, hold running | `Box OK - hold steady 2 s` with the hold bar |
| `box_accepted` | Hold complete inside the window | The carton closes and the label prints (closed screen, as today) |
| `scale_unavailable` | No fresh reading | `Scale not connected - box weigh waits for the scale - carton kept with 10 packs` |

Rules (all in `BoxWeigher`, mirrored by tests):
- Window: `|reading - expected_gross_g| <= box_tolerance_g`. The difference shown is `expected - reading`
  (positive = light), as for packs.
- The platform must read under 50 g once after the box step begins before any box reading counts.
  **Ruling 6: this also applies after a restart.** Reason: one rule, and the last pack left on the platform
  is never judged as a box. Cost if wrong: after a power cut the operator lifts and replaces the box once.
- Steadiness is the pack rule: every reading within ± the band of the hold's centre, no drift between the
  halves; band = `min(scale_stable_band_g, box_tolerance_g // 2)`, at least 1 g; an unstable reading from the
  scale restarts the hold.
- Acceptance needs the last `box_hold_s` of readings both steady and all inside the window; one reading
  outside restarts the acceptance clock (flicker across the edge never accepts). The gross weight is the
  rounded mean of those readings.
- The steady reading of a box that is outside the window is offered for an override (`steady_g`); it is
  cleared the moment the reading moves.
- Lifting the box (empty) or a scale loss restarts the hold. Nothing is stored until acceptance or override.

**Ruling 7: `closed_at` is the moment the box weight is accepted (or overridden), the label's time.**
Packs weighed late in one shift and boxed in the next belong to the next shift, as a late Close does today.
Cost if wrong: a few cartons per shift change move to the neighbouring Shift Run.

**Ruling 8: a partial (early) box uses the same packing weight.** Reason: the same carton and cover are used.
Cost if wrong: partial boxes fail and need a supervisor override until a "partial packing weight" field exists.

Atomic writes (station store): the pack that fills a box-weighed carton and the move to `weighing`
(`expected_gross_g`, `weigh_started_at`) are one transaction; box acceptance writes `status = closed`,
`gross_weight_g`, `box_weighed_at`, `closed_at`, `closed_by_id` and the override fields in one transaction,
and only then is the label sent. A `weighing` carton is the "current carton" (`current_open_carton`), refuses
packs, is never synced and never printed. Resulting guarantees after a power cut:

| Cut happens | After restart |
|---|---|
| Between packs | `open` carton with its packs (as today). |
| After the last pack | `weighing` carton with all its packs, box step from `box_clear`, no label. |
| During the box hold | Same; the hold starts again. |
| After acceptance, before or during the print | `closed`, unprinted: packing is blocked and the label job shows "Label not printed", the operator taps **Print label** (first print, not a reprint) with the stored gross. |

A carton stuck in `weighing` blocks the station's screen (it is the only thing the station will do), shows
`waiting since HH:MM`, and offers **Void carton (supervisor)**. It is not visible in ERPNext until it closes.

The tick that accepts the box closes the carton and hands the label to a print thread (`print_runner`,
injected; tests run it inline), so the 100 ms tick loop is never held by the printer.

### 4.3 Hold times on the screen

The pack hold and the box hold come from the carton's snapshot. `Verdict` and `StationState` gain
`hold_total_ms`. While a hold runs the status line counts down in whole seconds (`In range - hold steady 7 s`,
`Box OK - hold steady 2 s`, rounded up) and a thin hold bar under the status line fills from left to right;
when the reading leaves the window or moves, the verdict changes and the bar disappears and starts again
from empty next time.

**Ruling 9: operators see the target and accept window (as today) and, in the box step, the expected box
weight and its window; the hold seconds appear only as the countdown.** Range line in the box step:
`Box 10.350 kg = packs 10.000 kg + packing 0.350 kg   (accept 10.300 - 10.400 kg)`, with `   PARTIAL`
appended for an early close. Nothing on the station edits any of it.

`config.py`: `scale_stale_after_s` must stay above 0 and below `MIN_HOLD_S = 1` (the shortest hold an item can
have), so the existing limit (below 1 s) is unchanged in effect; `HOLD_MS` is no longer imported by config.
`PackCounter(hold_ms=1000)` keeps its parameter default so the existing counter tests are untouched; the
service always passes the item's hold.

### 4.4 Supervisor and permission matrix (checked in the service)

| Action (command) | Operator | Supervisor logged in | Operator + supervisor PIN/badge | Login off |
|---|---|---|---|---|
| Log in / out, Refresh config, dismiss notice, weigh packs and boxes | yes | yes | - | yes |
| Switch item between cartons (`select_item`) | **yes (today: supervisor)** | yes | - | yes |
| Close carton when full, box weigh off (`close_carton`) | yes | yes | - | yes |
| Close early (`close_partial`) | **no (today: yes)** | yes | yes | yes |
| Void open or weighing carton (`void`) | **no (today: yes)** | yes | yes | yes |
| Accept a wrong box (`accept_box`, new) | no | yes | yes | yes |
| Print an unprinted label (`reprint` of a carton without `printed_at`) | yes | yes | - | yes |
| Reprint a printed label (`reprint` of a printed carton) | **no (today: yes)** | yes | yes | yes |
| Label done by hand (`skip_label`) | no | yes | yes | yes (unchanged) |
| Device overview (`devices`, read-only) | yes | yes | - | yes |
| Devices screen actions (`scan_devices`, `test_device`, `set_device`, `pairing_pin`, `pairing_cancel`) | **no (today: yes; `set_device` only on a change)** | yes | yes (service accepts it; the UI only opens the screen for a logged-in supervisor) | yes |
| Label settings, holds, tolerances | no screen exists; stays so | - | - | - |

Ruling 10: item switch becomes operator-allowed, as the user decided; this is a change from today
(`select_item` was supervisor-confirmed). Cost if wrong: one line back in `SUPERVISOR_COMMANDS` and the
service check. Ruling 11: close early, void and reprint of a printed label become supervisor-only (the brief
assumed close early already was; it was not). A reprint puts a second label with the same code into the
world (anti-goal "a code on two cartons"), so it is supervisor-only; retrying a label that never printed is
the first label and stays with the operator. `scan_devices` and the pairing commands leave the
login-screen whitelist (`COMMANDS_WHILE_LOCKED`); `devices` stays.

UI visibility (operators): no Devices entry point at all. The scale and printer icons stay in the top bar as
status (an operator must see a fault) but do nothing when tapped; **Connect device** and **Printer setup** are
hidden and the status line ends with `- call a supervisor`; the automatic Devices opening at start happens
only for a logged-in supervisor or with login off. In-flow supervisor actions stay visible with the suffix
`(supervisor)` and open the existing supervisor PIN/badge overlay: **Close early (supervisor)**, **Void
carton (supervisor)**, **Accept box (supervisor)**, **Reprint label (supervisor)**; an unprinted label shows
**Print label**. A supervisor who wants the Devices screen logs in at the station (badge or tile); the open
carton keeps its operator and the takeover is journalled, as today.

**Ruling 12: with `login_required` off (demo) behaviour is unchanged: everything is open, no confirmation,
journal entries carry no operator.** Reason: there are no identities to check, and this is the existing,
tested behaviour of `_authorize_supervisor`. The service logs `Login is off: supervisor actions need no
confirmation` once at start. Cost if wrong: a production station misconfigured with login off is fully open
(the shipped `config.example.json` has login on).

Override flow: **Accept box (supervisor)** (only while a steady out-of-range reading exists) → reason picker
with four fixed buttons → confirmation → supervisor overlay → command `accept_box` with `reason`,
`weight_g` and the supervisor fields. **Ruling 13: the reasons are a fixed list** (`Different carton or cover
used`, `Box damaged or wet`, `Packs re-checked by hand`, `Other - supervisor will explain`), because the
station has no keyboard; the service accepts any non-empty reason up to 200 characters. Confirmation text:
`Accept this box at 10.480 kg?` / `Expected 10.350 kg - the box is 130 g heavy.` / `The label will print
10.480 kg.` The service (**Ruling 14**) records its own current steady reading, and refuses with `The box is
not steady on the scale - wait, then try again` when there is none and with `The weight changed - check the
box and confirm again` when it differs from the confirmed `weight_g` by more than the band. A dead scale
therefore cannot be overridden; the carton waits or is voided. Journal (`operator_events`): kind
`box_override`, the supervisor, the carton, `reading 10480 g, expected 10350 g (+-50 g): <reason>`; early
close journals `close_partial` with the supervisor; void journals the supervisor with `(for <operator>)`.

### 4.5 Data model

Station SQLite `cartons`, additive (`ADDED_COLUMNS`, existing rows get NULL / the default):

| Column | Type | Meaning |
|---|---|---|
| `packing_weight_g` | REAL | snapshot at open (NULL on legacy rows = 0) |
| `box_tolerance_g` | REAL | snapshot; NULL or 0 = box weigh off |
| `pack_hold_s`, `box_hold_s` | INTEGER | snapshot |
| `expected_gross_g` | REAL | net + packing, set when the box step begins |
| `weigh_started_at` | TEXT | when the box step began |
| `gross_weight_g` | REAL | captured box reading; NULL = box not weighed (all legacy cartons) |
| `box_weighed_at` | TEXT | acceptance time |
| `box_override` | INTEGER NOT NULL DEFAULT 0 | supervisor accepted a wrong box |
| `override_reason`, `override_supervisor` | TEXT | reason, supervisor id |

The net is not stored: `CartonRecord.net_weight_g` = sum of the rounded pack weights (one source of truth,
equal to today's `total_weight_grams`). `label_weight_g` = `gross_weight_g` when weighed, else the net: every
legacy carton reprints exactly as before. Item config cache (`ITEM_CONFIG_FIELDS`) gains `packing_weight_g`,
`box_tolerance_g`, `pack_hold_s`, `box_hold_s` with defaults 0, 0, 10, 3 in `ITEM_CONFIG_DEFAULTS`, so a cache
written before the upgrade reads with box weigh off.

ERPNext **Carton**, new section Box (all read-only, immutable after insert, added to `IMMUTABLE_FIELDS`):
`box_weighed` (Check), `packing_weight_grams` (Int), `box_tolerance_grams` (Int), `expected_gross_grams` (Int),
`gross_weight_grams` (Int), `box_override` (Check), `override_reason` (Small Text), `override_supervisor`
(Link Pack Operator). **Ruling 15: `total_weight_grams` stays the net (sum of packs, still validated against
the pack rows); for a carton not box weighed `gross_weight_grams` equals `total_weight_grams` and
`box_weighed` is 0.** Reason: every existing reader of `total_weight_grams` (Shift Run, Material Balance,
Productivity, Floor Plan) keeps reading the net with no change; any reader of gross gets what the label said.
A post-model-sync patch `set_carton_gross_weights` sets `gross_weight_grams = total_weight_grams` on
existing cartons. Cost if wrong: a renamed field later, with a patch.

### 4.6 API and version skew

`get_station_config`: the top-level item keys and every entry of `items` gain the resolved
`packing_weight_grams`, `box_tolerance_grams`, `pack_hold_seconds`, `box_hold_seconds` (old keys unchanged).

`receive_carton` carton body gains: `box_weighed` (bool), `packing_weight_grams`, `box_tolerance_grams`,
`expected_gross_grams` (null unless weighed), `gross_weight_grams` (null unless weighed), `box_override`
(bool), `override_reason`, `override_supervisor` (null unless overridden). The reply gains `box_weighed` (the
stored value). Refused (ValidationError, the station quarantines it as for any 4xx): `box_weighed` true with a
gross that is not a number above 0, a non-boolean `box_weighed`/`box_override`, an override without a reason.
Noted for review, never refused (the carton is proof): expected not equal to net + packing, a box outside its
tolerance without an override, an unknown `override_supervisor` (kept out of the link, like unknown operators).

| Skew | Behaviour | Test |
|---|---|---|
| New app, old station (no box keys in the carton) | Stored with `box_weighed` 0, `gross_weight_grams` = `total_weight_grams`, packing 0 | `test_payload_of_an_older_station_without_box_fields_is_stored_as_not_box_weighed` |
| New app, old station (config) | Extra keys ignored by `read_item_config` today | existing station parsing; contract test |
| Old app, new station (config without box keys) | Box weigh off, holds 10 s / 3 s | `test_an_older_erp_without_box_keys_gives_box_weigh_off_and_default_holds` |
| Old app, new station (carton with box keys) | Old app ignores unknown keys (`insert_carton` reads named fields); the carton syncs, the box data stays only on the Pi; the station logs once `The ERP did not store the box weight (older ob_packstation app)` when its reply has no `box_weighed` | `test_an_older_erp_reply_without_box_weighed_is_logged_once_and_the_carton_is_synced` |

**Ruling 16: hold keys missing from an older app fall back to the built-in 10 s / 3 s, not to today's 1 s.**
Reason: the user set those defaults, and the documented order is "upgrade the ERP app first". Cost if wrong: a
station upgraded before its app holds each pack 10 s until the app is upgraded. An invalid new value from the
ERP is handled like other invalid master data: a bad default item refuses the pull and keeps the cache, a
bad extra item is left out.

### 4.7 Label and reports

Label: same layout and wording (`WEIGHT: 10.350 kg`); the value is `label_weight_g` (box reading when weighed,
else the net). **Ruling 17: no GROSS/NET wording on the label.** Cost if wrong: one text change and the label
layout tests. The ERPNext print format **Carton Label** shows `gross_weight_grams`. `lookup_carton` (public)
adds `gross_weight_grams` and `box_weighed`.

| Quantity | Reads | After this change |
|---|---|---|
| Stock posting (qty by basis Carton/Pack/Piece) | `qty`, `pack_count` | unchanged |
| Shift Run `net_kg`, `output_kg`, scrap, ratio; Material Balance | `total_weight_grams` | unchanged: net |
| Productivity net kg, Floor Plan | `total_weight_grams` | unchanged: net |
| Carton Register | `total_weight_grams` as "Weight (g)" | "Net (g)", new "Gross (g)", "Box Weighed", "Box Override", "Override Reason", "Override By"; new filter **Overridden boxes only** |
| Label, Carton Label print format, lookup | net | gross |

## 5. Scale assumptions (to verify on the Pi, Task 15)

- `EMPTY_BELOW_G = 50` works for both: an empty OPAL platform reads 0.000/0.005 kg, a box is kilograms.
- The OPAL stability rule (20 g over 0.5 s, `scale/protocols/opal.py`) and the 10 g band do not depend on the
  load. Not measured with a box; verify the heaviest box settles inside 3 s.
- The OPAL004 capacity is not in our docs. Assumed above the heaviest box. An overload line that is not a
  weight is refused by the parser, the reading goes stale, and the box step shows "Scale not connected"
  (nothing accepted). Verify what the scale sends when overloaded.
- The box fits on the platform; the station never tares.

## 6. Migration

ERPNext first (`migrate`: new fields, patch for gross on existing cartons), then the stations. On the Pi the
store adds the columns at start (`_upgrade_schema`); legacy cartons have `gross_weight_g` NULL, so they are
"not box weighed", reprint with the net, and sync (if still unsynced) with `box_weighed` false. An `open`
carton from before the upgrade has `box_tolerance_g` NULL and finishes with today's Close-button flow.

## 7. Testing strategy

Unit (`BoxWeigher`, steady-hold extraction, validation), store migration from an old-schema database,
service rigs with a fake clock and an inline print runner, contract fixtures shared by both repos (byte
identical JSON), sync payload equals the fixture, offscreen UI tests for every text and visibility rule, ERPNext
integration tests for settings, config, receive, patch and reports, the simulated end-to-end test, and a
manual hardware script on the Pi (power cut, flicker, re-weigh, override, capacity).

## 8. Risks and open points

- Line speed: a 10 s pack hold is about 9 s more per pack than today (user's default; per item tunable).
- Item settings are site-wide per item (Ruling 2).
- A carton stuck in `weighing` is visible only on its station until it closes or is voided.
- Scale capacity and overload behaviour unknown (Section 5).
- The override reasons are our wording; the customer may want others (a list constant on the station).
- Upgrading a station before the app loses the box fields in ERPNext for those cartons (logged on the Pi).
