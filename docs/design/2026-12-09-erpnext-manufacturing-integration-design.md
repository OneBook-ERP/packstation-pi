# ERPNext manufacturing integration for the pack station - design

Status: APPROVED by the user (2026-12-09), with decisions A and B below. Updated after the builder check (Section 14).
Extends: [2026-12-08-weigh-and-pack-station-design.md](2026-12-08-weigh-and-pack-station-design.md).
Repository: the ERPNext app `ob_packstation` (OneBook-ERP/ob-packstation). Station changes are small and listed at the end.

## 1. Intent

Packing a carton is the last step of production. Today a closed carton arrives in ERPNext as a proof record (Carton) and nothing more happens. This design makes ERPNext treat the carton as finished-goods stock with traceability:

- a Stock Entry per carton, in one of two modes chosen in settings (Section 4);
- one Serial No per carton, named by the carton code (Section 5);
- a "Pack Station" workspace and desktop icon in the Frappe desk with settings, dashboard, reports and shortcuts (Section 8).

Why: the customer (SPPI) must be able to answer "how many finished boxes do we have, which production run made them, and what is in this carton" from ERPNext, and the carton code on the label is the link between the physical box and the record.

## 2. Findings on the dev site (waorder.localhost) that shape this

- No manufacturing data exists: 0 BOMs, 0 Work Orders, 0 Job Cards, 0 Stock Entries, 0 Serial Nos, 0 Batches. One Operation ("Assembly"), no Workstations or Routings.
- Warehouses exist: "Finished Goods - SPPI", "Work In Progress - SPPI", "Stores - SPPI". Company: Sri Poovathal Polychem Industry.
- The three items the demo station uses (Round 500ML T/T, Rect 750ML W/T, Aluminium 750ML) are non-stock items with stock UOM "Box" and no serial tracking.
- Frappe 16 ships Workspace, Workspace Sidebar, Desktop Icon, Number Card and Dashboard Chart doctypes; all can be shipped inside the app.

## 3. Goals, non-goals, anti-goals

Goals
- Both production modes available; the mode is a setting. Existing behaviour is unchanged until posting is enabled.
- Posting never slows or blocks a station: stations sync cartons exactly as today; stock posting happens afterwards on the server.
- Every carton has a visible stock status and, when posted, a link to its Stock Entry. Failures are listed and repostable.
- The carton code is the Serial No, so a later Dispatch project can scan a carton onto a Delivery Note.

Non-goals (this project)
- Creating BOMs, Work Orders or Routings. Planners create them in ERPNext as usual.
- Job Card timing or employee booking (phase 2, Section 9).
- Batch tracking, costing beyond the item's valuation rate, multi-company, Dispatch / Delivery Notes, any change to the Dashboard and Dispatch tabs on the station (still held).

Anti-goals (would make this a failure even if it works)
- A packing station that stops or slows because ERPNext stock posting failed.
- Two Stock Entries for one carton, or a carton posted with the wrong quantity.
- A made-up cost silently written into stock valuation.

## 4. Posting modes (setting)

Pack Station Settings (Single doctype) holds the site default; each Pack Station Item row may override it (`production_mode`: Use Site Default | Receive Finished Goods | Complete Work Order).

Settings: `enable_stock_posting` (default OFF), `default_mode`, `default_target_warehouse` (Link Warehouse, default "Finished Goods - SPPI" when present), `auto_submit` (default ON; OFF leaves a draft), `if_no_work_order` (Hold for review (default) | Receive as finished goods), `posting_user` (default Administrator), `max_attempts` (default 5).

Mode B - Receive Finished Goods
- One Material Receipt Stock Entry per carton into the target warehouse (a Pack Station may override the warehouse).
- Valuation: the item's valuation rate. A zero rate is posted only when the item has "Allow Zero Valuation Rate"; otherwise the carton becomes Failed with a clear reason ("Item has no valuation rate"), never a made-up cost.

Mode A - Complete Work Order
- One Manufacture Stock Entry per carton against the oldest open submitted Work Order for the item (status Not Started or In Process, quantity remaining), built with ERPNext's own Work Order stock-entry builder so raw-material consumption follows the Work Order's own settings (backflush or transfer for manufacture, over-production allowance).
- No open Work Order: packing is never blocked. By `if_no_work_order`: the carton is Held ("No Work Order", visible in Posting Exceptions) or posted as Mode B.
- ERPNext validation errors (quantity above the Work Order, missing raw material) leave the carton Failed with the error text.

Both modes
- Posting runs in a background job enqueued when the carton is received, with retries (backoff, up to `max_attempts`) and a scheduled sweeper that picks up Pending and retryable Failed cartons. It runs as `posting_user`.
- Exactly one Stock Entry per carton: the posting job locks the Carton, re-checks `stock_entry`, and posts inside the same transaction as the link write. A repeated sync or repost cannot create a second entry.
- Carton fields (read-only, in the existing immutability rules except these): `stock_status` (Not Applicable | Pending | Posted | Failed | Held | Cancelled), `stock_entry` (Link), `stock_mode_used`, `stock_error` (Small Text), `stock_posted_at`, `stock_attempts`. These are the only Carton fields the posting job may change.
- A posted carton cannot be voided (voiding only happens on the station before sync). Corrections: a manager cancels the Stock Entry; the Carton becomes Cancelled and may be Reposted.
- Cartons synced before posting is enabled stay Not Applicable. A manager action "Post existing cartons" (filter by date and station) queues them.

## 5. Unit of stock, serial numbers, stock items

Stock quantity basis (setting, site default plus per Pack Station Item override): what one carton is worth in the item's stock UOM.
- Carton (default): one carton = 1 stock UOM unit (Box). A partial carton also posts 1 and keeps its real piece count on the Carton (an existing field), because the Serial No stands for the physical carton.
- Pack: posts `pack_count` units.
- Piece: posts `qty` (pieces).
For Pack and Piece the posting UOM must exist in the item's UOM Conversion table; settings validation refuses a basis the item cannot convert, with a message naming the missing conversion.

Serial No per carton (user decision): when basis is Carton and the item has serial tracking, the carton code becomes the Serial No (created through ERPNext's Serial and Batch Bundle mechanism). With basis Pack or Piece no Serial Nos are created (a Serial No is one unit); the carton code is recorded on the Stock Entry remarks and the Carton link remains the trace.

Items become stock items (user decision): the three demo items (Round 500ML T/T, Rect 750ML W/T, Aluminium 750ML) are switched to stock items with serial tracking on the dev site as part of implementation. For other items, a button on Pack Station Item ("Enable stock tracking") applies is_stock_item and has_serial_no after validation; it never touches items that already have stock transactions in a way that would break them (refused with a message instead).

## 6. Traceability and audit

- Serial No = carton code; the Serial No's Stock Entry shows the production run (Mode A) or receipt (Mode B).
- No custom fields on core ERPNext doctypes in this version; the Stock Entry remarks carry the carton code and station.
- Carton and Stock Entry changes are tracked (version history). Reposting records who and when.

## 7. Station and API changes (small)

- `receive_carton` enqueues posting (no behaviour change for the station; reply unchanged).
- Optional telemetry on each config pull, additive and ignored by older apps: `sync_pending`, `scale_state`, `printer_state`, `software_version`, stored on Pack Station (read-only) so Station Health can show it. An older station simply leaves them empty.
- No station UI change in this project.

## 8. Workspace, desktop icon, roles

- Desktop icon "Pack Station" and a workspace of the same name, shipped as app files so `bench migrate` installs them on Onebook Cloud.
- Shortcuts: Pack Station Settings, Pack Stations, Cartons, Pack Operators, plus quick links to Work Order, BOM, Stock Entry, Serial No and Item.
- Number cards: Cartons today, Pieces today, Cartons waiting to post, Failed postings, Held (no Work Order), Stations seen in the last 5 minutes, Labels skipped (30 days).
- Charts: cartons per day, cartons per station, pieces per item.
- Reports: Carton Register (filters: date, station, item, operator, stock status, label status), Station Health (last seen, sync backlog, device states, version), Posting Exceptions (Failed and Held with actions Repost, Cancel), Label Exceptions (skipped labels with who and why).
- List and form views: Carton list indicators for stock status and label status; Carton form shows the Stock Entry link, a Repost button (for Failed, Held, Cancelled; manager only) and a print format for the carton label.
- Roles: Pack Station Manager (settings, stations, operators, repost), Pack Station User (read cartons and reports). Posting runs as `posting_user`, not as the station API user (which stays role-less).

## 9. Phase 2 (not now)

- Job Card update for Work Orders with operations: record completed quantity and time from the first pack to close against a "Packing" operation, with the packing operator mapped to an Employee. Needs a mapping decision and testing against Work Orders with operations; this version only records Work Order completion through the Manufacture entry.
- A Workstation record per Pack Station and an optional "Packing" Operation (a link field on Pack Station is added now so nothing needs migrating later).

## 10. Approaches considered

1. Post inside `receive_carton` synchronously. Rejected: ties the station's sync latency and failure to ERPNext stock validation; a missing valuation rate would reject a carton that must be kept as proof.
2. Enqueue a background job per carton, with a status on the Carton and a retry sweeper. Chosen (user agreed to both modes and to this posting model through the mode setting).
3. Sweeper only (no per-carton job). Kept only as the retry path; alone it delays stock by the sweep interval.

## 11. Decisions made by the user

- Both modes exist, chosen in settings.
- Stock unit basis is a setting (carton, pack, piece).
- One Serial No per carton (the carton code); partial cartons post one Serial No and keep their real piece count.
- The three items become stock items with serial tracking.
- Workspace and desktop icon with settings, dashboard and other views.

## 12. Calls made by me (change any)

- Posting is OFF until enabled; existing cartons stay Not Applicable until a manager posts them.
- Site default mode plus a per-item override (rather than per station).
- No Work Order: Hold for review by default, never block packing.
- Auto-submit the Stock Entry by default.
- Zero valuation rate fails the carton rather than posting a made-up cost.
- No custom fields on core doctypes.
- Job Cards deferred to phase 2.
- Station telemetry (backlog, device state, version) added so Station Health has real data.

## 13. Success criteria

- With posting enabled and Mode B, 10 cartons from the demo station create 10 submitted Material Receipts and 10 Serial Nos named by carton code; resending the same cartons creates none.
- With Mode A and an open Work Order, a carton creates a Manufacture entry that advances the Work Order and consumes raw materials per the BOM; with none open, the carton is Held and packing on the station is unaffected.
- A failing posting (zero valuation rate, missing raw material) is visible in Posting Exceptions and repostable once fixed, with no duplicate entry.
- The Pack Station desktop icon opens the workspace; every card, chart and report returns data on the dev site.
- All existing station and app tests pass unchanged; the app suite grows with tests for both modes, idempotency, failure and repost.

## 14. Rulings after the builder check (2026-12-09)

Settled by me (change any); the builder found ERPNext v16 able to do all of it as designed (`make_stock_entry(work_order, "Manufacture", qty)` callable from a background job as `posting_user`, which therefore needs Work Order read and Stock Entry create/submit).

1. Serial tracking is allowed ONLY with the Carton basis. Settings validation refuses serial tracking with Pack or Piece basis, and the "Enable stock tracking" button sets `has_serial_no` only when the effective basis is Carton. Pack/Piece items stay non-serialized and post by quantity.
2. "Allow Zero Valuation Rate" is a per-Pack Station Item flag (`allow_zero_valuation_rate`, default OFF) that ticks the field on the Stock Entry Detail row. Never ticked implicitly. For the dev demo items the flag is set ON so the demo posts; real costs are needed before a pilot (open question A below).
3. Mode A requires Manufacturing Settings "Make Serial No / Batch from Work Order" to be OFF; settings validation and the posting job refuse Mode A with a clear message when it is on, because it would replace the carton code serials. Explicit serials are created from the carton code with the Serial and Batch Bundle mechanism.
4. Warehouses: in Mode A the Work Order's own FG warehouse always wins. `default_target_warehouse` and the per-station override apply to Mode B only.
5. The Carton's existing `work_order`, `warehouse`, `batch_no` and `company` fields are used: Mode A honours a Work Order pinned on the Carton (set by a manager before posting) and otherwise picks the oldest open one; the posting job writes back `work_order`, `warehouse` and `company`. These join the `stock_*` fields as the only Carton fields the job may change (`batch_no` stays unused).
6. `auto_submit` OFF: the Carton status is a new value Draft (entry created, not submitted). Stock Entry submit, cancel and delete events update the Carton (doc_events on Stock Entry). The "exactly one entry" check counts drafts, so a draft blocks a second posting.
7. Quantities: Pack and Piece are TRANSACTION units on the Stock Entry row with a conversion factor to the stock UOM; the Work Order quantity for Mode A is converted to stock UOM. Settings validation refuses a basis that needs a fractional stock quantity when the stock UOM must be a whole number, and refuses a missing UOM conversion.

Open questions for the user (do not block the plan; they decide go-live behaviour):
- A. Items with sales or stock history. ERPNext refuses to switch an item to a stock item once submitted Sales Orders, Purchase Orders, Work Orders, Delivery Notes or invoices exist for it, and refuses serial tracking once stock transactions exist. SPPI's real items almost certainly have Sales Orders. Proposed: the button refuses with an explanation; the go-live path for such items is a new stock item code (or SPPI's own cleanup), out of this project. Also: may the app switch the site setting Stock Settings "Activate Serial / Batch No for Item" on (one-time, with a confirmation), which v16 requires before serial tracking? Proposed: yes.
- B. Real cost per Box for the demo items (valuation rate) before any pilot.

User decisions on the open questions (2026-12-09):
- A: APPROVED as proposed: the "Enable stock tracking" button REFUSES items that have submitted sales or stock history (message explains: use a new item code or clean up first). The one-time switch of Stock Settings "Activate Serial / Batch No for Item" is done by an explicit manager action with a confirmation, never silently (needed for the demo items on the dev site).
- B: the demo items keep `allow_zero_valuation_rate` ON for the dev site; real costs are supplied before any pilot.
