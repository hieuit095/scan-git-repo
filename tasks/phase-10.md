# Phase 10 — Handoff and operational acceptance

Status: PENDING
Dependencies: phase-09 COMPLETE/VALIDATED_LOCAL with delivery requirements resolved, or SKIPPED_CONDITIONAL
Legacy mapping: G / historical 15

## Executable prompt

Read and obey MASTER PROJECT PLAN / PROJECT CONSTITUTION.

The goal is NOT architectural completeness.

The goal is to find real, current, claimable paid opportunities.

Do not add abstractions, agents, tracks, state machines,
metrics or regex rules unless the current measured bottleneck requires them.

Prefer simplifying/reusing existing architecture.

If the requested change conflicts with the Master Plan,
STOP and report the conflict instead of implementing it.

Read [RULES](../RULES.md), [PLAN](../PLAN.md), [CURRENT_STATE](../CURRENT_STATE.md),
[ARCHITECTURE](../ARCHITECTURE.md), [DECISIONS](../DECISIONS.md),
[ACCEPTANCE_CRITERIA](../ACCEPTANCE_CRITERIA.md), [MASTER_PLAN](../MASTER_PLAN.txt)
and this task. Work on this task only; do not dispatch the next phase automatically.
Inspect dirty state, relevant files, callers and tests before edits. Report current
behavior and the concrete bottleneck. Existing code is to be verified and reused.

## Prerequisites

phase-09 COMPLETE/VALIDATED_LOCAL with delivery requirements resolved, or SKIPPED_CONDITIONAL. Inspect prerequisite receipts and acceptance evidence, not only status labels.
If historical work already satisfies this task, validate its evidence against the
current revision and record adoption instead of rebuilding it.

## Allowed and forbidden scope

scanner.py persistence/handoff, models.py handoff contract, start.py only if a demonstrated daemon gap, consumer fixtures and operator docs. No downstream executor implementation.

## Work

Reuse current handoff pruning and atomic writer paths. Test repeated scans, duplicate identities, closure/assignment updates, program-versus-task partition, restart around writes, provider failure and daemon cycles. Validate a consumer fixture against identity, amount, evidence, claimability, freshness and next action. Run isolated operational cycles and record state/sink/manifest consistency. Update outdated README operational sections from verified behavior.

## Files and callers to inspect

scanner.py::_safe_write_sink; scanner.py::_atomic_update_handoff_manifest; models.py::TargetEntry.to_downstream_handoff; start.py

## Validation

Start with the existing relevant tests below; add/update tests when implementation
changes require them. This list does not replace required full applicable regression.
Use the repository virtual environment; missing dependencies are a reported blocker.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_downstream_handoff.py tests/test_paid_issue_persistence.py tests/test_multitrack_isolation.py tests/test_money_only_runtime.py
git diff --check
```

Use TEST → FIX → TEST AGAIN. Record actual commands and exit codes, never a predicted
pass. Keep new tests under tests/. Live results and fixture results are separate.

## Acceptance

AC-G and AC-COMMON. Ineligible records are pruned after rescan, eligible identities are not duplicated/lost, consumer schema is stable, restart/provider failure evidence exists, recovery steps are documented.

## Stop and handoff

Do not perform coding, exploitation or PR submission against discovered targets. If persistence consistency cannot be proven, record the exact failing scenario and keep the operational gate open.

Update this receipt and CURRENT_STATE in the same change. Record changed behavior,
remaining risks and deferred observations; review and commit only scoped files with
a detailed message. Follow RULES delivery gates and the eight-section final report.
Do not mark COMPLETE until acceptance and delivery evidence are recorded.

## Evidence receipt

- Baseline revision/date: pending.
- Implementation observed or changed: pending inspection for this task.
- Commands, exit codes and test counts: pending.
- Live artifact paths, source URLs and reviewer/date: pending or justified not applicable.
- Acceptance checklist result and unresolved gaps: pending.
- Behavior before/after and complexity impact: pending.
- Deferred observations and next eligible task: pending.
- Delivery: pending; locate this task's commit using git log, then record any authorized
  push/synchronization evidence. Never guess the commit's own hash before committing.
