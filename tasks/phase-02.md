# Phase 02 — Baseline harness isolation and accounting

Status: VALIDATED_LOCAL
Dependencies: phase-01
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

phase-01. Inspect prerequisite receipts and acceptance evidence, not only status labels.
If historical work already satisfies this task, validate its evidence against the
current revision and record adoption instead of rebuilding it.

## Allowed and forbidden scope

benchmark_runner.py, narrowly necessary discovery instrumentation, tests/test_benchmark_harness.py and docs. No query expansion, verifier/threshold changes or semantic optimization.

## Work

Reuse BenchmarkRunner. Trace how query plans, actual executions, pagination, date windows and stopping rules are recorded. Verify isolation of sink, sharder, coverage, history and semantic cache for every run. Check that invalid/missing execution records cannot appear valid, failed runs preserve an honest manifest, and audit samples cover all qualified plus bounded stratified review/reject. Inspect provider-dependent defaults without enabling live calls. Fix only demonstrated harness defects.

## Files and callers to inspect

benchmark_runner.py; discovery.py; scanner.py; tests/test_benchmark_harness.py

## Validation

Start with the existing relevant tests below; add/update tests when implementation
changes require them. This list does not replace required full applicable regression.
Use the repository virtual environment; missing dependencies are a reported blocker.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_benchmark_harness.py tests/test_discovery_runtime.py
git diff --check
```

Use TEST → FIX → TEST AGAIN. Record actual commands and exit codes, never a predicted
pass. Keep new tests under tests/. Live results and fixture results are separate.

## Acceptance

AC-COMMON and harness portion of AC-A. Tests demonstrate mismatched budgets/queries fail validation, fresh runs cannot reuse production state and manifest secrets are redacted. Record exact tested CLI invocation for task 03 after checking --help.

## Stop and handoff

Do not start live runs in this task. If repairing accounting needs broader runtime changes, document the minimal dependency and keep unrelated changes deferred.

Update this receipt and CURRENT_STATE in the same change. Record changed behavior,
remaining risks and deferred observations; review and commit only scoped files with
a detailed message. Follow RULES delivery gates and the eight-section final report.
Do not mark COMPLETE until acceptance and delivery evidence are recorded.

## Evidence receipt

- Baseline revision/date: `8607389` (2026-09-29).
- Implementation observed or changed:
  1. Added `search_date_start: Optional[str] = None` in `models.py::ScanConfig`.
  2. Updated `scanner.py::Scanner.run_scan` to prioritize `self._config.search_date_start` when set.
  3. Updated `benchmark_runner.py` to synchronize date windows across planning and execution, add query identity equality checking (`sorted(executed_queries) != sorted(planned_queries)` fails validation per RULES R9), add `--date-start` CLI argument.
  4. Added 3 contract tests in `tests/test_benchmark_harness.py` (`test_query_identity_mismatch_fails_validation`, `test_search_date_start_synchronization`, `test_fresh_run_isolation`).
- Commands, exit codes and test counts: `.\.venv\Scripts\python.exe -m pytest -q tests/test_benchmark_harness.py tests/test_discovery_runtime.py`: exit 0, 24 passed in 42.46s. `git diff --check`: exit 0. Tested CLI invocation: `.\.venv\Scripts\python.exe benchmark_runner.py --runs 3 --channels paid_issue --queries-per-channel 2 --max-pages 1 --date-start 2024-09-26 --dry-run`.
- Live artifact paths, source URLs and reviewer/date: Not applicable for offline harness validation task.
- Acceptance checklist result and unresolved gaps: Harness portion of AC-A and AC-COMMON satisfied.
- Behavior before/after and complexity impact: Before: planned queries used `2026-03-26` while scanner dynamically computed `2024-09-26`, and identity mismatches were not caught. After: date windows are synchronized across planning/execution, and identity mismatches fail validation.
- Deferred observations and next eligible task: Next task is `phase-03` (three baseline runs and source audit).
- Delivery: VALIDATED_LOCAL; delivery pending commit and authorized push.
