# Phase 11 — MVP and production evidence review

Status: PENDING
Dependencies: phase-10
Legacy mapping: H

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

phase-10. Inspect prerequisite receipts and acceptance evidence, not only status labels.
If historical work already satisfies this task, validate its evidence against the
current revision and record adoption instead of rebuilding it.

## Allowed and forbidden scope

Acceptance report, operational evidence and narrowly scoped blocker fixes only through explicit bounded tasks. No feature expansion or arbitrary thresholds.

## Work

Collect at least three valid benchmarks on different days with multiple repositories and complete qualified audits. Reuse task 03 evidence only if revision/config and dates remain applicable. Review operational/restart/provider failure results, measured cost and consumer usability. Declare MVP and production separately. For production, record the observation window and agreed thresholds, then assess repeated precision by track, sampled misses, cache behavior, freshness and handoff quality.

## Files and callers to inspect

CURRENT_STATE.md; ACCEPTANCE_CRITERIA.md; prior task receipts and sanitized artifacts

## Validation

Start with the existing relevant tests below; add/update tests when implementation
changes require them. This list does not replace required full applicable regression.
Use the repository virtual environment; missing dependencies are a reported blocker.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_zero_trust_boundary.py tests/test_downstream_handoff.py tests/test_benchmark_harness.py
git diff --check
```

Use TEST → FIX → TEST AGAIN. Record actual commands and exit codes, never a predicted
pass. Keep new tests under tests/. Live results and fixture results are separate.

## Acceptance

AC-H plus all prerequisite evidence and delivery gates. No fake, stale or unavailable qualified outputs in the audited set; cost and limitations reported. Full relevant regression evidence must match the release revision. MVP acceptance alone is not production acceptance.

## Stop and handoff

Insufficient multi-day/multi-repo evidence or unspecified operational criteria means readiness pending. Do not lower qualification rules or add architecture to manufacture completion.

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
