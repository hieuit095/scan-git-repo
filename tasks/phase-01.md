# Phase 01 — Evidence inventory and acceptance reconciliation

Status: READY
Dependencies: None
Legacy mapping: A / foundation audit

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

None. Inspect prerequisite receipts and acceptance evidence, not only status labels.
If historical work already satisfies this task, validate its evidence against the
current revision and record adoption instead of rebuilding it.

## Allowed and forbidden scope

Documentation and evidence inventory only. Read existing code/tests/artifact metadata; do not alter runtime, call paid APIs or mutate production state.

## Work

Inspect git status and revision. Read MASTER_PLAN.txt, ROADMAP_TO_PAID_RADAR.md and the architecture prompt inventory. Trace main/start → Scanner → discovery → per-track verification → final gate → sink/handoff. Locate existing sanitized run manifests/audits, including ignored local artifact directories by filename before reading contents. Check provenance, revision, budget and completeness; never commit raw secrets. Map actual evidence to tasks 02–11; record absent evidence as missing, not failed functionality. Confirm or refine the documented Command Code-only initialization gap. Adopt prior evidence only if it still applies to current code/config.

## Files and callers to inspect

benchmark_runner.py; scanner.py; models.py; ai_orchestrator.py; semantic_review.py; semantic_evaluator.py; tests/

## Validation

Start with the existing relevant tests below; add/update tests when implementation
changes require them. This list does not replace required full applicable regression.
Use the repository virtual environment; missing dependencies are a reported blocker.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_benchmark_harness.py tests/test_commandcode_provider.py tests/test_semantic_evaluator.py tests/test_phase_d_discovery_recall.py tests/test_phase_e_current_state.py tests/test_downstream_handoff.py
git diff --check
```

Use TEST → FIX → TEST AGAIN. Record actual commands and exit codes, never a predicted
pass. Keep new tests under tests/. Live results and fixture results are separate.

## Acceptance

AC-COMMON as applicable to an audit. Every A–H gate has an artifact reference or an explicit gap; code existence, test evidence, live evidence and delivery are distinct. CURRENT_STATE names the earliest unmet gate. No runtime implementation is required to finish this audit.

## Stop and handoff

Stop at evidence reconciliation. Missing live artifacts block acceptance of the corresponding downstream task, not this inventory. The 2026-09-29 documentation survey is a starting point, not a substitute for inspecting available local artifacts.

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
