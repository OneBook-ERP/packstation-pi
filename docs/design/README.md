# Design documents

These files are the original design and plan documents, copied unchanged from the working
folder where they were written. They record what was decided and why at the time. They are
history, not a description of the current code. For the current state read
[../architecture.md](../architecture.md) and [../operations.md](../operations.md).

| File | What it is | Status |
|---|---|---|
| [2026-12-08-weigh-and-pack-station-design.md](2026-12-08-weigh-and-pack-station-design.md) | Design of the station: intent, goals and anti-goals, constraints, architecture, offline behaviour. | Goals, anti-goals and architecture still hold. Parts superseded, see below. |
| [2026-12-08-weigh-and-pack-station.md](2026-12-08-weigh-and-pack-station.md) | Implementation plan for the station and the first ERPNext app, in tasks (Task 1 to Task 19 and later). | Written for builders. Later tasks (login, label size, devices) were added as the work grew. The task list is the build history. |
| [2026-12-09-erpnext-manufacturing-integration-design.md](2026-12-09-erpnext-manufacturing-integration-design.md) | Design for turning a carton into finished-goods stock in ERPNext (Stock Entry, Serial No, workspace). | Lives mostly in the ERPNext app repo (ob-packstation). Station changes in it are small. |
| [2026-12-09-erpnext-manufacturing-integration.md](2026-12-09-erpnext-manufacturing-integration.md) | Implementation plan for the above. | Same: mostly ERPNext side. |
| [2026-12-12-master-box-weigh-design.md](2026-12-12-master-box-weigh-design.md) | Design of the master box weigh: weigh the closed box, accept it within the item's box tolerance, print the label with that weight, supervisor-only station configuration. Every Ruling is binding. | Built 2026-12-12; hardware test on station-01 still to do (see ../open-points.md section J). |
| [2026-12-12-master-box-weigh.md](2026-12-12-master-box-weigh.md) | Implementation plan for the above (Task 1 to Task 15). Task 15 step 3 is the 13-step hardware test script. | Written for builders. Built and unit-tested. |

## Parts of the 2026-12-08 design that are superseded

| Original statement | What is true now |
|---|---|
| Section 2 non-goal: no Stock Entry, Work Order or other stock postings; the carton record is the deliverable. | Replaced by the 2026-12-09 integration design: the ERPNext app can post stock per carton or per shift. This is done in the ob-packstation repo, not on the Pi. |
| Section 2 non-goal: no user or shift management. | The station now has operator login (name tile plus PIN, or badge). Shifts and shift runs live in the ERPNext app. |
| Section 5 and 6: printer language ZPL, Helett command language "untested", wired link preferred for production. | The Helett H30C Pro is driven in TSPL over Bluetooth and checked on hardware. ZPL is still in the code (it is the default `label_language`). A wired link is still the preferred production choice per the original reasoning, but the demo runs Bluetooth for both devices. |
| Label size: the design assumed a 4x6 inch class printer; the code default is 100x75 mm. | The Pi uses 50x25 mm labels now (35x25 mm three across was used earlier). Label size is configuration. |
| Section 7: "a half-built carton resumes after reboot (read-only filesystem is future work)". | Resume after restart is built (the open carton is read back from the database). A read-only filesystem is still not done. |
| Section 6: scale over RS-232 preferred. | The OPAL004 scale is read over Bluetooth. The RS-232 parser is a generic labelled-line parser, not checked against a real wired scale. |

Anything not listed here was not re-checked for this index. Where a design file and the code
disagree, the code and the docs in this folder's parent win.

Also see [../open-points.md](../open-points.md) for decisions still open.
