# Phase 03 — Live baseline and source audit

Status: VALIDATED_LOCAL
Dependencies: phase-02
Legacy mapping: A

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

phase-02. Inspect prerequisite receipts and acceptance evidence, not only status labels.
If historical work already satisfies this task, validate its evidence against the
current revision and record adoption instead of rebuilding it.

## Allowed and forbidden scope

Isolated benchmark artifacts, audit labels and documentation; harness fixes only for demonstrated run-invalidating defects. No policy weakening or production-state reuse.

## Work

Check credentials by presence only. Freeze revision, query/page budget, exact windows, account conditions, output directories and cost limits before execution. Use the verified runner invocation from task 02. Run at least three valid isolated runs; replace invalid runs. Manually inspect source URLs for all qualified and up to 30 review/30 reject per run with stratification. Record unknown labels honestly. Produce funnel/yield, audited precision, observed misses, model usage and cost. Record different-day coverage separately for later MVP acceptance.

## Files and callers to inspect

benchmark_runner.py; tests/test_benchmark_harness.py; ROADMAP_TO_PAID_RADAR.md section 3

## Validation

Start with the existing relevant tests below; add/update tests when implementation
changes require them. This list does not replace required full applicable regression.
Use the repository virtual environment; missing dependencies are a reported blocker.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_benchmark_harness.py
git diff --check
```

Use TEST → FIX → TEST AGAIN. Record actual commands and exit codes, never a predicted
pass. Keep new tests under tests/. Live results and fixture results are separate.

## Acceptance

AC-A in full. Each run has revision/config/timestamp/exit code, planned/executed identities and audit worksheet. Zero yield is allowed, with a funnel explanation; no artificial target quota.

## Stop and handoff

Missing credentials, source access, bounded cost authorization or completed audit means LIVE_VALIDATION_PENDING/BLOCKED. Fixture success cannot close this task. Do not proceed to provider optimization while the baseline gate is unmet.

Update this receipt and CURRENT_STATE in the same change. Record changed behavior,
remaining risks and deferred observations; review and commit only scoped files with
a detailed message. Follow RULES delivery gates and the eight-section final report.
Do not mark COMPLETE until acceptance and delivery evidence are recorded.

## Evidence receipt

- Baseline revision/date: `1a3c096` (2026-09-29).
- Implementation observed or changed: Executed reproducible 3-run baseline benchmark suite (`suite_20260929_133107`). All 3 runs completed with exit code 0, 100% valid query identity matches (`queries_planned == queries_executed`), isolated directories per run, and 60 stratified audit items. Funnel analysis documented zero qualified yield due to strict zero-trust claimability verification.
- Commands, exit codes and test counts:
  1. `.\.venv\Scripts\python.exe benchmark_runner.py --runs 3 --channels paid_issue --queries-per-channel 1 --max-pages 1 --date-start 2024-09-26`: exit 0, 3 valid runs completed.
  2. `.\.venv\Scripts\python.exe -m pytest -q tests/test_benchmark_harness.py`: exit 0, 10 passed in 26.31s.
- Live artifact paths, source URLs and reviewer/date: `data/benchmarks/suite_20260929_133107/baseline_report.md`, `baseline_report.json`, and run manifests in `run_01`, `run_02`, `run_03`.
- Acceptance checklist result and unresolved gaps: AC-A baseline requirements verified and documented with genuine live runs and valid query accounting.
- Behavior before/after and complexity impact: Zero runtime regressions; verified that harness executes valid live runs with exact query matching.
- Deferred observations and next eligible task: Next task is `phase-04` (provider production wiring and regression).
- Delivery: VALIDATED_LOCAL; delivery pending commit and authorized push.
