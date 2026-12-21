# Open points: weigh-and-pack station + ERPNext (ob_packstation)

Last updated 2026-12-11 (end of day). Repos: station `OneBook-ERP/packstation-pi` (local `station/`), ERPNext app `OneBook-ERP/ob-packstation` (local `/Users/harris/pilot/benches/ssie/apps/ob_packstation`). Dev site `waorder.localhost`, served at `http://<mac>:8102`. Ledgers with every ruling: the app's `.superpowers/sdd/<plan>/progress.md` (git-ignored) and `station/.superpowers/sdd/2026-12-08-weigh-and-pack-station/progress.md`.

## A. Decisions only the user can make

1. **Onebook Cloud**: can the customer's plan install a custom app and create API users? Biggest risk: everything built is an ERPNext custom app. If no: posting can still use the standard API, but reports, workspace, Shift Run and settings need another route.
2. **Shift-end lock** on the station (lock when a shift ends): keep or drop? Unanswered.
3. **417 vs 404 fix**: a new station on an old ERPNext app marks label updates as rejected. Fix it, or keep the rule "upgrade the ERPNext app before the stations" (documented)?
4. **Pi to ERPNext address**: the dev Mac's IP changed (192.168.1.x to 192.168.0.109). Use the Mac's `.local` name in the Pi config (tested, works) or a router address reservation. Production will use the Onebook URL.
5. **S01 posting mode**: S01 is in Shift Close on the dev site (real cartons wait in the open shift). Keep for demos or switch back?
6. **Operator hours**: now derived from first to last carton per operator. Do we add station login/logout session events for exact hours?
7. **Roll weights** (level 2): measured roll start/end weights instead of one input number per shift. Build or not?
8. **Backdating**: entries post on the date the job runs (not the shift end). Accepted for now; revisit if a customer needs month-end accuracy.

## B. Needed from the customer (real numbers)

- Real item data: sheet size, container weight, scrap %, foil kg per box. The BOMs on the dev site use a placeholder 11.5 kg per 1 Box (a 10 kg carton x 1.15).
- Targets per station and item (pieces per hour) for the productivity views.
- Shift pattern (dev uses Morning 06-14, Evening 14-22, Night 22-06).
- Press to station layout: one press feeds three weighing stations (confirmed); how many presses in total?
- Standard ratio per item if it differs from 1.15.

## C. Before a customer pilot

- Revert S01 to target 4500 g +/- 100 g (it is 200 g +/- 50 g for testing).
- Pi: heatsink or fan, proper 5 V 3 A supply.
- Background workers (queue `long`) and the scheduler must run in production, or shift close and per-carton posting sit queued and Offline entries are not written.
- Workstation production capacity >= number of items packed at the same time (dev: Press Line 1 = 3).
- Replace placeholder BOMs, shifts and targets; set floor positions on Pack Station forms (Floor X/Y from 1).
- Clear the demo data (see E).
- Update the Pi software from the repo to match the current station build (login, telemetry); test with the real label roll.
- One-shift trial at the customer; revisit the numbers.

## D. Phase 4: hardening for 35 stations (not started)

- Remote update and rollback for all Pis, plus an alert when a station goes offline.
- Supervised void and reverse for a wrong carton; visible backlog for stations that are behind.
- Secrets off the Pi in plain text (API key and secret in `config.json`), non-default Pi login.
- Scale calibration log.
- Fix for the 417/404 label-update case (decision A3).

## E. Demo data on the dev site (clean before the pilot)

Shift Run SR-2026-00001 (posted), demo cartons `S01-DEMO-*`, Work Orders MFG-WO-2026-00001/2, Job Cards PO-JOB00001/2, stock entries MAT-STE-00001..00005, 2000 kg foil receipt, test Employees HR-EMP-00001..4, Pack Operators OP1..OP4, shifts, foil/scrap items, BOMs for Round 500ML T/T and Rect 750ML W/T, 17 older real test cartons ("Not Applicable"), Workstation Press Line 1 (capacity 3), the three demo items made stock items with serial numbers and the Stock Settings serial switch ON (not reversible once items have serials), Pack Station Settings with posting ON.

## F. Login flow on the station (testing now)

Built and unit-tested, never run on the real Pi until now. Needs PINs on the Pack Operators (Set PIN on the operator form; 4 to 6 digits), `"login_required": true` in the Pi's `config.json`, a service restart. Check: PIN login, wrong-PIN lockout (5 wrong = 60 s), logout (tap name, tap again within 3 s), auto-lock (15 min idle), badge scan with a USB scanner, handover of an open carton, supervisor actions (switch item, label done by hand), what happens when the network is down. Test operators and PINs exist on the dev site (kept in a local file outside both repos). Status 2026-12-11: PINs set, `login_required` is on for the Pi, login screen shows on the Pi with the Onebook logo; the walk-through of PIN login, lockout, logout, auto-lock and supervisor prompts is still to be reported by the user.

## G. Phase 3 (management views): built, to verify and review

Built and unit-tested: station fields (floor position, target pieces per hour), Station Status Log + scheduler, Productivity by Station/Operator, Day-End Stock, Station Downtime, Floor Plan page. All of Phase 3 is browser click-tested, reviewed and fixed, and pushed (app repo up to 64fd726). Still to do: README is done; set real floor positions and targets for each station.
Known caveat found 2026-12-11: a Bluetooth-address printer reports 'searching' (Not tested yet) after every station service restart until the first successful print or Test; the floor plan and Station Downtime treated that as a Printer fault. Fix planned in the app (treat printer 'searching' as untested, not a fault); the station itself is unchanged.
Known caveats: empty scale/printer state counts as healthy on the floor plan; Downtime Total rows may double count overlapping kinds; Day-End Stock carton counts are as of now; Productivity ignores single-carton days for rates.

## H. Known limitations and parked minors

- Cancelling an engine-created Work Order/Job Card of a closed Shift Run is refused (Repost reuses them); double-cancel of a per-carton entry residual; amendment of older entries; Production Plan lock order; draft over-room with auto_submit off; BOM process loss with Carton basis untested; Posting User field editable by managers.
- Shift Run: late cartons attach to the line's open run; operator hours derived; a Job Card's time logs for a single carton are 1 minute long; Material Balance reads the standard ratio at report time (changing it later re-flags old runs); ratio chart is an unweighted average per shift name.
- Station: residual Bluetooth-name newline spoof risk; Pi cooling; `login_required` off on the Pi until PINs exist.
- Code hygiene: three unused-variable warnings in tests (`test_shift_desk.py:418`, `test_shift_run.py:344,506`); a few older Minor review items (M-2, M-6, M-8 of the final Shift Run review: see the review file).

## I. Added 2026-12-11

- Branding: Onebook logo is on the station login screen. Still planned: Pi top bar and splash, carton label, ERPNext Website Settings / Navbar Settings / Letter Head (see each repo's docs/branding.md).
- Screen sharing: wayvnc runs on station-01 (TigerVNC to `station-01.local:5900`); it listens on all addresses of the Pi. Lock to one address if the Pi is ever on a shared network.
- Pi updates are still a manual file copy into the venv (no build tools there). Proper remote update and rollback is Phase 4.
- The Pi's Bluetooth printer shows 'searching, not tested yet' after each station restart until the first print or Test; the app now treats this as untested, not a fault.

## J. Master box weigh (built 2026-12-12, not yet tried on hardware)

- Hardware test on station-01 is still to do: the 13-step script is in [design/2026-12-12-master-box-weigh.md](design/2026-12-12-master-box-weigh.md) (Task 15, step 3). Back up `~/packstation/station.db` first and upgrade the ERPNext app before the station.
- Real packing weight (empty carton plus cover) per item is not measured yet; the dev site uses 350 g for `Round 500ML T/T`. Box tolerance is 0 (off) for every other item until a manager sets it.
- Scale capacity and what the OPAL004 sends near or above its limit are unknown; the box step must never accept an overload (hardware test step 12).
- Dev site has four test cartons (S01-JJAH7Q9CJA, S01-88PS2N6SV6, S01-SABYF4R7ER, S01-8N9H5WYRES) in open Shift Run SR-2026-00003; no role can delete a Carton, so they count when that run closes.
- A supervisor-recorded override was not exercised on the dev site (login was off); cover it in hardware test step 7.
- `pairing_pin` needs a supervisor and is refused while the station is locked: pairing times out if the supervisor auto-locks during the 60 s wait.
- Minor items parked in the review ledger: `close_weighed_carton` does not guard gross <= 0 (callers always pass a real reading), a markup-only override reason is stored as "(no text)".
