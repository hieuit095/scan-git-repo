# Phase 09 — Conditional single platform adapter

Status: PENDING
Dependencies: phase-08
Legacy mapping: F / historical 14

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

phase-08. Inspect prerequisite receipts and acceptance evidence, not only status labels.
If historical work already satisfies this task, validate its evidence against the
current revision and record adoption instead of rebuilding it.

## Allowed and forbidden scope

Exactly one platform adapter and its minimal integration/tests/docs, only after a named measured gap. No generic platform framework or extra tracks.

## Work

First review tasks 07/08 evidence. If no platform-specific gap justifies an adapter, record SKIPPED_CONDITIONAL with evidence and stop without code. Otherwise choose one platform by measured yield, inspect current official API/access terms, and retrieve amount/status/claim state/source identity. Match repository/issue deterministically, handle GitHub/platform conflicts and failures safely, and compare against the recorded miss/stale case.

## Files and callers to inspect

discovery.py; models.py evidence contract; selected integration caller after inspection

## Validation

Start with the existing relevant tests below; add/update tests when implementation
changes require them. This list does not replace required full applicable regression.
Use the repository virtual environment; missing dependencies are a reported blocker.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_zero_trust_boundary.py tests/test_discovery_runtime.py
git diff --check
```

Use TEST → FIX → TEST AGAIN. Record actual commands and exit codes, never a predicted
pass. Keep new tests under tests/. Live results and fixture results are separate.

## Acceptance

AC-F and AC-COMMON if implemented: new adapter tests under tests/, real response fixtures, one live smoke probe, recovered miss or rejected stale case, no increased false positives, recorded cost/rate limits. A skip requires an explicit decision and source evidence.

## Stop and handoff

Do not build before justification. Missing API access/evidence blocks the chosen adapter; no automatic second platform. A justified skip satisfies the dependency for task 10 without implying implementation.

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
