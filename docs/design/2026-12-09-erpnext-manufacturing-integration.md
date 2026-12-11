# ERPNext Manufacturing Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Carton close posts finished-goods stock in ERPNext (Mode B receive / Mode A complete Work Order) with one Serial No per carton, plus a Pack Station workspace, desktop icon, dashboard and reports.

**Architecture:** All server work lives in the ERPNext app `ob_packstation` (module "Pack Station"). `receive_carton` enqueues a background posting job after commit; the job is idempotent (one Stock Entry per carton) and writes only `stock_*` fields on the Carton. A scheduler sweeper retries. Workspace, sidebar, desktop icon, number cards, charts and reports ship as app files loaded by `bench migrate`. The station changes only by sending extra telemetry on its config pull.

**Tech Stack:** Frappe/ERPNext v16 (Serial and Batch Bundle, Work Order `make_stock_entry`), Python 3.14 on the bench, Frappe script reports, SQLite station side unchanged.

**Spec:** /Users/harris/projects/frappe-box/docs/superpowers/specs/2026-12-09-erpnext-manufacturing-integration-design.md (approved; Sections 4-8 and 14 are binding).

## Global Constraints

- App repo: /Users/harris/pilot/benches/ssie/apps/ob_packstation (GitHub OneBook-ERP/ob-packstation, branch main). Dev site `waorder.localhost`. Tests: `uv run pilot -b ssie frappe --site waorder.localhost run-tests --app ob_packstation` from /Users/harris/pilot (baseline 130 tests green); lint `uvx ruff check .`; run `ruff format` only on files you touch. Apply schema with migrate on the dev site; never restart the 8102 server.
- `enable_stock_posting` defaults OFF; with it off every existing flow and test behaves exactly as today and new cartons get `stock_status = Not Applicable`.
- Posting never blocks or slows `receive_carton` and never changes its reply. The station API user stays role-less; posting runs as `posting_user` (default Administrator).
- Exactly one Stock Entry per carton (drafts count). The job may change only: `stock_status, stock_entry, stock_mode_used, stock_error, stock_posted_at, stock_attempts, work_order, warehouse, company` on Carton. All other Carton immutability rules from earlier waves stay.
- No made-up cost: a zero valuation rate posts only when the Pack Station Item has `allow_zero_valuation_rate`; otherwise the carton is Failed with "Item has no valuation rate".
- No custom fields on core ERPNext doctypes. Serial tracking only with Carton basis. Mode A requires Manufacturing Settings "Make Serial No / Batch from Work Order" OFF. Mode A uses the Work Order's FG warehouse; `default_target_warehouse` and station override are Mode B only.
- Commits: one per task, message ends with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. Do not push (the controller pushes).
- Roles: `Pack Station Manager` (settings, stations, operators, repost) and `Pack Station User` (read cartons, reports).

## Review Focus

1. A carton synced twice, reposted concurrently, or posted by the sweeper while the job runs creates two entries or two serials.
2. A posting failure (no valuation, no raw material, over Work Order quantity) loses the carton, blocks the next carton, or leaves it stuck Pending forever.
3. Cancelling or deleting the Stock Entry in the desk leaves the Carton claiming Posted.
4. Pack/Piece basis item with serial tracking turned on, or Mode A with the Manufacturing Settings serial switch on, posts garbage serials instead of refusing.
5. Settings with posting off, or a site without the new custom data (older cartons), breaks listing, reports or `get_station_config`.

---

### Task 1: Settings, schema, roles, validation

**Files:**
- Create: `ob_packstation/pack_station/doctype/pack_station_settings/` (Single doctype), roles via `fixtures`-free patch `ob_packstation/patches/create_roles.py` + `patches.txt`
- Modify: `pack_station_item.json`, `pack_station.json`, `carton.json`, `carton.py`, `pack_station.py`, `pack_station_item.py`
- Test: `ob_packstation/tests/test_settings.py`

**Interfaces:**
- Produces `Pack Station Settings` fields: `enable_stock_posting` Check 0, `default_mode` Select (`Receive Finished Goods`|`Complete Work Order`) default Receive, `default_stock_basis` Select (`Carton`|`Pack`|`Piece`) default Carton, `default_target_warehouse` Link Warehouse, `auto_submit` Check 1, `if_no_work_order` Select (`Hold for review`|`Receive as finished goods`), `posting_user` Link User default Administrator, `max_attempts` Int 5. Helper `get_settings()` in `ob_packstation/stock_posting.py` (create the module with only this helper now).
- Pack Station Item: `production_mode` Select (`Use Site Default`, plus the two modes), `stock_basis` Select (`Use Site Default`|`Carton`|`Pack`|`Piece`), `allow_zero_valuation_rate` Check 0. Pack Station: `target_warehouse` Link, `workstation` Link, read-only telemetry `sync_pending` Int, `scale_state` Data, `printer_state` Data, `software_version` Data.
- Carton read-only fields: `stock_status` Select (`Not Applicable`|`Pending`|`Draft`|`Posted`|`Failed`|`Held`|`Cancelled`) default Not Applicable, `stock_entry` Link Stock Entry, `stock_mode_used` Data, `stock_error` Small Text, `stock_posted_at` Datetime, `stock_attempts` Int. Carton.validate allow-list gains these plus `work_order, warehouse, company`.
- `effective_mode(item_row, settings) -> str` and `effective_basis(item_row, settings) -> str` in `stock_posting.py`.

- [ ] **Step 1: Tests (red first):** settings default values; new fields are read-only and not editable through a desk save of Carton (immutability test extended: stock_status change by a normal save is refused, the allow-list change by the posting path works); Pack Station with telemetry fields still saves (modified not bumped is already covered, keep); Settings validation: serial tracking (`has_serial_no`) on an item whose effective basis is Pack/Piece is refused with the exact message "Serial tracking needs the Carton basis"; Pack/Piece basis refused when the item lacks a UOM Conversion for the posting UOM ("Missing UOM conversion Piece for item X") or when stock UOM must be whole and the conversion is fractional; Mode A refused when Manufacturing Settings `make_serial_no_batch_from_work_order` is on ("Turn off 'Make Serial No / Batch from Work Order'"); roles created idempotently; effective_mode/basis resolve Use Site Default.
- [ ] **Step 2: Implement** doctypes JSON, validators (Pack Station Item.validate and Pack Station Settings.validate calling shared functions in `stock_posting.py`), the roles patch with permissions (Manager: all on settings/station/operator/carton read, no carton delete; User: read carton and reports), migrate the dev site.
- [ ] **Step 3: Verify** full app suite green, ruff clean, migrate clean twice.
- [ ] **Step 4: Commit** `feat: pack station settings, stock fields and roles`.

### Task 2: Mode B posting engine

**Files:**
- Modify: `ob_packstation/stock_posting.py`, `api.py` (enqueue only), `hooks.py` (scheduler_events cron every 5 minutes, doc_events for Stock Entry)
- Test: `ob_packstation/tests/test_stock_posting.py`

**Interfaces:**
- Consumes Task 1 settings/helpers.
- Produces `enqueue_posting(code: str) -> None` (called after commit by `receive_carton` only when posting is enabled; sets `stock_status = Pending`), `post_carton(code: str) -> str` (returns resulting `stock_status`), `repost_carton(code: str) -> str` (whitelisted POST, Pack Station Manager, only from Failed/Held/Cancelled), `sweep_pending() -> int`, `stock_quantity(carton, basis) -> float` (Carton: 1; Pack: `pack_count`; Piece: `qty`; transaction UOM Nos/Pack/Piece with conversion factor), doc event handlers `on_stock_entry_submit/cancel/trash(doc, method)` updating the Carton (`Posted`, `Cancelled`, back to `Pending`/`Failed` on delete).

- [ ] **Step 1: Tests (red first):** with posting on and Mode B, receiving a carton creates one submitted Material Receipt into the target warehouse (station override beats default), with the Serial No named by the carton code (Carton basis, serial item) and `stock_status = Posted`; resending the same carton creates nothing; calling `post_carton` twice or concurrently (simulate by calling inside a savepoint after the first) creates one entry; Pack basis posts `pack_count` with correct conversion; zero valuation without the flag -> Failed with the exact message and no entry; with the flag -> posts; `auto_submit` off -> `Draft`, a second `post_carton` does not create another, submitting the draft turns the Carton `Posted`, cancelling the entry turns it `Cancelled`, deleting a draft returns it to `Pending`; a failure increments `stock_attempts`, retries by sweeper up to `max_attempts` then stays Failed; `receive_carton` reply and speed unchanged when posting is on and when the job raises; posting off -> `Not Applicable` and no job.
- [ ] **Step 2: Implement** with a row lock on the Carton (`SELECT ... FOR UPDATE`), re-check `stock_entry`, build the Stock Entry (`purpose` Material Receipt, remarks with carton code and station), use the Serial and Batch Bundle for explicit serials from the carton code, run as `posting_user` via `frappe.set_user`, enqueue with `enqueue_after_commit=True`, scheduler hook, error text trimmed into `stock_error`.
- [ ] **Step 3: Verify** whole suite, ruff, and one manual migrate run.
- [ ] **Step 4: Commit** `feat: post cartons as stock receipts (mode B)`.

### Task 3: Mode A (Work Order completion)

**Files:** Modify `stock_posting.py`; Test: `ob_packstation/tests/test_stock_posting_wo.py`

**Interfaces:** Consumes Task 2. Produces `pick_work_order(carton) -> str | None` (the Carton's pinned `work_order` if open, else oldest submitted Work Order for the item with status Not Started or In Process and quantity remaining, same company), and Mode A branch inside `post_carton` using `erpnext.manufacturing.doctype.work_order.work_order.make_stock_entry(work_order, "Manufacture", qty)`.

- [ ] **Step 1: Tests (red first):** with an open Work Order and a BOM, a carton creates a submitted Manufacture entry that advances `produced_qty`, consumes raw materials per BOM, and gets the Serial No = carton code; a pinned Work Order wins over an older one; no open Work Order -> `Held` ("No Work Order") by default and posted as Mode B when `if_no_work_order` is Receive; Manufacturing Settings serial switch on -> carton Failed with the exact refusal text and no entry; over-production beyond the Work Order -> Failed with ERPNext's error text, repostable after the Work Order is raised; Work Order FG warehouse wins over station/default warehouse; the posting job writes back `work_order`, `warehouse`, `company`.
- [ ] **Step 2: Implement** per interfaces; build test fixtures (Item, BOM, Work Order) in the test module with cleanup.
- [ ] **Step 3: Verify** suite and ruff. **Step 4: Commit** `feat: complete work orders from cartons (mode A)`.

### Task 4: Enable stock tracking actions

**Files:** Modify `pack_station_item.py`, `pack_station_item.json`/form JS (`public/js` or doctype JS), `stock_posting.py`; Test: `ob_packstation/tests/test_enable_tracking.py`

**Interfaces:** Produces whitelisted POST `enable_stock_tracking(item: str) -> dict` (Pack Station Manager): sets `is_stock_item = 1` and, when the effective basis is Carton, `has_serial_no = 1`, refusing with the message "Item X has submitted <doctype> history; use a new item code" whenever ERPNext reports linked submitted documents or stock transactions; and `activate_serial_batch_setting(confirm: int) -> dict` (Pack Station Manager, POST, requires `confirm=1`) that switches Stock Settings "Activate Serial / Batch No for Item" on once.

- [ ] **Step 1: Tests (red first):** converts a fresh item; refuses an item with a submitted Sales Order (message names it); refuses an item with stock ledger entries for `has_serial_no`; refuses without `confirm`; a non-manager gets PermissionError; idempotent on an already-converted item.
- [ ] **Step 2: Implement; add the form button "Enable stock tracking" on Pack Station Item rows and a Settings button for the activation (with a confirmation dialog).**
- [ ] **Step 3: Apply to the three demo items** (Round 500ML T/T, Rect 750ML W/T, Aluminium 750ML) on `waorder.localhost` through the action, set their Pack Station Item `allow_zero_valuation_rate = 1`, enable posting on the dev site in Mode B, and record exactly what was changed in the task report.
- [ ] **Step 4: Verify** suite, ruff. **Step 5: Commit** `feat: enable stock tracking actions`.

### Task 5: Station telemetry (both repos)

**Files:** App `api.py` (`get_station_config`, extra optional args), station `src/packstation/sync.py` and `service.py`; tests in both repos (`ob_packstation/tests/test_api.py`, station `tests/test_sync.py`).

**Interfaces:** `get_station_config(sync_pending=None, scale_state=None, printer_state=None, software_version=None)` stores them on the calling Pack Station without bumping `modified` (validated types/lengths, ignored when absent); the station's config pull sends them from its own state (`sync_pending` int, scale and printer state words as the Devices screen uses, package version string).

- [ ] **Step 1: Tests (red first):** values stored; absent args leave old values; hostile long strings truncated; an old station (no args) works; the station sends the values and an old app that ignores unknown args still works (the app is whitelisted by keyword args: confirm Frappe ignores unknown query args or catches the TypeError path and retries without telemetry once, then remembers).
- [ ] **Step 2: Implement both sides. Step 3: Verify** both suites (station .venv/bin/pytest -q, 1200+ tests; app suite) and ruff. **Step 4: Commit** one per repo `feat: station telemetry on config pull`; the station commit is not deployed to the Pi by this task.

### Task 6: Reports, number cards, charts

**Files:** Create under `ob_packstation/pack_station/report/` (`carton_register`, `station_health`, `posting_exceptions`, `label_exceptions`), `.../number_card/` (7 cards), `.../dashboard_chart/` (3 charts); Test: `ob_packstation/tests/test_reports.py`

**Interfaces:** Script reports with columns/filters per spec Section 8 (Carton Register filters: from/to date, station, item, operator, stock status, label status; Station Health: last_seen age, sync_pending, scale_state, printer_state, software_version, "online" within 5 minutes; Posting Exceptions: Failed and Held cartons with error and a Repost link; Label Exceptions: skipped labels with who and why). Number cards: cartons today, pieces today, cartons waiting to post, failed postings, held (no Work Order), stations seen in the last 5 minutes, labels skipped (30 days). Charts: cartons per day, cartons per station, pieces per item.

- [ ] **Step 1: Tests (red first):** each report returns correct rows/columns for seeded cartons and respects filters; roles: Pack Station User can run them, a plain user cannot; empty site returns empty not error; each number card function returns the right count; charts return series.
- [ ] **Step 2: Implement** reports (SQL via `frappe.qb`, parametrised), card and chart JSON; migrate. **Step 3: Verify** suite, ruff. **Step 4: Commit** `feat: pack station reports, cards and charts`.

### Task 7: Workspace, sidebar, desktop icon, desk UI

**Files:** Create `ob_packstation/pack_station/workspace/pack_station/pack_station.json`, `ob_packstation/workspace_sidebar/pack_station.json`, `ob_packstation/desktop_icon/pack_station.json` (follow the layout in `erpnext/workspace_sidebar` and `erpnext/desktop_icon`), `carton_list.js`, `carton.js`, `pack_station_settings.js`, a Carton label print format; Test: `ob_packstation/tests/test_workspace.py`

**Interfaces:** Workspace "Pack Station" with the 7 cards, 3 charts, shortcuts (Pack Station Settings, Pack Stations, Cartons, Pack Operators, Work Order, BOM, Stock Entry, Serial No, Item) and report links; sidebar items; desktop icon "Pack Station" (Link to the workspace sidebar, icon `package`, roles Pack Station Manager and User); Carton list indicators (stock status, label status); Carton form shows the Stock Entry link, a Repost button calling `repost_carton` for Failed/Held/Cancelled (Manager only), and "Post existing cartons" on the list menu calling a whitelisted `post_existing_cartons(from_date=None, to_date=None, station=None) -> dict` (queues Not Applicable cartons; Manager; refuses when posting is disabled).

- [ ] **Step 1: Tests (red first):** after migrate the Workspace, Workspace Sidebar and Desktop Icon exist with the expected shortcuts and roles; every shortcut link target exists; `post_existing_cartons` queues only Not Applicable cartons in the range and respects permissions and the posting switch; the print format renders the carton code.
- [ ] **Step 2: Implement** the files and JS; migrate; clear cache. **Step 3: Verify** suite, ruff. **Step 4: Commit** `feat: pack station workspace, desktop icon and desk actions`.

### Task 8: End-to-end scenario and docs

**Files:** App `README.md`, `ob_packstation/tests/test_e2e_posting.py`; station `docs/demo-runbook.md` (a short ERPNext-posting section).

- [ ] **Step 1: Test:** 10 cartons through `receive_carton` in Mode B -> 10 submitted Material Receipts, 10 Serial Nos, none on resend; a Mode A run against a Work Order with a BOM; a failing carton listed in Posting Exceptions and repostable once fixed; the number cards reflect all of it.
- [ ] **Step 2: Docs:** README section (modes, settings, roles, enabling tracking, items with history are refused, upgrade order: app before stations, how to repost, what Held means).
- [ ] **Step 3: Verify** both suites and ruff; a final `bench migrate` on a clean copy is not needed. **Step 4: Commit** one per repo `docs: stock posting guide`.

### Final review by the controller (not an implementer task)

After Task 8: whole-branch review on the most capable model, then the controller reviews the implementation personally in the Chrome browser extension against the dev site (workspace, desktop icon, settings form, Carton list and form, each report, cards and charts, posting a carton in both modes), and records screenshots in the app repo's `docs/`.
