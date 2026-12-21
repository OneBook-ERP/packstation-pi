# Master Box Weigh Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Each task follows superpowers:test-driven-development: failing test, run it, implement, run it, full suite, commit.

**Goal:** The station weighs the closed box after the last pack (or a supervisor's early close), accepts it against net packs + packing material within the item's box tolerance after a steady box hold, and prints the label automatically with that weight; only a supervisor can accept a wrong box. Pack and box hold times become item settings. Station configuration is supervisor-only, checked in the service.

**Architecture:** ERPNext holds the item settings (Pack Item Standard, site defaults on Pack Station Settings) and sends them resolved in `get_station_config`; it stores the box result on Carton (net stays `total_weight_grams`). On the Pi a new `BoxWeigher` in `weighing.py` (sharing an extracted steady-hold helper with `PackCounter`) is driven by the service while the stored carton status is `weighing`; acceptance closes the carton in one write and hands the label to a print thread.

**Tech Stack:** Station: Python 3.13, PySide6, SQLite, pytest + pytest-qt offscreen, ruff (line length 100). ERPNext app: Frappe 16.50 / ERPNext 16.52, Python, desk JSON.

**Spec:** `/Users/harris/projects/frappe-box/docs/superpowers/specs/2026-12-12-master-box-weigh-design.md` (read it first; every **Ruling** is binding, and every operator text quoted there is exact).

## Global Constraints

- Two repos. Station: `/Users/harris/projects/frappe-box/station`, tests `.venv/bin/pytest -q` (1229 pass before this plan), spaces, `ruff check` clean. ERPNext app: `/Users/harris/pilot/benches/ssie/apps/ob_packstation`, tabs, tests `cd /Users/harris/pilot && uv run pilot -b ssie frappe --site waorder.localhost run-tests --app ob_packstation [--module ob_packstation.tests.<module>]`, migrate `uv run pilot -b ssie frappe --site waorder.localhost migrate`. Follow `/Users/harris/pilot/CLAUDE.md` in the app (functions around 25 lines, no abbreviations, no plan files in the app repo).
- Commit per task in the task's repo; messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Do not push.
- Standard JSON files (doctypes, report, print format): bump `modified` or migrate skips them. Tests roll back and must pass with the dev site's demo data present (Shift Run SR-2026-00001, station S01, operators OP1..OP4); filter by the test's own records.
- Additive only: no column or field is renamed or removed. `total_weight_grams` stays the net in ERPNext. Old payloads and old caches must keep working (version-skew tests in Tasks 3, 4, 7, 9).
- Names are fixed by the spec: ERPNext/payload `packing_weight_grams`, `box_tolerance_grams`, `pack_hold_seconds`, `box_hold_seconds`, `default_pack_hold_seconds`, `default_box_hold_seconds`, `box_weighed`, `expected_gross_grams`, `gross_weight_grams`, `box_override`, `override_reason`, `override_supervisor`. Station item config `packing_weight_g`, `box_tolerance_g`, `pack_hold_s`, `box_hold_s`; station columns as in spec 4.5.
- Built-in defaults: pack hold 10 s, box hold 3 s. Limits: pack hold 1 to 60 s, box hold 1 to 30 s, packing weight 0 to 20000 g, box tolerance 0 (off) or 10 to 2000 g and below `target - tolerance`.
- Existing station tests keep passing by giving the test item an explicit `pack_hold_s: 1` and no box tolerance (Task 10 changes `tests/rig.py`); any other fixture that weighs with a raw item config gets `"pack_hold_s": 1`. Tests that assert the old permissions (operator void, operator close early, supervisor item switch, operator reprint) are rewritten to the new matrix in Task 11, not deleted.
- Example numbers used throughout: item target 1000 g, tolerance 20 g, 10 packs per carton, 100 items per pack, packing 350 g, box tolerance 50 g, pack hold 10 s, box hold 3 s; ten packs of 1000 g give net 10000 g and expected gross 10350 g (accept 10300 to 10400 g).

## Review Focus

- **Power loss mid-weigh.** Cut after the last pack, during the box hold, between acceptance and print: the carton comes back `weighing` with all packs and no label, or `closed` and unprinted with its gross; never `closed` without a gross when the item weighs boxes, never a pack counted twice (Tasks 8, 10, 15).
- **Scale flicker at the window edge.** Readings alternating 10398/10402 with the upper limit 10400 must never auto-accept; a steady reading straddling the edge is only offered for an override (Task 6). The pack rule must stay exactly as tested by `test_hold_stability.py` after the extraction.
- **Item switched or changed mid-box.** A switch is refused while a carton is `open` or `weighing`; a config pull that changes packing weight, box tolerance or holds mid-carton applies from the next carton (snapshot), Tasks 8 and 10.
- **Version skew both ways.** Old station + new app (carton without box keys, config with extra keys) and new station + old app (config without box keys, reply without `box_weighed`) (Tasks 3, 4, 7, 9).
- **Box lifted and replaced repeatedly, two boxes, last pack left on.** Each lift restarts the hold; nothing is stored before acceptance; the platform must read empty once after the box step begins (also after a restart); a box left on after acceptance blocks the next carton's first pack until lifted (Tasks 6, 10).
- **Permissions in the service, not only the UI.** An operator's socket command for `close_partial`, `void`, `accept_box`, a printed `reprint`, or any device action is refused with `supervisor_needed`; with login off nothing changes (Task 11).

---

### Task 1 [both repos]: The contract (fixtures both sides build against)

**Files:**
- Create station: `tests/fixtures/box_contract/station_config.json`, `carton_box_weighed.json`, `carton_box_override.json`, `carton_not_box_weighed.json`; `tests/test_box_contract.py`.
- Create app: byte-identical copies in `ob_packstation/tests/fixtures/box_contract/`; `ob_packstation/tests/test_box_contract.py`.

**Interfaces (the fixtures are the contract):**
- `station_config.json`: a `get_station_config` reply `{"message": {...}}` with the old keys (`station_code`, `item`, `item_name`, `target_weight_grams` 1000, `tolerance_grams` 20, `packs_per_carton` 10, `items_per_pack` 100, `default_item`) plus `packing_weight_grams` 350, `box_tolerance_grams` 50, `pack_hold_seconds` 10, `box_hold_seconds` 3, and `items` with that item and a second item `ITEM-NOBOX` with `box_tolerance_grams` 0, `packing_weight_grams` 0, holds 10 and 3.
- `carton_box_weighed.json`: `{"carton": {...}}` with today's keys (10 packs of 1000 g, `total_weight_grams` 10000, `qty` 1000) plus `box_weighed` true, `packing_weight_grams` 350, `box_tolerance_grams` 50, `expected_gross_grams` 10350, `gross_weight_grams` 10362, `box_override` false, `override_reason` null, `override_supervisor` null.
- `carton_box_override.json`: same with `gross_weight_grams` 10480, `box_override` true, `override_reason` "Different carton or cover used", `override_supervisor` "SUP1".
- `carton_not_box_weighed.json`: `box_weighed` false, `packing_weight_grams` 0, `box_tolerance_grams` 0, `expected_gross_grams` null, `gross_weight_grams` null, `box_override` false, reason and supervisor null.

- [ ] **Step 1:** Write `test_contract_fixtures_have_the_agreed_keys_and_types` in each repo: loads the four files and asserts the exact key set of each carton and config item, the types (int, bool, str or None), and `expected_gross_grams == total_weight_grams + packing_weight_grams` in both weighed fixtures. Run: FAIL (no files).
- [ ] **Step 2:** Write the fixtures (once, then copy). Run both tests: PASS. `cmp` the two directories: identical.
- [ ] **Step 3:** Commit in each repo: `test: box weigh contract fixtures`.

### Task 2 [app]: Item standards and site hold defaults

**Files:** Modify `pack_station/doctype/pack_item_standard/pack_item_standard.json` (+4 Int fields, `ratio` not required, label "Input to Output Ratio (blank: site default)"), `pack_station/doctype/pack_station_settings/pack_station_settings.json` (new section "Box Weighing" with `default_pack_hold_seconds` default 10 and `default_box_hold_seconds` default 3) and `.py` (validate calls the new checks), `pack_station/doctype/pack_station/pack_station.py` (`validate_items` and the header item call `validate_station_against_standards`), `shift_run.py` (`apply_defaults`, `validate_ratios`, `get_io_ratio`). Create `ob_packstation/item_standards.py`, `tests/test_item_standards.py`.

**Interfaces:**
```python
DEFAULT_PACK_HOLD_SECONDS = 10
DEFAULT_BOX_HOLD_SECONDS = 3
PACK_HOLD_RANGE = (1, 60)
BOX_HOLD_RANGE = (1, 30)
PACKING_WEIGHT_RANGE = (0, 20000)
BOX_TOLERANCE_RANGE = (10, 2000)   # 0 = box weigh off
def weighing_standards(items: list[str]) -> dict[str, dict]
    # item -> {"packing_weight_grams", "box_tolerance_grams", "pack_hold_seconds", "box_hold_seconds"},
    # resolved: item row value, else site default, else built-in; an item without a row gets 0, 0, defaults
def box_tolerance_problem(box_tolerance: int, target: int, tolerance: int) -> str | None
def validate_standard_rows(settings) -> None          # ranges per row
def validate_standards_against_stations(settings) -> None
def validate_station_against_standards(station) -> None
```
`apply_defaults` sets unset `default_pack_hold_seconds` to 10 and `default_box_hold_seconds` to 3; `validate_ratios` refuses a ratio below 1 only when it is set (non-zero); `get_io_ratio` skips rows whose ratio is 0.

- [ ] **Step 1: Failing tests** in `TestItemStandards`:
  - `test_an_item_without_a_standard_gets_box_weigh_off_and_the_site_hold_defaults` → `{"packing_weight_grams": 0, "box_tolerance_grams": 0, "pack_hold_seconds": 10, "box_hold_seconds": 3}`.
  - `test_blank_holds_on_a_standard_fall_back_to_the_site_defaults` (site 8 and 4, row 0 and 0 → 8 and 4; row 12 and 2 → 12 and 2).
  - `test_unset_site_defaults_read_as_ten_and_three`.
  - `test_hold_limits_are_enforced` (row pack 61 refused, box 31 refused, 0 accepted; site default 61 refused).
  - `test_packing_weight_out_of_range_is_refused` (-1 and 20001).
  - `test_box_tolerance_between_one_and_nine_grams_is_refused` (5 refused, 0 and 10 accepted).
  - `test_box_tolerance_must_be_below_the_lightest_accepted_pack_on_every_station` (station item target 1000, tolerance 20: 980 refused from a Settings save and from a Pack Station save, 979 accepted; disabled stations and rows are skipped).
  - `test_ratio_may_be_blank_and_then_follows_the_default_ratio` (row ratio 0 → `get_io_ratio` = 1.15; 0.5 refused).
- [ ] **Step 2:** Run the module: FAIL. **Step 3:** Implement, migrate, run the module and the full suite (existing `test_settings.py`, `test_shift_settings.py` green). **Step 4:** Commit `feat: packing weight, box tolerance and hold times per item`.

### Task 3 [app]: Box settings in `get_station_config`

**Files:** `ob_packstation/api.py` (`item_config(row, standards)`, `station_items`, `get_station_config` look up `weighing_standards` once per call), `tests/test_api.py`.

**Interfaces:** every item dict (top level and `items`) gains the four resolved keys; old keys and order unchanged; `build_review_note` is unaffected (it reads only the old keys).

- [ ] **Step 1: Failing tests:** `test_get_station_config_sends_the_box_settings_for_every_item` (set up the fixture's two items; the reply's item keys and values equal `station_config.json` apart from `station_code`/names); `test_get_station_config_keeps_every_old_key` (old keys and values identical to before); `test_an_item_without_a_standard_is_sent_with_box_weigh_off`.
- [ ] **Step 2–4:** Run (FAIL), implement, full suite, commit `feat: send box settings to the stations`.

### Task 4 [app]: Box fields on Carton, `receive_carton`, lookup, label print format, patch

**Files:** `pack_station/doctype/carton/carton.json` (section "Box" with the eight fields of spec 4.5, read-only), `carton.py` (`IMMUTABLE_FIELDS` += the eight; `validate_box()` on insert only: weighed → gross > 0, override → reason; not weighed → gross equals `total_weight_grams`), `api.py` (`BOX_KEYS`, `read_box(payload) -> tuple[dict, list[str]]` returning Carton values and review notes, called from `validate_payload`/`insert_carton`; reply adds `box_weighed`; `lookup_carton` adds `gross_weight_grams`, `box_weighed`), `pack_station/print_format/carton_label/carton_label.json` (Weight shows `gross_weight_grams`, falling back to `total_weight_grams` when 0), create `patches/set_carton_gross_weights.py` + `patches.txt` (post_model_sync: `gross_weight_grams = total_weight_grams` where `box_weighed = 0` and gross is 0 or null), `tests/test_box_carton.py`, update `tests/test_api.py::test_lookup_exposes_no_pack_weights` (key set gains the two keys).

- [ ] **Step 1: Failing tests** (`TestBoxCarton`, posting through `receive_carton` with the Task 1 fixtures adapted to the test station):
  - `test_box_weighed_carton_stores_gross_expected_and_packing` → gross 10362, expected 10350, packing 350, box tolerance 50, total 10000, `box_weighed` 1, empty review note.
  - `test_override_carton_stores_reason_and_supervisor` → `box_override` 1, reason text, `override_supervisor` "SUP1" (a Pack Operator made by the test).
  - `test_override_by_an_unknown_supervisor_is_kept_and_noted` → link empty, review note names the id.
  - `test_override_without_a_reason_is_refused` (ValidationError).
  - `test_gross_weight_must_be_a_positive_number_when_box_weighed` (0, "10362", None → ValidationError).
  - `test_box_outside_tolerance_without_override_is_noted_for_review` (gross 10480, override false → stored, note).
  - `test_expected_not_net_plus_packing_is_noted_for_review` (expected 10300).
  - `test_payload_of_an_older_station_without_box_fields_is_stored_as_not_box_weighed` (today's payload → `box_weighed` 0, gross == total == 1002, packing 0).
  - `test_receive_reply_reports_box_weighed` (true for the weighed fixture, false for the old payload, also on a repeated post).
  - `test_box_fields_cannot_be_changed_after_insert`.
  - `test_override_reason_markup_is_stripped` (reason `<b>x</b>` stored `x`, via `plain_text`).
  - `test_patch_sets_gross_to_net_for_existing_cartons`.
  - `test_lookup_shows_gross_and_box_weighed`.
- [ ] **Step 2–4:** Run (FAIL), implement, migrate, full suite, commit `feat: store the box weight on the carton`.

### Task 5 [app]: Carton Register net, gross and overrides; net stays net

**Files:** `pack_station/report/carton_register/carton_register.py` and `.js`, `.json` (`modified`), `tests/test_reports.py`, `tests/test_box_carton.py`.

**Interfaces:** columns: "Weight (g)" becomes "Net (g)" (`total_weight_grams`); new "Gross (g)" (`gross_weight_grams`, Int), "Box Weighed" (Check), "Box Override" (Check), "Override Reason" (Small Text, escaped), "Override By" (Data). Filter `box_override` (Check, label "Overridden boxes only"): when set, condition `box_override = 1`.

- [ ] **Step 1: Failing tests:** `test_carton_register_shows_net_gross_and_the_override_flag`; `test_carton_register_lists_only_overridden_boxes_when_asked`; `test_carton_register_escapes_the_override_reason`; `test_net_weight_feeds_shift_run_productivity_and_material_balance_not_gross` (a Shift Close station carton with total 10000 and gross 10480: Shift Run item `net_kg` 10.0, Productivity `net_kg` 10.0; a Receive Finished Goods carton's posted qty unchanged by the gross).
- [ ] **Step 2–4:** Run (FAIL), implement, migrate, full suite, commit `feat: carton register shows net, gross and box overrides`. List for the controller: Carton Register with and without the filter.

### Task 6 [station]: Steady hold helper and `BoxWeigher`

**Files:** `src/packstation/weighing.py`, create `tests/test_box_weigher.py`, extend `tests/test_weighing.py`.

**Interfaces:**
```python
DEFAULT_PACK_HOLD_S = 10
DEFAULT_BOX_HOLD_S = 3
MIN_HOLD_S = 1
PACK_HOLD_RANGE_S = (1, 60)
BOX_HOLD_RANGE_S = (1, 30)
PACKING_WEIGHT_RANGE_G = (0, 20000)
BOX_TOLERANCE_RANGE_G = (10, 2000)   # 0 = off
class State(StrEnum): ... BOX_CLEAR = "box_clear"; BOX_EMPTY = "box_empty"; BOX_TOO_LIGHT = "box_too_light"
                          BOX_TOO_HEAVY = "box_too_heavy"; BOX_IN_RANGE = "box_in_range"; BOX_ACCEPTED = "box_accepted"
@dataclass(frozen=True) class Verdict: ... hold_total_ms: int = 0; steady_g: int | None = None
class SteadyHold:   # the band and drift rules of today's PackCounter, moved verbatim
    def __init__(self, band_g: int, clock): ...
    def add(self, weight_g: int) -> None; def restart(self) -> None
    @property held_ms -> float; def is_drifting(self) -> bool; def slide(self) -> None; def mean_g(self) -> float
class BoxWeigher:
    def __init__(self, expected_g: int, tolerance_g: int, hold_ms: int, empty_below_g: int = EMPTY_BELOW_G,
                 clock=time.monotonic, stable_band_g: int = DEFAULT_STABLE_BAND_G)
    stable_band_g: int   # max(1, min(stable_band_g, tolerance_g // 2))
    def feed(self, weight_g: int | None, is_stable: bool = True) -> Verdict
def box_settings_problem(target_g, tolerance_g, packing_weight_g, box_tolerance_g, pack_hold_s, box_hold_s) -> str | None
```
`PackCounter` keeps `hold_ms: int = HOLD_MS` (1000) as its parameter default and uses `SteadyHold`; its `IN_RANGE` verdicts carry `hold_total_ms = hold_ms`. `BoxWeigher` follows spec 4.2: empty-first, window `|w - expected| <= tolerance`, `delta_g = expected - w`, acceptance when the last `hold_ms` of readings are steady and all inside the window (an outside reading restarts the acceptance clock; the steadiness clock keeps running), gross = round(mean of those readings), `steady_g` = rounded mean of a completed steady hold while outside the window, cleared when the reading moves; `None` → `SCALE_UNAVAILABLE` and restart; unstable → restart.

- [ ] **Step 1: Failing tests** (fake clock, `BoxWeigher(10350, 50, 3000)` unless stated):
  - `test_a_box_counts_only_after_the_platform_was_empty`: 1000 → `box_clear`; 10350 for 4 s → still `box_clear`; 0 → `box_empty`; 10350 for 3.1 s → `box_accepted`, `accepted_weight_g == 10350`.
  - `test_a_steady_box_inside_the_window_is_accepted_at_its_mean_after_the_hold`: alternating 10355/10360 every 0.1 s for 3.1 s → accepted at 10358.
  - `test_the_box_hold_counts_down_with_its_total`: after 1.0 s `box_in_range`, `hold_total_ms == 3000`, `hold_remaining_ms == 2000`.
  - `test_the_box_hold_restarts_when_the_reading_leaves_the_window`: 10390 for 2 s, one 10410, 10390 for 2.9 s → not accepted; +0.2 s → accepted.
  - `test_flicker_across_the_window_edge_never_accepts`: alternating 10398/10402 for 10 s → never `box_accepted`; after 3 s `steady_g == 10400`.
  - `test_out_of_range_box_reports_grams_over_and_under`: 10230 → `box_too_light`, `delta_g == 120`; 10480 → `box_too_heavy`, `delta_g == -130`.
  - `test_a_steady_out_of_range_box_offers_its_reading_for_an_override`: 10230 for 3.1 s → `steady_g == 10230`; then 10300 → `steady_g is None`.
  - `test_lifting_and_replacing_the_box_restarts_the_hold`: 10350 2 s, 0, 10350 2 s → not accepted; +1.1 s → accepted.
  - `test_unstable_readings_restart_the_box_hold`; `test_no_reading_is_scale_unavailable_and_restarts_the_hold`.
  - `test_box_band_is_never_wider_than_half_the_box_tolerance`: `BoxWeigher(10350, 10, 3000, stable_band_g=10).stable_band_g == 5`.
  - `test_pack_in_range_verdicts_carry_the_total_hold`: `PackCounter(1000, 20, 10, hold_ms=10000)` → `hold_total_ms == 10000`, accepted after 10.1 s, not at 9.9 s.
  - `test_box_settings_problem` (parametrized: box tolerance 5 → problem; 980 with target 1000 tolerance 20 → problem; pack hold 0 or 61, box hold 31, packing -1 or 20001 → problem; the example item → None).
- [ ] **Step 2:** Run: FAIL. **Step 3:** Extract `SteadyHold` first and run `tests/test_hold_stability.py tests/test_weighing.py` unchanged: PASS. Then `BoxWeigher`. **Step 4:** Full suite, ruff, commit `feat: box weigher and item hold constants`.

### Task 7 [station]: Config limit, item config fields, config pull, seed

**Files:** `config.py` (import `MIN_HOLD_S`, not `HOLD_MS`; message "below the 1 s shortest hold"), `store.py` (`ITEM_CONFIG_FIELDS` += four, `ITEM_CONFIG_DEFAULTS` = `{"items_per_pack": 1, "packing_weight_g": 0, "box_tolerance_g": 0, "pack_hold_s": 10, "box_hold_s": 3}`), `sync.py` (`ItemConfig` += four fields with those defaults; `read_item_config` maps `packing_weight_grams`, `box_tolerance_grams`, `pack_hold_seconds`, `box_hold_seconds` with `.get` defaults; `require_valid_master_data` adds `box_settings_problem` and whole-number checks), `seed.py` (`--packing-weight`, `--box-tolerance`, `--pack-hold`, `--box-hold`, optional, defaults as above), tests `test_config.py`, `test_sync.py`, `test_seed.py`, `test_store.py`.

- [ ] **Step 1: Failing tests:**
  - `test_box_settings_from_the_erp_are_cached_per_item` (the Task 1 `station_config.json` → `get_item_list()` entries have 350/50/10/3 and 0/0/10/3).
  - `test_an_older_erp_without_box_keys_gives_box_weigh_off_and_default_holds` (today's reply → 0, 0, 10, 3).
  - `test_a_default_item_with_a_hold_out_of_range_refuses_the_pull` (pack hold 61 → `pull_config()` None, cache kept).
  - `test_an_extra_item_with_a_box_tolerance_not_below_the_lightest_pack_is_left_out` (980).
  - `test_non_whole_box_settings_are_refused` (`pack_hold_seconds` 2.5 or `true`, `packing_weight_grams` "350").
  - `test_an_item_cache_written_before_the_upgrade_reads_with_the_defaults` (rows saved without the new keys).
  - `test_stale_after_must_stay_below_the_shortest_hold` (1.0 refused, 0.9 accepted).
  - `test_seed_accepts_box_settings` (and refuses `--box-tolerance 5`).
- [ ] **Step 2–4:** Run (FAIL), implement, full suite, ruff, commit `feat: item box settings in the station config`.

### Task 8 [station]: Store: `weighing` status, box columns, atomic writes, migration

**Files:** `store.py`, `tests/test_store.py`, create `tests/test_store_box.py`.

**Interfaces:**
```python
ADDED_COLUMNS["cartons"] += (("packing_weight_g", "REAL"), ("box_tolerance_g", "REAL"), ("pack_hold_s", "INTEGER"),
    ("box_hold_s", "INTEGER"), ("expected_gross_g", "REAL"), ("weigh_started_at", "TEXT"), ("gross_weight_g", "REAL"),
    ("box_weighed_at", "TEXT"), ("box_override", "INTEGER NOT NULL DEFAULT 0"), ("override_reason", "TEXT"),
    ("override_supervisor", "TEXT"))
@dataclass(frozen=True) class BoxOverride: reason: str; supervisor_id: str | None
CartonRecord += packing_weight_g: float = 0; box_tolerance_g: float = 0; pack_hold_s: int = DEFAULT_PACK_HOLD_S;
    box_hold_s: int = DEFAULT_BOX_HOLD_S; expected_gross_g: float | None = None; weigh_started_at: str | None = None;
    gross_weight_g: float | None = None; box_weighed_at: str | None = None; box_override: bool = False;
    override_reason: str | None = None; override_supervisor: str | None = None
    net_weight_g -> int (sum of round(pack.weight_g)); weighs_box -> bool (box_tolerance_g > 0);
    is_box_weighed -> bool (gross_weight_g is not None); label_weight_g -> int (round(gross) if weighed else net)
def open_carton(..., packing_weight_g: float = 0, box_tolerance_g: float = 0, pack_hold_s: int = 10, box_hold_s: int = 3)
def add_pack(carton_id, weight_g, at=None) -> None    # the pack that fills a carton that weighs_box also sets
                                                      # status 'weighing', expected_gross_g, weigh_started_at (one transaction)
def start_box_weigh(carton_id: int, is_partial: bool) -> CartonRecord   # open, >= 1 pack, weighs_box
def close_weighed_carton(carton_id: int, gross_weight_g: float, closed_by_id: str | None,
                         override: BoxOverride | None = None) -> CartonRecord   # only from 'weighing'
def current_open_carton() -> CartonRecord | None      # status 'open' or 'weighing'
def void_carton(carton_id) -> None                    # only from 'open' or 'weighing', else ValueError
```
Legacy rows load `packing_weight_g` and `box_tolerance_g` NULL as 0 and the hold columns NULL as the defaults.

- [ ] **Step 1: Failing tests:**
  - `test_a_database_from_before_the_upgrade_gains_the_box_columns_and_keeps_its_cartons` (build a DB with today's `SCHEMA` and `ADDED_COLUMNS` copied into the test as literal SQL, one closed printed carton of two 1000 g packs; open with the new store: loads, `gross_weight_g is None`, `label_weight_g == 2000`, `box_override is False`, `unsynced_cartons()` unchanged).
  - `test_the_last_pack_of_a_box_weighed_carton_starts_the_box_weigh_in_the_same_write` (2 packs per carton, packing 350, box tolerance 50 → after the 2nd pack status `weighing`, `expected_gross_g == 2350`, `weigh_started_at` set).
  - `test_a_carton_without_box_weigh_stays_open_when_full`.
  - `test_a_weighing_carton_refuses_more_packs`.
  - `test_a_weighing_carton_is_the_current_carton_after_reopening_the_store`.
  - `test_a_weighing_carton_is_never_synced_or_printed` (`unsynced_cartons`, `oldest_unprinted_carton`, `last_closed_carton` do not return it).
  - `test_open_carton_is_refused_while_one_is_weighing`.
  - `test_partial_start_box_weigh_uses_packs_so_far_plus_packing` (3 packs → `expected_gross_g == 3350`, `is_partial`).
  - `test_closing_a_weighed_carton_stores_gross_time_and_closer_in_one_write` (status closed, gross 10362, `box_weighed_at` == `closed_at`, `closed_by_id`).
  - `test_an_override_stores_reason_and_supervisor`.
  - `test_close_weighed_carton_refuses_an_open_or_closed_carton`; `test_void_refuses_a_closed_carton`.
  - `test_label_weight_is_gross_when_weighed_else_net`.
- [ ] **Step 2–4:** Run (FAIL), implement, full suite, commit `feat: carton weighing status and box columns`.

### Task 9 [station]: Sync payload and the old-app warning

**Files:** `sync.py` (`carton_payload`, `SyncWorker._push`), `tests/test_sync.py`.

**Interfaces:** `carton_payload` adds `box_weighed`, `packing_weight_grams`, `box_tolerance_grams`, `expected_gross_grams`, `gross_weight_grams` (rounded ints or None), `box_override`, `override_reason`, `override_supervisor`, exactly the Task 1 keys. `_push`: when the sent body has `box_weighed` true and the 200 reply's `message` lacks `box_weighed`, log once per worker `The ERP did not store the box weight (older ob_packstation app)`; the carton is still marked synced.

- [ ] **Step 1: Failing tests:** `test_payload_of_a_box_weighed_carton_matches_the_contract`, `test_payload_of_an_override_matches_the_contract`, `test_payload_of_a_carton_without_box_weigh_matches_the_contract` (each builds the `CartonRecord` the fixture describes and compares `carton_payload(...)` with the fixture's `carton`, `closed_at`/`weighed_at` aside); `test_payload_of_a_legacy_carton_says_not_box_weighed`; `test_an_older_erp_reply_without_box_weighed_is_logged_once_and_the_carton_is_synced` (two cartons, one log line).
- [ ] **Step 2–4:** Run (FAIL), implement, full suite, commit `feat: send the box result with the carton`.

### Task 10 [station]: Service box flow, holds per item, automatic label

**Files:** `service.py`, `tests/rig.py`, create `tests/test_service_box.py`, adjust fixtures that weigh with raw item configs (`"pack_hold_s": 1`).

**Interfaces:**
```python
CounterFactory = Callable[[float, float, int, int], PackCounter]     # target, tolerance, packs left, hold_ms
BoxFactory = Callable[[int, int, int], BoxWeigher]                   # expected, box tolerance, hold_ms
def default_counter_factory(target_g, tolerance_g, packs_per_carton, hold_ms) -> PackCounter
def default_box_factory(expected_g, tolerance_g, hold_ms) -> BoxWeigher
def start_daemon_thread(job: Callable[[], None]) -> None
StationService.__init__(..., box_factory: BoxFactory = default_box_factory,
                        print_runner: Callable[[Callable[[], None]], None] = start_daemon_thread)
StationState += hold_total_ms: int = 0; box: dict | None = None
    # box = {"expected_g", "tolerance_g", "net_g", "packing_g", "steady_g", "waiting_since" (local HH:MM), "is_partial"}
LOGIN_BOX_MESSAGE = "Log in to weigh the box - the carton is kept"
```
Behaviour: the counter key includes the pack hold; the open carton snapshots the item's box settings; `_poll` with a `weighing` carton feeds the box weigher (rebuilt from the carton when the carton or its expected weight changes, always empty-first), never the pack counter; `box_accepted` → `close_weighed_carton` → `_begin_print(closed, "close")` under the lock → `print_runner(lambda: self._complete_print(closed, data))`; `close_partial` of a box-weighing carton → `start_box_weigh`; a box-weigh-off carton keeps today's `carton_full` and `close_carton`; `_label_content` and `_new_job` use `label_weight_g`; `_scale_lost_message` for a weighing carton: `box weigh waits for the scale - carton kept with 10 packs`; nothing is judged while locked (`LOGIN_BOX_MESSAGE`); `void_carton` works on a weighing carton.
`tests/rig.py`: `ITEM_CONFIG` gains `"pack_hold_s": 1`; `Rig(..., box=False)` and with `box=True` the item has packing 350, box tolerance 50, `box_hold_s` 1; `make_counter(target, tolerance, packs, hold_ms)` and `make_box(expected, tolerance, hold_ms)` use the fake clock; `print_runner=lambda job: job()`; helper `weigh_box(grams)` (0, tick, grams, tick, advance 1.1, tick).

- [ ] **Step 1: Failing tests** (`Rig(tmp_path, box=True)`, ten packs of 1000 g):
  - `test_the_last_pack_starts_the_box_weigh_and_nothing_prints_yet` → verdict `box_clear`, `box["expected_g"] == 10350`, `printer.sent == []`, no `close_carton` needed.
  - `test_a_box_in_range_prints_the_label_with_the_box_weight_automatically` → `weigh_box(10362)`: one label containing the code and `WEIGHT: 10.362 kg`, `last_closed_carton().gross_weight_g == 10362`, state `is_carton_closed`.
  - `test_an_out_of_range_box_says_how_much_and_prints_nothing` → 10230: `box_too_light`, `delta_g == 120`; 10480: `box_too_heavy`, `delta_g == -130`; `printer.sent == []`.
  - `test_the_box_can_be_weighed_again_any_number_of_times` (light, lift, heavy, lift, 10350 → exactly one label).
  - `test_restart_while_awaiting_the_box_resumes_with_the_packs_and_no_label` (new service on the same store with the box already on the platform → `box_clear`, 10 pack weights listed, no label; lift, replace → label).
  - `test_restart_after_the_box_was_accepted_before_the_print_keeps_the_label_pending` (print runner that drops the job; new service → `is_label_unprinted`, `reprint` prints `WEIGHT: 10.362 kg` as kind "print").
  - `test_a_partial_close_weighs_the_box_with_packs_so_far_plus_packing` (3 packs, `close_partial` → `box["expected_g"] == 3350`, `is_partial`; `weigh_box(3350)` → label with `PARTIAL` and `WEIGHT: 3.350 kg`).
  - `test_void_while_awaiting_the_box_discards_the_carton`.
  - `test_an_item_without_box_weigh_keeps_the_close_button_flow` (`Rig(box=False)`: `carton_full`, `close_carton` prints `WEIGHT: 10.000 kg`).
  - `test_item_settings_changed_mid_carton_apply_from_the_next_carton` (after 5 packs the cached item gets packing 500: expected stays 10350; the next carton uses 500).
  - `test_switching_item_is_refused_while_the_box_waits`.
  - `test_pack_hold_follows_the_item` (`pack_hold_s` 3: `in_range` with `hold_total_ms == 3000` at 2.5 s, accepted at 3.1 s).
  - `test_no_box_is_accepted_while_the_screen_is_locked` (login rig).
  - `test_the_next_carton_needs_the_box_lifted_first` (box left on after acceptance: a 1000 g reading is not counted until the platform reads empty).
  - `test_scale_lost_during_the_box_weigh_keeps_the_carton` (message text exact).
  - `test_a_legacy_open_carton_finishes_with_the_close_button` (a carton opened before the upgrade: NULL box tolerance).
- [ ] **Step 2:** Run: FAIL. **Step 3:** Implement; run the whole suite (the rig change keeps the existing 1229 green). **Step 4:** ruff, commit `feat: weigh the closed box and print the label automatically`.

### Task 11 [station]: Service-side supervisor checks and the box override

**Files:** `service.py`, `tests/test_login_service.py`, `tests/test_switching.py`, `tests/test_service_devices.py`, create `tests/test_service_permissions.py`.

**Interfaces:**
```python
OVERRIDE_REASONS = ("Different carton or cover used", "Box damaged or wet", "Packs re-checked by hand",
                    "Other - supervisor will explain")
SUPERVISOR_COMMANDS = frozenset({"close_partial", "void", "accept_box", "skip_label", "scan_devices",
                                 "test_device", "set_device", "pairing_pin", "pairing_cancel"})
BOX_NOT_WAITING = "No box is waiting to be weighed"
BOX_NOT_STEADY = "The box is not steady on the scale - wait, then try again"
BOX_CHANGED = "The weight changed - check the box and confirm again"
LOGIN_OFF_NOTICE = "Login is off: supervisor actions need no confirmation"
def accept_box(self, reason: str | None, weight_g: object, supervisor_id: str | None) -> CartonRecord
```
`_dispatch` calls `_authorize_supervisor(request)` for every command in `SUPERVISOR_COMMANDS` and for `reprint` when the target carton has `printed_at`; `select_item` no longer does (switched_by = the logged-in operator); `COMMANDS_WHILE_LOCKED` drops `scan_devices` and the pairing commands; `accept_box` checks a waiting box, a reason (stripped, 1 to 200 characters), the weigher's current `steady_g` (else `BOX_NOT_STEADY`) and `|steady_g - weight_g| <= band` (else `BOX_CHANGED`), then closes with `BoxOverride(reason, supervisor_id)` at `steady_g`, journals `box_override` with `reading 10480 g, expected 10350 g (+-50 g): <reason>`, prints like `close_carton`. `close_partial` journals `close_partial`; `void` journals the supervisor with `(for OP1)` when it differs from the operator. With login off the service logs `LOGIN_OFF_NOTICE` once at construction.

- [ ] **Step 1: Failing tests:**
  - `test_an_operator_cannot_close_early_void_or_override_without_a_supervisor` (parametrized over `close_partial`, `void`, `accept_box`: reply `ok` False, `supervisor_needed` True, carton unchanged).
  - `test_device_setup_commands_need_a_supervisor` (`scan_devices`, `test_device`, `set_device`, `pairing_pin`, `pairing_cancel` refused for an operator; `devices` answered).
  - `test_a_supervisor_pin_with_the_command_authorises_it_and_is_journalled`; `test_a_logged_in_supervisor_needs_no_second_pin`; `test_a_wrong_supervisor_pin_on_an_override_counts_towards_the_lockout`.
  - `test_an_operator_switches_items_between_cartons_without_a_supervisor` (rewrites `test_an_operator_needs_a_supervisor_to_switch_items`; `item_switch_log()` records the operator).
  - `test_an_operator_retries_an_unprinted_label_but_a_reprint_needs_a_supervisor`.
  - `test_override_accepts_the_steady_reading_and_prints_it` (box 10480 steady → `accept_box("Different carton or cover used", 10480, ...)` with SUP1's PIN: gross 10480, `box_override`, `override_supervisor == "SUP1"`, label `WEIGHT: 10.480 kg`, journal detail exact).
  - `test_override_without_a_reason_is_refused`; `test_override_without_a_steady_box_is_refused` (`BOX_NOT_STEADY`); `test_override_with_a_weight_that_no_longer_matches_is_refused` (confirmed 10480, now steady 10230: `BOX_CHANGED`); `test_override_when_no_box_waits_is_refused` (`BOX_NOT_WAITING`).
  - `test_with_login_off_every_action_works_without_confirmation` and `test_login_off_is_logged_at_start`.
  - Update the existing void, close-early, reprint and switching tests to the new matrix.
- [ ] **Step 2–4:** Run (FAIL), implement, full suite, ruff, commit `feat: supervisor-only station actions, checked in the service`.

### Task 12 [station UI]: Counter and box-step screens, hold countdown and bar

**Files:** `ui/app.py`, `ui/login.py` (`LoginOverlay._carton_line` for a weighing carton), `tests/test_ui.py`, `tests/test_ui_login.py`.

**Interfaces:** `VERDICT_TEXT` gains the five box verdicts with the spec's exact texts; `in_range` becomes `In range - hold steady {s} s` with `s = ceil(hold_remaining_ms / 1000)`; a steady out-of-range box (`state.box["steady_g"]` not None) adds the line `Still wrong after checking? A supervisor can accept the box`; `range_text` in the box step: `Box {kg(expected)} = packs {kg(net)} + packing {kg(packing)}   (accept {kg(low)} - {kg(high)})` plus `   PARTIAL`; `closed_text` for a box-weighed carton ends `Take the box off the scale, then start the next carton` (detected from `state.label_job`'s or the closed carton's box flag; add `box_weighed` to the label job); `BACKGROUNDS`: `box_clear` BLUE, `box_empty` GREY, `box_too_light` AMBER, `box_too_heavy` RED, `box_in_range` and `box_accepted` GREEN; new `hold_bar` (QProgressBar, height 10) under the status label, visible only for `in_range`/`box_in_range` with `hold_total_ms > 0`, range 0..total, value total - remaining; no close or print button during the box step; login overlay carton line `Carton {code} is waiting for its box weight`.

- [ ] **Step 1: Failing tests:** `test_hold_countdown_shows_whole_seconds_and_a_filling_bar` (remaining 6200 of 10000 → `In range - hold steady 7 s`, bar 3800/10000); `test_hold_bar_hides_when_the_reading_leaves_the_window`; `test_box_step_texts` (parametrized, each exact text of spec 4.2 including 120 g light and 130 g heavy); `test_box_range_line_shows_expected_net_and_packing` (`Box 10.350 kg = packs 10.000 kg + packing 0.350 kg   (accept 10.300 - 10.400 kg)`); `test_no_close_or_print_button_during_the_box_step`; `test_close_button_stays_for_an_item_without_box_weigh`; `test_closed_text_after_a_box_weigh`; `test_locked_screen_names_the_carton_waiting_for_its_box`.
- [ ] **Step 2–4:** Run (FAIL), implement, full suite, commit `feat: box weigh screens and hold countdown`.

### Task 13 [station UI]: Supervisor-only entry points and the override dialog

**Files:** `ui/app.py`, `ui/labelanim.py` (hide **Printer setup** for operators), `ui/login.py` (`SupervisorOverlay` docstring and title use), `tests/test_ui.py`, `tests/test_ui_devices.py`, `tests/test_ui_label.py`, `tests/test_ui_items.py`.

**Interfaces:**
```python
def is_supervisor_view(state: StationState) -> bool   # not login_required, or operator role "Supervisor"
SUPERVISOR_COMMANDS = ("close_partial", "void", "accept_box", "skip_label", "reprint")   # reprint only when printed
def override_confirmation_text(state: StationState) -> str
    # "Accept this box at 10.480 kg?\nExpected 10.350 kg - the box is 130 g heavy.\nThe label will print 10.480 kg."
```
Operators: device icons inert (still drawn, fault colour kept), `connect_button` and label overlay **Printer setup** hidden, scale/printer fault status lines end with `- call a supervisor`, no automatic Devices opening, Devices overlay closes when the state stops being a supervisor view. Buttons read `Close early (supervisor)`, `Void carton (supervisor)`, `Accept box (supervisor)` (visible only when `state.box` has `steady_g`), `Reprint label (supervisor)` for a printed carton and `Print label` for an unprinted one. The item picker no longer asks a supervisor. Override: reason overlay with one touch button per `OVERRIDE_REASONS` entry and Cancel → confirmation (`override_confirmation_text`) → supervisor overlay unless a supervisor is logged in → `accept_box` with `reason`, `weight_g` (the `steady_g` shown) and the supervisor fields; a refusal reply shows its text as a notice.

- [ ] **Step 1: Failing tests:** `test_operators_see_no_device_or_printer_setup_entry_points` (icons click does not open Devices; connect and printer-setup buttons hidden; no auto-open); `test_a_logged_in_supervisor_sees_them`; `test_login_off_shows_them`; `test_accept_box_appears_only_for_a_steady_out_of_range_box`; `test_override_asks_reason_then_supervisor_then_sends_the_reading` (sent command fields exact); `test_a_logged_in_supervisor_overrides_without_a_pin`; `test_item_picker_works_for_an_operator_without_a_supervisor`; `test_reprint_of_a_printed_label_asks_a_supervisor_but_print_label_does_not`; `test_close_early_and_void_ask_a_supervisor`.
- [ ] **Step 2–4:** Run (FAIL), implement, full suite, ruff, commit `feat: hide station configuration from operators`.

### Task 14 [both repos]: Documentation

**Files:** station `docs/architecture.md` (weighing state machine, carton statuses, holds, permissions, store columns), `docs/context.md` (glossary "Pack" hold, "Box weigh", the API tables), `docs/operations.md` (upgrade order, measuring the packing weight, what an override looks like), `README.md` test count; app `docs/architecture.md` (Carton fields, Pack Item Standard and Settings fields, Carton Register), `docs/context.md`, `docs/operations.md` (setting up an item for box weigh, finding overridden boxes).

- [ ] **Step 1:** Update each document against the code as built (every statement checked). **Step 2:** Commit in each repo `docs: master box weigh`.

### Task 15 [both repos]: End-to-end on the dev site and the real Pi

- [ ] **Step 1: Automated.** Station `tests/test_e2e_sim.py::test_box_weighed_carton_end_to_end_against_a_fake_erp` (simulated scale and printer, the fixture config, ten packs, a light box, a correct box, payload equals `carton_box_weighed.json` apart from times and code). Both full suites green; `cmp` the two fixture directories.
- [ ] **Step 2: Dev site.** Migrate `waorder.localhost`; set Pack Item Standard for the demo item `Round 500ML T/T`: packing weight (measured, below), box tolerance 50, holds blank (site 10 / 3); run the station in simulation against the dev site (`--simulate`), post a weighed, an overridden and a not-weighed carton; check the Carton form Box section, Carton Register (Net, Gross, filter **Overridden boxes only**), Carton Label print format, Shift Run `net_kg` equals the net, Productivity net kg. Run the previous station release against the new app once: its carton is stored with `box_weighed` 0 and gross = net.
- [ ] **Step 3: Real Pi (`station-01`), manual hardware script.** Back up `~/packstation/station.db` first. Upgrade the app before the station. Record each result in the task report.
  1. Weigh the empty carton plus cover on the station scale (Devices > Test scale, as a supervisor); enter that value as the packing weight in ERPNext; Refresh on the station.
  2. Reprint the last carton closed before the upgrade (supervisor): the label is identical to before (net weight).
  3. Pack a pack: the countdown shows 10, 9, ... and the bar fills; lift it at 5 s: bar empties; replace: starts again from 10.
  4. Finish the carton: no button appears; the screen says `Carton complete - clear the scale, close the box, then put the box on the scale`; lift the last pack, close the box, put it on: `Box OK - hold steady 3 s`, then the label prints by itself; the label weight equals the screen reading; the ERP Carton shows gross, expected, net.
  5. Out of range: add a 200 g weight on the box: `Box too heavy by about 200 g`, no label; lift and replace five times; remove the weight: label prints once.
  6. Window edge: add weights until the reading sits at expected + tolerance (flickering one division across the edge) for 15 s: no label; the supervisor button appears.
  7. Override: an operator taps **Accept box (supervisor)**, picks a reason, the supervisor enters the PIN (and once with a badge): label prints with the box reading; ERP Carton shows override, reason, supervisor; Carton Register filter lists it.
  8. Power cut with the box on the scale during the box step (pull the plug): after reboot the box step returns with all packs and no label; the box must be lifted and replaced; then it prints.
  9. Power cut within a second of acceptance (while printing): after reboot the label is pending; **Print label** prints it with the same gross; no duplicate carton in the ERP after sync.
  10. Early close: an operator cannot close early without a supervisor; the supervisor closes at 3 packs; the box step expects 3 packs + packing; label says PARTIAL.
  11. Operator view: no Devices entry anywhere (icons, Connect device, Printer setup on a failed label with the printer off); a supervisor logs in by badge: Devices opens; the open carton keeps its operator.
  12. Capacity: put the heaviest expected box plus 2 kg on the scale; note the reading and what the scale sends near and above its capacity (from the service log); the screen must say scale not connected or out of range, never accept.
  13. Network off for the whole of steps 3 to 7, then on: every carton syncs once.
- [ ] **Step 4:** Final whole-branch review in both repos (superpowers:requesting-code-review), fix wave, update `docs/open-points.md` in both repos with what the hardware test left open (capacity, overload line, real packing weights).
