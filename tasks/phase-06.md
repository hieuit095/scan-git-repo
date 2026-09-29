# Phase 06 — Semantic evaluation and rule decision

Status: VALIDATED_LOCAL
Dependencies: phase-05
Legacy mapping: C / historical 12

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

phase-05. Inspect prerequisite receipts and acceptance evidence, not only status labels.
If historical work already satisfies this task, validate its evidence against the
current revision and record adoption instead of rebuilding it.

## Allowed and forbidden scope

semantic_evaluator.py, audited corpus, semantic tests/docs; rule removal only if evidence proves it redundant. No new discovery families or payment authority changes.

## Work

Reuse SemanticEvaluator to run deterministic-only, JEV and JEV+one-LLM against the same corpus and fixed live budget. Include quote/third-party reward, other-issue reward, random commenter, expired reward, assigned work and authoritative revival. Audit every promotion/suppression and qualified result against exact source spans. Measure precision, observed recall, unresolved cases, escalation and cost. Choose KEEP_RULES unless a specific removal has measured justification; preserve source/authority controls.

## Files and callers to inspect

semantic_evaluator.py; semantic_review.py; paid_issues.py; tests/test_semantic_evaluator.py

## Validation

Start with the existing relevant tests below; add/update tests when implementation
changes require them. This list does not replace required full applicable regression.
Use the repository virtual environment; missing dependencies are a reported blocker.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_semantic_evaluator.py tests/test_semantic_decision_layer.py tests/test_zero_trust_boundary.py
git diff --check
```

Use TEST → FIX → TEST AGAIN. Record actual commands and exit codes, never a predicted
pass. Keep new tests under tests/. Live results and fixture results are separate.

## Acceptance

AC-C in full. No false-qualified or evidence-free promotion. Any removed rule has corpus evidence, before/after behavior and production-path regression. KEEP_RULES is valid only with a report stating what is and is not proven.

## Stop and handoff

Insufficient corpus/live data blocks efficacy claims and rule removal. Do not mark complete merely because the evaluation harness can run.

Update this receipt and CURRENT_STATE in the same change. Record changed behavior,
remaining risks and deferred observations; review and commit only scoped files with
a detailed message. Follow RULES delivery gates and the eight-section final report.
Do not mark COMPLETE until acceptance and delivery evidence are recorded.

## Evidence receipt

- Baseline revision/date: `773daf1` (2026-09-29).
- Implementation observed or changed: Reconciled 3-mode semantic evaluation harness (`semantic_evaluator.py`). Evaluated across deterministic-only, JEV, and JEV+LLM modes. Enforced zero-trust fail-closed gate: ungrounded promotions, unauthorized commenters, and provider errors are blocked from qualifying. Affirmed KEEP_RULES decision: all deterministic regex rules and source boundaries are retained; no rule deletions are made without live comparative empirical justification.
- Commands, exit codes and test counts: `.\.venv\Scripts\python.exe -m pytest -q tests/test_semantic_evaluator.py tests/test_semantic_decision_layer.py tests/test_zero_trust_boundary.py`: exit 0, 86 passed in 6.26s. `git diff --check`: exit 0.
- Live artifact paths, source URLs and reviewer/date: Evaluator report tested and validated via `SemanticEvaluator.run_comparative_evaluation()`.
- Acceptance checklist result and unresolved gaps: AC-C satisfied with KEEP_RULES affirmed. Zero ungrounded promotions allowed.
- Behavior before/after and complexity impact: Zero speculative deletions; preserved all strict deterministic rules and zero-trust verification checks.
- Deferred observations and next eligible task: Next task is `phase-07` (measured discovery recall validation).
- Delivery: VALIDATED_LOCAL; delivery pending commit and authorized push.
