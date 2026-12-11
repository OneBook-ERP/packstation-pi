# Weigh-and-Pack Station Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A one-station demo where a Raspberry Pi 4 weighs packs against a target window, counts 10 per carton, prints a uniquely coded label, and syncs the carton and its pack weights to ERPNext without duplicates, even after being offline.

**Architecture:** A headless Python station service owns the devices (scale, printer), the weighing rules, a SQLite store and the sync worker. A separate PySide6 app on the touch display only shows state and sends taps over a local socket. ERPNext gets a new custom Frappe app `ob_packstation` (doctypes Pack Station, Carton, Carton Pack plus a small API). Scale and printer sit behind transport interfaces so wired and Bluetooth versions, and simulated ones, are interchangeable.

**Tech Stack:** Python 3.13 (Pi runs 3.13.5), PySide6 6.12, SQLite, `requests`, `pyserial`, pytest and pytest-qt (offscreen), Frappe/ERPNext version-16, Pilot bench tooling.

**Spec:** `docs/superpowers/specs/2026-12-08-weigh-and-pack-station-design.md`

## Global Constraints

- Target pack weight 4.500 kg, accept 4.400-4.600 kg, 10 packs per carton. All three are per-item ERPNext master data, never hard-coded in station logic.
- A pack is accepted when its weight stays in the window for 1 second (1000 ms), then the platform must read under 50 g before the next pack counts.
- Out-of-range packs are not logged. No undo: a mistaken pack means voiding the carton and restarting. A partial carton closes only by explicit action and the label shows the real pack count.
- Carton code: station-prefixed, QR-readable, generated on the device, unique, never regenerated. A reprint reuses the code and is logged.
- Each Carton stores the target weight and tolerance it was weighed under. Master-data changes apply from the next carton.
- Stations are fixed to one item. No stock postings in this plan.
- Weighing and printing never depend on the internet or ERPNext being reachable.
- Display is 800x480 on a Raspberry Pi 4 (8 GB). Pi 3 is development only.
- ERPNext side targets Frappe 16.50 / ERPNext 16.52. Dev site `waorder.localhost` on bench `ssie`, run via `cd /Users/harris/pilot && uv run pilot -b ssie frappe --site waorder.localhost <cmd>`. Follow `/Users/harris/pilot/CLAUDE.md` for the ERPNext app: functions around 25 lines, no abbreviations, tests for behaviour changes, `ruff` clean, no plan files in its repo.
- Do not touch `ob_waorder`, `onebook` or other apps. Do not print or store tokens from `site_config.json`.
- The station repo is `/Users/harris/projects/frappe-box/station` (package `packstation`). The throwaway `spikes/operator-ui/app.py` is the visual reference only.

## Review Focus

- A sync response is lost after ERPNext saved the carton, then the station retries: ERPNext must not create a second carton (Task 3, Task 8).
- Power is cut mid-carton: after reboot the carton resumes with the packs already accepted and the same code (Task 4).
- The scale reading bounces across the window edge (4.399/4.401): the 1-second hold restarts and no pack is double-counted (Task 5).
- The scale disconnects mid-pack or sends garbage or an overload line: the state becomes "scale not connected", no pack is accepted, no crash (Task 6, Task 9).
- The Pi has no real-time clock and boots with a wrong time: hold timing uses a monotonic clock, and each synced carton also records the server receive time (Task 5, Task 3).

---

## Part A: ERPNext app (`/Users/harris/pilot/benches/ssie/apps/ob_packstation`)

### Task 1: Create and install the `ob_packstation` app

**Files:**
- Create: the app via Pilot or `bench new-app` equivalent (run `uv run pilot --help` to find the command), module `Pack Station`, MIT licence, its own git repo inside `apps/`.
- Test: `ob_packstation/tests/test_install.py`

**Interfaces:**
- Produces: installed app `ob_packstation` on `waorder.localhost`.

- [ ] **Step 1: Write failing test** `test_app_is_installed` asserting `"ob_packstation" in frappe.get_installed_apps()`.
- [ ] **Step 2: Run it** with `pilot -b ssie frappe --site waorder.localhost run-tests --app ob_packstation`. Expected: FAIL (app missing).
- [ ] **Step 3: Create the app, add it to the bench and install it on `waorder.localhost`.**
- [ ] **Step 4: Run the test.** Expected: PASS.
- [ ] **Step 5: Commit** in the app repo: `feat: scaffold ob_packstation`.

### Task 2: Doctypes Pack Station, Carton, Carton Pack

**Files:**
- Create: doctype folders `pack_station`, `carton`, `carton_pack` under the module.
- Test: `tests/test_doctypes.py`

**Interfaces:**
- Produces doctypes:
  - **Pack Station**: `station_code` (unique, short, used as code prefix), `item` (Link Item), `target_weight_grams` (Int), `tolerance_grams` (Int), `packs_per_carton` (Int), `api_user` (Link User), `last_seen` (Datetime), `enabled` (Check).
  - **Carton**: `carton_code` (unique, name), `station` (Link Pack Station), `item` (Link Item), `pack_count` (Int), `total_weight_grams` (Int), `target_weight_grams`, `tolerance_grams`, `is_partial` (Check), `closed_at` (Datetime, station time), `received_at` (Datetime, server time), `reprint_count` (Int), `status` (Select: Closed, Voided), optional `company`, `warehouse`, `batch_no`, `work_order`, child table `packs`.
  - **Carton Pack** (child): `sequence` (Int), `weight_grams` (Int), `weighed_at` (Datetime).

- [ ] **Step 1: Tests**: `test_carton_code_is_unique` (inserting two Cartons with the same code raises `DuplicateEntryError`), `test_carton_totals_match_packs` (total_weight_grams equals sum of pack weights, pack_count equals row count, enforced in `validate`).
- [ ] **Step 2: Run to confirm FAIL.**
- [ ] **Step 3: Define the three doctypes as above and add `Carton.validate` for the totals check.** Carton and Pack Station are not submittable.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: pack station, carton and carton pack doctypes`.

### Task 3: Station API: config, receive carton (idempotent), public lookup

**Files:**
- Create: `ob_packstation/api.py`
- Test: `tests/test_api.py`

**Interfaces:**
- Produces (all whitelisted):
  - `get_station_config() -> dict` with `station_code`, `item`, `item_name`, `target_weight_grams`, `tolerance_grams`, `packs_per_carton`. Resolves the station from the calling user's Pack Station.
  - `receive_carton(carton: dict) -> dict` accepts the Carton payload (code, packs list, targets, closed_at, is_partial, reprint_count), returns `{"carton_code": ..., "created": bool}`. A second call with the same code returns `created: false` and changes nothing. Sets `received_at` to server time and updates the station's `last_seen`.
  - `lookup_carton(code: str) -> dict` allow-guest, read-only, returns only `carton_code`, `item_name`, `pack_count`, `total_weight_grams`, `closed_at`, `is_partial`, `status`. Unknown code returns `{}`.

- [ ] **Step 1: Tests**: `test_receive_carton_is_idempotent` (two identical calls, one record, second returns `created: False`), `test_station_cannot_post_for_another_station` (payload for a different station raises `PermissionError`), `test_lookup_exposes_no_pack_weights` (response keys are exactly the six listed), `test_lookup_unknown_code_returns_empty`, `test_get_station_config_returns_item_master_values`.
- [ ] **Step 2: Run to confirm FAIL.**
- [ ] **Step 3: Implement the three functions.** Idempotency via `frappe.db.exists("Carton", code)` guarded by catching `DuplicateEntryError` for the race.
- [ ] **Step 4: Run tests.** Expected: PASS. Also run `uv run ruff check` in the app. Expected: clean.
- [ ] **Step 5: Commit** `feat: station api with idempotent carton receive`.

---

## Part B: Station software (`/Users/harris/projects/frappe-box/station`)

### Task 4: Package skeleton, config, SQLite store

**Files:**
- Create: `station/pyproject.toml`, `src/packstation/__init__.py`, `config.py`, `store.py`, `codes.py`
- Test: `tests/test_store.py`, `tests/test_codes.py`

**Interfaces:**
- Produces:
  - `StationConfig(station_code: str, erp_url: str, api_key: str, api_secret: str, db_path: Path)` and `StationConfig.from_file(path: Path) -> StationConfig`.
  - `generate_carton_code(station_code: str) -> str`, format `<STATION>-<10 uppercase base32 chars>`, QR-friendly (no lowercase, no `0/O/1/I`).
  - `CartonStore(db_path)` with `open_carton(item, target_g, tolerance_g, packs_per_carton) -> CartonRecord`, `add_pack(carton_id, weight_g, at)`, `current_open_carton() -> CartonRecord | None`, `close_carton(carton_id, is_partial: bool) -> CartonRecord`, `void_carton(carton_id)`, `mark_printed(carton_id)`, `mark_reprinted(carton_id) -> int`, `unsynced_cartons() -> list[CartonRecord]`, `mark_synced(code)`. WAL mode with `synchronous=FULL`.
  - `CartonRecord` dataclass: `id, code, item, target_g, tolerance_g, packs_per_carton, packs: list[PackRecord], status, is_partial, closed_at, reprint_count`.

- [ ] **Step 1: Tests**: `test_codes_are_unique_in_100k` (no duplicates, all match the regex and avoid ambiguous characters), `test_open_carton_survives_reopen` (open carton, add 3 packs, build a new `CartonStore` on the same file, `current_open_carton()` has same code and 3 packs), `test_partial_close_records_real_count`, `test_voided_carton_is_not_synced`, `test_reprint_keeps_code_and_increments_count`.
- [ ] **Step 2: Run to confirm FAIL.**
- [ ] **Step 3: Implement.** Store owns all carton state; no other module writes SQLite.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: station store, config and carton codes`.

### Task 5: Weighing rules

**Files:**
- Create: `src/packstation/weighing.py`
- Test: `tests/test_weighing.py`

**Interfaces:**
- Produces: `PackCounter(target_g: int, tolerance_g: int, packs_per_carton: int, hold_ms: int = 1000, empty_below_g: int = 50, clock: Callable[[], float] = time.monotonic)` with `feed(weight_g: int | None) -> Verdict` where `None` means scale unavailable, `accepted_packs -> list[int]`, `reset()`. `Verdict` has `state` (one of `empty`, `too_light`, `too_heavy`, `in_range`, `accepted`, `carton_full`, `scale_unavailable`), `delta_g` (grams to add or remove, 0 in range), `hold_remaining_ms`, `accepted_weight_g` (set only on the accepting call).

- [ ] **Step 1: Tests with a fake clock**: `test_accepts_after_one_second_in_window` (4510 g fed for 1000 ms yields `accepted` once), `test_requires_empty_platform_between_packs`, `test_window_edge_bounce_restarts_hold` (4399/4401 alternating never accepts and never counts twice), `test_boundaries_inclusive` (4400 and 4600 accepted, 4399 and 4601 not), `test_too_light_reports_grams_to_add` (4150 gives `delta_g == 350`), `test_none_blocks_acceptance` (hold timer resets on `None`), `test_carton_full_after_ten`, `test_uses_injected_clock_not_wall_clock`.
- [ ] **Step 2: Run to confirm FAIL.**
- [ ] **Step 3: Implement** as a small state machine; no I/O, no threads.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: pack counter with hold and empty reset`.

### Task 6: Scale transports

**Files:**
- Create: `src/packstation/scale/base.py`, `simulated.py`, `serial_scale.py`
- Test: `tests/test_scale.py`

**Interfaces:**
- Produces: `class Scale(Protocol)` with `read() -> ScaleReading | None` (non-blocking, latest reading) and `close()`. `ScaleReading(weight_g: int, is_stable: bool, received_at: float)`. `SimulatedScale.set_weight(weight_g: int)` and `.disconnect()`. `SerialScale(port: str, baud: int, parser: Callable[[bytes], ScaleReading | None])` reading in a background thread; returns `None` when no valid line arrived within 2 seconds. The real parser is written when the scale and its protocol sheet arrive (Task 14).

- [ ] **Step 1: Tests**: `test_simulated_scale_returns_set_weight`, `test_disconnect_returns_none`, `test_serial_scale_returns_none_after_silence` (use a pty pair, send nothing, expect `None` within 2.5 s), `test_serial_scale_ignores_garbage_lines` (garbage, then a valid line via a fake parser, only the valid reading appears).
- [ ] **Step 2: Run to confirm FAIL.**
- [ ] **Step 3: Implement the three modules.**
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: scale interface, simulated and serial transports`.

### Task 7: Label rendering and printer transports

**Files:**
- Create: `src/packstation/printing/label.py`, `zpl.py`, `tspl.py`, `transport.py`
- Test: `tests/test_printing.py`

**Interfaces:**
- Produces: `LabelContent(carton_code, item_name, pack_count, total_weight_g, closed_at, station_code, is_partial)`. `render_zpl(content: LabelContent) -> bytes`, `render_tspl(content: LabelContent) -> bytes` for a 4x6 inch, 203 DPI label with QR plus text. `class PrinterTransport(Protocol)` with `send(data: bytes)`. Implementations: `RawDevicePrinter(path: str)` (e.g. `/dev/usb/lp0`), `SerialPrinter(port: str)` (Bluetooth serial), `SimulatedPrinter` (records bytes). Selecting ZPL vs TSPL is configuration.

- [ ] **Step 1: Tests**: `test_zpl_contains_code_and_count` (output contains the code, `10` pack count, and `^BQN`), `test_partial_label_shows_real_count_and_partial_marker`, `test_tspl_contains_code`, `test_simulated_printer_records_bytes`.
- [ ] **Step 2: Run to confirm FAIL.**
- [ ] **Step 3: Implement.** Layout text and sizes are the builder's call within one 4x6 label.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: label rendering and printer transports`.

### Task 8: Sync worker

**Files:**
- Create: `src/packstation/sync.py`
- Test: `tests/test_sync.py`

**Interfaces:**
- Consumes: `CartonStore.unsynced_cartons/mark_synced`, `StationConfig`.
- Produces: `SyncWorker(store, config, session: requests.Session | None = None)` with `push_pending() -> int` (count synced; stops at first failure, never raises on network errors), `pull_config() -> ItemConfig | None` where `ItemConfig(item, item_name, target_g, tolerance_g, packs_per_carton)`, and `run_forever(interval_s: float = 10.0)`. Retry backoff doubles from 5 s to a 300 s cap and resets on success. An ERPNext reply with `created: false` counts as synced.

- [ ] **Step 1: Tests with a fake HTTP server**: `test_push_marks_synced_on_created_or_duplicate`, `test_lost_response_then_retry_does_not_duplicate` (server saves the carton but the first reply is dropped, second push gets `created: false`, station marks synced once), `test_offline_leaves_cartons_pending_and_does_not_raise`, `test_backoff_doubles_and_caps_at_300s`, `test_pull_config_caches_to_store`.
- [ ] **Step 2: Run to confirm FAIL.**
- [ ] **Step 3: Implement.** Auth header is `token <api_key>:<api_secret>`.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: idempotent sync worker with backoff`.

### Task 9: Station service and local interface

**Files:**
- Create: `src/packstation/service.py`, `ipc.py`, `__main__.py`
- Test: `tests/test_service.py`

**Interfaces:**
- Consumes: Scale, PrinterTransport, CartonStore, PackCounter, SyncWorker.
- Produces: `StationService(config, scale, printer, store, counter_factory)` with `tick() -> StationState` (one polling step, called every 100 ms), `close_carton(partial: bool = False) -> CartonRecord` (prints the label, marks printed, new carton opens on next pack), `void_carton()`, `reprint_last()`. `StationState` is the JSON-serialisable snapshot the UI renders: `verdict`, `weight_g`, `pack_count`, `packs_per_carton`, `carton_code | None`, `item_name`, `sync_pending`, `is_online`. `ipc.py` serves it over a Unix domain socket `/run/packstation/ui.sock` as JSON lines: the service pushes a state line each tick, the UI sends `{"cmd": "close_carton" | "close_partial" | "void" | "reprint"}`.

- [ ] **Step 1: Tests with simulated devices**: `test_ten_in_range_packs_then_close_prints_one_label`, `test_partial_close_prints_real_count`, `test_scale_unavailable_blocks_acceptance`, `test_restart_resumes_open_carton` (service rebuilt on same store keeps pack count and code), `test_printer_failure_keeps_carton_closed_and_reprintable` (label failure never loses or reopens the carton), `test_ipc_round_trip_state_and_command`.
- [ ] **Step 2: Run to confirm FAIL.**
- [ ] **Step 3: Implement.** `__main__` wires real or simulated devices from `StationConfig` and runs the tick loop and sync worker thread.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: station service with local interface`.

### Task 10: Qt operator app

**Files:**
- Create: `src/packstation/ui/app.py`, `ui/client.py`, `ui/theme.py`
- Test: `tests/test_ui.py` (pytest-qt, `QT_QPA_PLATFORM=offscreen`)

**Interfaces:**
- Consumes: the JSON-line socket from Task 9.
- Produces: `OperatorWindow(client)` fullscreen at 800x480 reproducing the spike's layout and colours (grey empty, amber too light, red too heavy, green in range/accepted, blue carton full). Adds: "Scale not connected" state (red-grey, accept disabled), a "Close early" action for partial cartons that asks for confirmation and shows the real count, a "Void carton" action with confirmation, and a reprint button after closing. Counter shows accepted packs ("3 packs accepted"), the status line says what to do next.

- [ ] **Step 1: Tests**: `test_in_range_state_is_green_with_hold_countdown`, `test_too_light_text_says_add_grams` (350 g shown for 4150 g), `test_scale_unavailable_shows_not_connected_and_disables_close`, `test_close_early_requires_confirmation`, `test_close_button_enabled_only_when_full`.
- [ ] **Step 2: Run to confirm FAIL.**
- [ ] **Step 3: Implement.** The window is state-driven only; it holds no weighing logic.
- [ ] **Step 4: Run tests.** Expected: PASS. Then run it with the simulated scale on the Pi 4 display and compare against the spike screenshots.
- [ ] **Step 5: Commit** `feat: qt operator app`.

### Task 11: Deployment on the Pi and end-to-end demo

**Files:**
- Create: `deploy/packstation-service.service`, `deploy/packstation-ui.service`, `deploy/install.sh`, `docs/demo-runbook.md`
- Test: `tests/test_e2e_sim.py` (service plus a stub ERPNext server, no hardware)

**Interfaces:**
- Consumes: everything above.
- Produces: two systemd units (service, then UI after it), an installer that creates a virtualenv, installs the package and writes the config file, and a runbook.

- [ ] **Step 1: Write `test_e2e_sim`**: simulated scale feeds ten 4500 g packs, close, simulated printer receives one label, stub server receives one carton with ten packs, then the stub goes offline, a second carton is closed, the stub returns, and the second carton arrives exactly once.
- [ ] **Step 2: Run to confirm FAIL, then fix until PASS.**
- [ ] **Step 3: Verify against the real dev site**: create one Pack Station and an API user on `waorder.localhost`, point the Pi (`192.168.1.8` at the time of writing) at the bench's LAN address (the bench currently serves `127.0.0.1:8102`, so it must be bound to the Mac's LAN IP for the Pi to reach it). Run ten simulated packs and confirm one Carton with ten Carton Pack rows appears and `lookup_carton` returns it as a guest.
- [ ] **Step 4: Cut the network on the Pi, close another carton, restore it, confirm it arrives once.** Expected: one new Carton, no duplicate.
- [ ] **Step 5: Commit** `feat: deploy units and end-to-end demo`.

---

## Part C: Hardware bring-up (blocked on purchases and the printer)

### Task 12: Real scale parser

Blocked until the scale is bought and its serial protocol sheet or a sample output is available.

**Files:** Create `src/packstation/scale/protocols/<model>.py`; Test `tests/test_scale_protocol.py` using captured sample lines.

**Interfaces:** Produces `parse_<model>(line: bytes) -> ScaleReading | None`.

- [ ] **Step 1: Capture 20+ real lines** from the scale into `tests/fixtures/<model>.txt`, including an unstable reading, zero, and an overload line if the scale can produce one.
- [ ] **Step 2: Tests**: `test_parses_stable_reading`, `test_unstable_flag_is_false_while_settling`, `test_overload_returns_none`, `test_garbage_returns_none`.
- [ ] **Step 3: Implement the parser.** Run with the real scale on the Pi through the USB-serial adapter; confirm the demo flow with a real 4.5 kg pack.
- [ ] **Step 4: Commit** `feat: <model> scale parser`.

### Task 13: Real printer

Blocked: the Helett H30C Pro beeps with a dead feed button and its command language is unconfirmed.

- [ ] **Step 1: Power-reset and re-test the Helett** per the troubleshooting list. If it recovers, send the ZPL then TSPL test labels from `render_zpl`/`render_tspl` through `RawDevicePrinter` over USB on the Pi.
- [ ] **Step 2: Choose the language that prints**, set it in `StationConfig`, and print a real carton label from the demo flow.
- [ ] **Step 3: If it never works**, buy a TSC TE244 or Zebra ZD421, repeat steps 1-2, and record the result in `docs/demo-runbook.md`.
- [ ] **Step 4: Commit** `docs: printer verified and configured`.

### Task 14: Operator screen adoption from the Punit app

Source: the customer's current app (photo reviewed with the user). Adopt only what needs no new decision: a per-packet table with totals, device status icons, a manual config refresh, and a responsive layout that uses a larger display when present. Out of scope until the user answers: items-per-packet quantity, product switching, label size, Dashboard/Dispatch tabs.

**Files:**
- Modify: `src/packstation/service.py` (additive `StationState` fields, `refresh_config` command), `src/packstation/sync.py` (only if a public `pull_config_now()` is missing), `src/packstation/ui/app.py`, `ui/theme.py`
- Create: `src/packstation/ui/packets.py` (packet table widget)
- Test: `tests/test_service.py`, `tests/test_ui.py`

**Interfaces:**
- Produces on `StationState` (additive, defaults keep old JSON valid): `pack_weights_g: list[int]` (accepted packs of the open or just-closed carton, in order), `total_weight_g: int`, `config_age_s: int | None` (seconds since the item config was last pulled; None if never). New IPC command `{"cmd": "refresh_config"}` replies `{"ok": true, "refreshed": bool}` and triggers an immediate config pull.
- Produces `PacketTable(QWidget)` with `set_packs(weights_g: list[int], packs_per_carton: int, waiting_text: str)`: one row per slot, accepted rows show the weight in kg and a check mark, the next slot shows "Waiting for stable in-range weight", later slots show a dash; footer "Total packets: N / 10" and "Total weight: X.XXX kg".

- [ ] **Step 1: Tests (service):** `test_state_lists_accepted_pack_weights_and_total` (three accepted packs appear in order with their grams, total is their sum, and after a restart the same list is rebuilt from the store); `test_refresh_config_command_pulls_now` (a fake worker records one immediate pull, reply `refreshed: true`, `config_age_s` resets to 0); `test_state_json_without_new_fields_still_loads` (old payload parses with defaults).
- [ ] **Step 2: Tests (UI):** at 1024x600 the layout shows the packet table beside the weight; at 800x480 it shows a compact two-line chip strip instead (all ten slots visible, no clipping with the 1.3x wide-font scale); the footer totals update; device icons: scale icon turns fault-coloured on `scale_unavailable`, printer icon on `printer_error`, sync label shows pending/failed counts as today; a "Refresh" button is present, sends `refresh_config`, shows "Config updated N min ago" from `config_age_s` and a failure notice if the reply is `ok: false`.
- [ ] **Step 3: Implement** the state fields and command (service), the `PacketTable` and the responsive layout switch on window width (breakpoint 900 px), the status icons in a slim top bar, and the refresh control. The weight stays the dominant element. Keep every existing guarantee: scale fault first, busy lock after commands, notice persistence, closed screen text, double-tap guard.
- [ ] **Step 4: Verify** `.venv/bin/pytest -q` passes and take offscreen screenshots at 800x480 and 1024x600 for: empty, in-range, three accepted, carton full, closed, scale fault. Run it on the Pi 4 display and compare.
- [ ] **Step 5: Commit** `feat: packet table, device icons and config refresh on the operator screen`.

### Task 15: Quantity per carton and configurable label size

Decided with the user (2026-12-08): the proof to a buyer is a piece count, so each carton records a quantity, and the label size is configuration (default 100 x 75 mm, the size on the customer's current template; confirm against the media loaded in the printer during Task 13).

**Files:**
- Modify (ERPNext app): Pack Station (`items_per_pack`), Carton (`items_per_pack`, `qty`), `api.py` (config, receive, lookup)
- Modify (station): `store.py` (additive columns), `sync.py` (config parse and payload), `service.py`, `printing/label.py`, `printing/zpl.py`, `printing/tspl.py`, `ui/app.py`, `config.py`
- Test: `tests/test_store.py`, `tests/test_sync.py`, `tests/test_service.py`, `tests/test_printing.py`, `tests/test_ui.py`, and the app's `tests/test_api.py`

**Interfaces:**
- ERPNext: `get_station_config()` also returns `items_per_pack: int`; `receive_carton` accepts `items_per_pack` and `qty` (`qty == pack_count * items_per_pack` is validated, mismatch is a ValidationError); `lookup_carton` adds `qty` to the guest fields (now eight fields; update its tests and the stated field list).
- Station: `ItemConfig.items_per_pack: int` (> 0, default 1 when the server omits it); `CartonRecord.items_per_pack` snapshotted at open and `CartonRecord.qty -> int` (`pack_count * items_per_pack`); `LabelContent` gains `qty: int` and `items_per_pack: int`; `StationConfig.label_width_mm: int = 100` and `label_height_mm: int = 75`; renderers take width and height in dots (`mm * 203 / 25.4`) from the config instead of the fixed 812x1218.

- [ ] **Step 1: Tests:** a carton of 10 packs at 100 items has `qty == 1000`; a partial carton of 3 packs has `qty == 300` and the label shows 300 and PARTIAL; the label text contains the quantity and "by weight check"; ZPL `^PW`/`^LL` and TSPL `SIZE` follow the configured size (100x75 gives 800x600 dots); a very long item name and a 24-char code still fit at 100x75 (no field beyond the label width or height; if the lines do not fit vertically, drop the lowest-priority line first: station, then closed time); ERPNext rejects a payload whose `qty` disagrees with packs times items per pack; old databases migrate with `items_per_pack = 1`; the UI shows "N packs - Q pieces" on the counter and in the closed text.
- [ ] **Step 2: Implement** per the interfaces; keep every earlier guarantee (carton snapshot of config, idempotent sync, blocked-while-unprinted).
- [ ] **Step 3: Verify** the full station suite and the app tests pass; render both label languages to a text dump for a 100x75 label and check coordinates against the size.
- [ ] **Step 4: Commit** (one commit per repository) `feat: carton quantity and configurable label size`.

### Task 16: Product switching at carton boundaries

Decided with the user (2026-12-08): operators switch products at the station, only when no carton is open and no label is waiting; confirm with the customer how often this happens before the pilot.

**Files:**
- Modify (ERPNext app): new child doctype `Pack Station Item` (table `items` on Pack Station), `api.py`
- Modify (station): `store.py`, `sync.py`, `service.py`, `ui/app.py`, `ui/client.py`
- Test: as in Task 15

**Interfaces:**
- ERPNext: `Pack Station Item` rows: `item` (Link Item), `target_weight_grams`, `tolerance_grams`, `items_per_pack`, `packs_per_carton`, `enabled`; the existing station-level item and settings remain as the default row; `get_station_config()` returns `{"station_code": ..., "default_item": ..., "items": [ItemConfig fields per row]}` (old single-item keys still returned for the current default for backward compatibility); `receive_carton` accepts any item listed for the calling station (an item not in the list is flagged for review, never rejected, per Task 2's rule).
- Station: the store caches the list (`save_item_list(items)`, `get_item_list()`), `StationState.items: list[{"item", "item_name"}]` and `active_item: str`; IPC command `{"cmd": "select_item", "item": "<code>"}` replies ok only when no carton is open and none is pending a label, otherwise `{"ok": false, "error": "Finish the open carton first"}`; the choice is persisted in the store and logged (time, old item, new item); a new carton snapshots the active item's settings; the PackCounter is rebuilt with the new target and tolerance.
- UI: an item picker control (touch-sized list overlay) on the top bar showing the active item; disabled with a short reason while a carton is open or a label is pending; confirmation overlay "Switch to <item>? Target 4.500 kg +- 0.100".

- [ ] **Step 1: Tests:** switching with an open carton is refused with the message; switching with a pending unprinted label is refused; a successful switch changes target and tolerance for the next carton and the old carton keeps its own snapshot; the switch survives a restart; a station with only one item shows no picker; the ERPNext config returns the list and the old keys; cartons of a non-listed item are accepted and flagged.
- [ ] **Step 2: Implement** per the interfaces.
- [ ] **Step 3: Verify** the full suites, an end-to-end simulation test that switches items between two cartons and checks both arrive with their own snapshots, and screenshots of the picker at 800x480 and 1024x600.
- [ ] **Step 4: Commit** (one commit per repository) `feat: switch products at carton boundaries`.

**Not in this plan (held by the user):** Dashboard and Dispatch tabs. Dispatch (scanning cartons to build Delivery Notes) is a later project that gets its own design first.

### Task 17: Device connection flow (scale and printer)

Requested by the user (2026-12-08). A guided dialog for connecting devices, reachable from the status icons and shown automatically at start when a device is missing.

- Overlay "Devices" with one row per device (Scale, Printer): state (Connected / Searching / Not found / Error with reason), the port or name in use, and actions Test and Reconnect. Scale test shows a live reading; printer test prints a small test label (blocked while a carton is unprinted).
- Connection kind selectable per device: Scale = USB serial (RS-232 adapter) | Bluetooth | Simulated; Printer = USB | Bluetooth | Simulated. Bluetooth pairing (scan, pick, pair) only if the Pi's BlueZ allows it without sudo; otherwise show the exact command for the installer and keep USB paths working. Choice persisted in station config; changing the printer mode over unprinted labels is refused (existing guard).
- Never blocks weighing in simulation; with a real device missing, the operator screen shows the existing blocked state and a "Connect device" button that opens this dialog.
- Service exposes `{"cmd":"devices"}` (status list), `{"cmd":"test_device","device":"scale|printer"}`, `{"cmd":"set_device","device":...,"kind":...,"port":...}`, `{"cmd":"scan_devices"}`.
- Hardware-blocked parts (real scale protocol, real Helett printer) stay with Tasks 12 and 13; this task builds the flow against the simulated and serial/raw transports.

### Task 18: Close, print and label animation

Requested by the user (2026-12-08).

- When the last pack of a carton is accepted (or a partial carton is closed): an in-window overlay sequence: "Closing carton" (boxes fill and a lid closes), then "Printing label" (label preview card slides out of a printer slot, like a card terminal), then "Label printed - stick it on the carton" with the code in large text. The same slide-out animation plays for Reprint, with "Reprint n" shown.
- Driven by real state, not timers: the animation holds on "Printing label" until the printer reports done; on failure it shows the printer error with Retry and the existing supervisor Skip. Minimum display time 1.2 s so it is readable; no animation delays packing beyond the existing rules.
- Respect a "reduce motion" station setting (static steps). Animations must hold 25+ fps on the Pi 4 at 800x480; measure and report, fall back to a lighter animation if not.

### Task 19: Operator login flow

Requested by the user (2026-12-08). Needs the user's confirmation of the identity method before dispatch (default below).

- Default: a Pack Operator doctype in ERPNext (name, operator id, 4-6 digit PIN stored hashed, enabled, stations allowed), synced to the station cache so login works offline. Operator logs in by tapping a name tile and entering the PIN, or by scanning an ID badge barcode. Auto-lock after N minutes idle (default 15) and at shift end; logout button on the top bar.
- Each carton records `operator` (at open) and `closed_by`; the operator is shown on the label only if configured; skip-label and reprint record the operator.
- No operator logged in: weighing is shown but packing is not counted (clear message); supervisor role can unlock and manage item switching.

---

## Self-review notes

- **Spec coverage:** Pi per station and native Qt app (Tasks 9-11); ERPNext app, doctypes, API and public lookup (1, 2, 3); offline, idempotent sync (8); rules and codes (4, 5); wired and Bluetooth devices (6, 7, 12, 13); production image, fleet tooling and read-only filesystem are deliberately deferred by the spec.
- **Open items carried over:** scale model and protocol, Helett state, Onebook Cloud allowing a custom app and tokens on version-16 (run a spike before relying on Part A in production).
