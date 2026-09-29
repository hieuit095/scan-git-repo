# Execution roadmap

Read [RULES.md](RULES.md), then this file, then [CURRENT_STATE.md](CURRENT_STATE.md).
Select the earliest incomplete task whose dependencies are accepted. Inspect code
again before changing it; later implementation may already exist. This roadmap is
an execution decomposition of MASTER_PLAN and ROADMAP_TO_PAID_RADAR, not a reset.

| Task | Bounded deliverable | Depends on | Historical mapping |
| --- | --- | --- | --- |
| [01](tasks/phase-01.md) | Reconcile code, tests and acceptance artifacts | None | A / foundation audit |
| [02](tasks/phase-02.md) | Validate baseline isolation and query accounting | 01 | A |
| [03](tasks/phase-03.md) | Three valid baseline runs and source audit | 02 | A |
| [04](tasks/phase-04.md) | Verify/repair provider production wiring | 03 | B / 11 |
| [05](tasks/phase-05.md) | Live provider/model/endpoint acceptance | 04 | B |
| [06](tasks/phase-06.md) | Three-mode semantic evaluation | 05 | C / 12 |
| [07](tasks/phase-07.md) | Validate measured discovery recall change | 06 | D / 13 |
| [08](tasks/phase-08.md) | Verify current state for all money tracks | 07 | E |
| [09](tasks/phase-09.md) | One justified platform adapter, or recorded skip | 08 | F / 14 |
| [10](tasks/phase-10.md) | Handoff, rescan and recovery acceptance | 09 accepted or justified skip | G / 15 |
| [11](tasks/phase-11.md) | MVP then production acceptance | 10 | H |
| [12](tasks/phase-12.md) | Optional economic ranking decision | 11 plus measured demand | 16 |

Task 01 may adopt already-existing evidence if it matches the current code/config
and passes the same gates. It must not mark later tasks accepted based on code alone.
If a live gate is blocked, finish only the independent work within that task and
record the blocker; do not silently skip to another implementation phase.

## Status protocol

- `READY`: selected next task, prerequisites satisfied.
- `PENDING`: not yet executed/accepted; implementation may already exist.
- `IN_PROGRESS`: active bounded work.
- `BLOCKED`: a named prerequisite, access or evidence gap prevents acceptance.
- `VALIDATED_LOCAL`: required technical/live gates passed; delivery still pending.
- `COMPLETE`: acceptance and MASTER_PLAN section 29 delivery gates have evidence.
- `SKIPPED_CONDITIONAL`: only for a conditional task, with a recorded reason.

Track implementation, validation and delivery separately in receipts. A task with
fixture success but missing required live evidence remains PENDING/BLOCKED, not
VALIDATED_LOCAL. CURRENT_STATE is the status index; PLAN does not duplicate it.

## Agent loop

Read RULES → PLAN → CURRENT_STATE → select task → inspect repo/callers/tests →
report current flow → implement the smallest scoped change → test → fix/retest →
verify acceptance → update CURRENT_STATE and task receipt → review/stage scoped
diff → commit → verify delivery state → next eligible task within authorization.

Stop on failed acceptance, unresolved normative conflict, missing live evidence or
scope exhaustion. A request to update documentation ends after documentation work;
it does not dispatch the implementation roadmap automatically.
