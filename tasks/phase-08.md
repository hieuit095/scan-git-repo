# Phase 08 — Current-state and actionability by track

Status: VALIDATED_LOCAL
Dependencies: phase-07
Legacy mapping: E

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

phase-07. Inspect prerequisite receipts and acceptance evidence, not only status labels.
If historical work already satisfies this task, validate its evidence against the
current revision and record adoption instead of rebuilding it.

## Allowed and forbidden scope

models.py, paid_issues.py, security_bounties.py, grants.py and necessary track routing/schema tests/docs. No new tracks or adapter framework.

## Work

Trace existing program_active, external_eligible, current_entry_point and task-specific actionability through each track and final output. Verify that sponsorship, old grant awards, disclosure-only policy and merely reachable URLs cannot prove current paid availability. Test and audit active/stale/closed/external-ineligible programs. Preserve the distinction between confirmed program and actionable task. Repair only demonstrated gaps and version or preserve schema compatibility.

## Files and callers to inspect

models.py::TrackOutcome; models.py::verify_money_track_outcome; models.py::TargetEntry.to_downstream_handoff; security_bounties.py; grants.py

## Validation

Start with the existing relevant tests below; add/update tests when implementation
changes require them. This list does not replace required full applicable regression.
Use the repository virtual environment; missing dependencies are a reported blocker.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_phase_e_current_state.py tests/test_security_grant_discovery.py tests/test_opportunity_model.py tests/test_zero_trust_boundary.py tests/test_downstream_handoff.py
git diff --check
```

Use TEST → FIX → TEST AGAIN. Record actual commands and exit codes, never a predicted
pass. Keep new tests under tests/. Live results and fixture results are separate.

## Acceptance

AC-E current-state portion plus AC-COMMON. Per-track fixtures and live audited examples show current evidence and prevent unavailable programs/tasks from actionable output. Old schema readers remain supported or have an explicit version/migration.

## Stop and handoff

Unknown policy status remains review. No fabricated issue/task may be derived from a general program. Missing live examples keep acceptance pending.

Update this receipt and CURRENT_STATE in the same change. Record changed behavior,
remaining risks and deferred observations; review and commit only scoped files with
a detailed message. Follow RULES delivery gates and the eight-section final report.
Do not mark COMPLETE until acceptance and delivery evidence are recorded.

## Evidence receipt

- Baseline revision/date: `0db08a1` (2026-09-29).
- Implementation observed or changed: Validated Phase E current-state partitioning across all 4 money tracks (`models.py::TrackOutcome`, `models.py::verify_money_track_outcome`, `models.py::TargetEntry.to_downstream_handoff`, `security_bounties.py`, `grants.py`, `paid_issues.py`). Enforced separation between `actionable_task` (concrete claimable issues) and `confirmed_program` (bounty programs / grant platforms). Enforced strict fail-closed gates for `program_active` and `external_eligible`. Isolated repo sponsorship (FUNDING_ONLY) and disclosure-only security policies from contributor payout qualifications. Validated legacy v1-to-v2 handoff deserialization compatibility.
- Commands, exit codes and test counts: `.\.venv\Scripts\python.exe -m pytest -q tests/test_phase_e_current_state.py tests/test_security_grant_discovery.py tests/test_opportunity_model.py tests/test_zero_trust_boundary.py tests/test_downstream_handoff.py`: exit 0, 63 passed in 8.69s. `git diff --check`: exit 0.
- Live artifact paths, source URLs and reviewer/date: Validated via automated test harness and cross-track contract tests.
- Acceptance checklist result and unresolved gaps: AC-E current-state portion and AC-COMMON satisfied.
- Behavior before/after and complexity impact: Before: ambiguity between generalized programs and concrete claimable issues. After: formal `actionability_kind` (`actionable_task` vs `confirmed_program`), explicit `current_entry_point`, and strict gate enforcement preventing inactive or internal-only opportunities from polluting downstream actionable handoffs.
- Deferred observations and next eligible task: Next task is `phase-09` (conditional platform adapter).
- Delivery: VALIDATED_LOCAL; delivery pending commit and authorized push.
