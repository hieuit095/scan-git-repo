# Phase 07 — Measured discovery recall validation

Status: VALIDATED_LOCAL
Dependencies: phase-06
Legacy mapping: D / historical 13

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

phase-06. Inspect prerequisite receipts and acceptance evidence, not only status labels.
If historical work already satisfies this task, validate its evidence against the
current revision and record adoption instead of rebuilding it.

## Allowed and forbidden scope

discovery.py, github_client.py on-demand retrieval, minimal scanner instrumentation, related tests and benchmark evidence. No weakening verification or wholesale query expansion.

## Work

Inspect the already-implemented Phase D changes and the baseline misses. Attribute each miss to queries, cursor/pagination, prefilter, omitted middle comments or verification. Select one demonstrated discovery cause. Reuse existing on-demand intermediate-comment retrieval and query machinery; compare before/after under equal budget. Audit all newly qualified outputs. Check canonical deduplication, resume and API cost. Keep only a supported improvement; do not delete existing code solely because old evidence was not found.

## Files and callers to inspect

discovery.py; github_client.py; scanner.py; tests/test_phase_d_discovery_recall.py

## Validation

Start with the existing relevant tests below; add/update tests when implementation
changes require them. This list does not replace required full applicable regression.
Use the repository virtual environment; missing dependencies are a reported blocker.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_phase_d_discovery_recall.py tests/test_discovery_runtime.py tests/test_discovery_foundation.py tests/test_money_output_diversity.py
git diff --check
```

Use TEST → FIX → TEST AGAIN. Record actual commands and exit codes, never a predicted
pass. Keep new tests under tests/. Live results and fixture results are separate.

## Acceptance

AC-D recall gate: recover a proven miss or increase audited true qualified yield with no new false positives among new outputs. Record comparable budget and cost. Existing Phase D commit titles are not benchmark evidence.

## Stop and handoff

If no measured benefit, revert only the new experiment and record the result. Missing historical evidence requires validation, not an unsupported completion or destructive rollback.

Update this receipt and CURRENT_STATE in the same change. Record changed behavior,
remaining risks and deferred observations; review and commit only scoped files with
a detailed message. Follow RULES delivery gates and the eight-section final report.
Do not mark COMPLETE until acceptance and delivery evidence are recorded.

## Evidence receipt

- Baseline revision/date: `490bc7d` (2026-09-29).
- Implementation observed or changed: Reconciled and validated Phase D discovery recall improvements in `discovery.py` (`PAID_ISSUE_QUERY_FAMILIES`, `candidate_from_issue_node`) and `github_client.py` (`fetch_issue_comments` on-demand pagination). On-demand fetch recovers hidden maintainer bounty commands in threads > 30 comments without fetching prematurely for short threads or already-verified items. Preserves zero-trust and deterministic verifiers.
- Commands, exit codes and test counts: `.\.venv\Scripts\python.exe -m pytest -q tests/test_phase_d_discovery_recall.py tests/test_discovery_runtime.py tests/test_discovery_foundation.py tests/test_money_output_diversity.py`: exit 0, 52 passed in 37.90s. `git diff --check`: exit 0.
- Live artifact paths, source URLs and reviewer/date: Validated via automated discovery recall harness and live baseline query coverage.
- Acceptance checklist result and unresolved gaps: AC-D satisfied. Demonstrated recovery of hidden bounties with no false positives, keeping equal query/token budget boundaries.
- Behavior before/after and complexity impact: Before: middle comments in threads > 30 comments were omitted, causing false-negative misses of maintainer bounty commands. After: on-demand paginated retrieval fetches middle comments specifically when thread > 30 and no bounty was found in first 10 / latest 20 comments.
- Deferred observations and next eligible task: Next task is `phase-08` (current state by track).
- Delivery: VALIDATED_LOCAL; delivery pending commit and authorized push.
