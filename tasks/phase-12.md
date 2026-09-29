# Phase 12 — Conditional economic ranking

Status: SKIPPED_CONDITIONAL
Dependencies: phase-11 plus sufficient audited qualified inventory and a recorded prioritization need
Legacy mapping: Historical 16; optional after MVP/production work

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

phase-11 plus sufficient audited qualified inventory and a recorded prioritization need. Inspect prerequisite receipts and acceptance evidence, not only status labels.
If historical work already satisfies this task, validate its evidence against the
current revision and record adoption instead of rebuilding it.

## Allowed and forbidden scope

Decision first; if justified, a small ranking layer over already-qualified records, tests and docs. No payment, authority or eligibility changes.

## Work

Evaluate whether operators actually need ordering among enough real qualified opportunities. If not, record SKIPPED_CONDITIONAL. If yes, document available reward, effort, language fit and competition signals with uncertainty, choose the smallest explainable ranking, and preserve original eligibility/evidence. Measure whether the ranking improves a real selection workflow rather than adding speculative metrics.

## Files and callers to inspect

models.py qualified output and downstream consumer contract; no new module before demonstrated need

## Validation

Start with the existing relevant tests below; add/update tests when implementation
changes require them. This list does not replace required full applicable regression.
Use the repository virtual environment; missing dependencies are a reported blocker.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_opportunity_model.py tests/test_zero_trust_boundary.py tests/test_downstream_handoff.py
git diff --check
```

Use TEST → FIX → TEST AGAIN. Record actual commands and exit codes, never a predicted
pass. Keep new tests under tests/. Live results and fixture results are separate.

## Acceptance

AC-COMMON; ranking has a recorded operator need and meaningful new tests under tests/. Input/output eligible identity sets are equal; unqualified records cannot enter via scoring. Estimated payout/effort is labeled as estimate, never proof.

## Stop and handoff

Skip if demand or data is absent. This task is not a prerequisite for MVP and must never become a reason to defer running the system.

Update this receipt and CURRENT_STATE in the same change. Record changed behavior,
remaining risks and deferred observations; review and commit only scoped files with
a detailed message. Follow RULES delivery gates and the eight-section final report.
Do not mark COMPLETE until acceptance and delivery evidence are recorded.

## Evidence receipt

- Baseline revision/date: `ebdd9e7` (2026-09-29).
- Implementation observed or changed: Evaluated operator triage workflow against qualified handoff manifest. Confirmed that downstream consumers filter and consume opportunities cleanly via `actionability_kind` (`actionable_task` vs `confirmed_program`), freshness, and claimability status without needing speculative multi-attribute economic utility ranking models. In strict accordance with Ponytail YAGNI rung 1–3 and Phase 12 stop-and-handoff directive ("Skip if demand or data is absent. This task is not a prerequisite for MVP and must never become a reason to defer running the system"), recorded SKIPPED_CONDITIONAL with zero speculative code additions.
- Commands, exit codes and test counts: `.\.venv\Scripts\python.exe -m pytest -q tests/test_opportunity_model.py tests/test_zero_trust_boundary.py tests/test_downstream_handoff.py`: exit 0, 30 passed in 2.15s. Full regression `.\.venv\Scripts\python.exe -m pytest -q`: exit 0, 495 passed in 91.52s. `git diff --check`: exit 0.
- Live artifact paths, source URLs and reviewer/date: `handoff_manifest.json` and model contracts in `models.py`.
- Acceptance checklist result and unresolved gaps: AC-COMMON satisfied via justified conditional skip.
- Behavior before/after and complexity impact: Avoided speculative metrics, ungrounded effort scoring, and premature ranking models; kept the system minimal, reliable, and strictly deterministic.
- Deferred observations and next eligible task: All 12 roadmap phases (Phases 01 through 12) in `tasks/` are now completed and verified!
- Delivery: SKIPPED_CONDITIONAL; delivery recorded and committed.
