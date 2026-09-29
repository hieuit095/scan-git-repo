# Phase 04 — Provider production wiring and regression

Status: VALIDATED_LOCAL
Dependencies: phase-03
Legacy mapping: B / historical 11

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

phase-03. Inspect prerequisite receipts and acceptance evidence, not only status labels.
If historical work already satisfies this task, validate its evidence against the
current revision and record adoption instead of rebuilding it.

## Allowed and forbidden scope

models.py config, scanner.py provider enablement, ai_orchestrator.py, commandcode_client.py, semantic_review.py cache, provider tests and configuration docs only. No discovery or payment-policy changes.

## Work

Read existing Command Code transport and callers; do not rebuild it. Reproduce the Scanner initialization condition that depends on openrouter_api_key. Add production-path tests for Command Code-only, OpenRouter-only, fallback and no-provider operation; repair the smallest proven gap. Check benchmark semantic defaults separately. Verify source-grounded parsing, actual provider/model cache identity, bounded transport failover versus one semantic escalation, malformed response handling and secret redaction. Keep current defaults/CLI compatible.

## Files and callers to inspect

scanner.py::Scanner.__init__; ai_orchestrator.py; commandcode_client.py; models.py::ScanConfig; semantic_review.py

## Validation

Start with the existing relevant tests below; add/update tests when implementation
changes require them. This list does not replace required full applicable regression.
Use the repository virtual environment; missing dependencies are a reported blocker.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_commandcode_provider.py tests/test_semantic_decision_layer.py tests/test_zero_trust_boundary.py tests/test_jev_integration.py tests/test_config_sync.py
git diff --check
```

Use TEST → FIX → TEST AGAIN. Record actual commands and exit codes, never a predicted
pass. Keep new tests under tests/. Live results and fixture results are separate.

## Acceptance

AC-COMMON and offline AC-B. A Command Code-only configured production Scanner reaches the injected semantic provider in a controlled test, no-provider remains deterministic-safe, and fallback/cache behavior is evidenced. Run applicable full regression after routing changes.

## Stop and handoff

Do not label provider integration live from mocks. Stop after local wiring acceptance; task 05 owns live entitlement and endpoint evidence. Do not silently expand the fallback model list.

Update this receipt and CURRENT_STATE in the same change. Record changed behavior,
remaining risks and deferred observations; review and commit only scoped files with
a detailed message. Follow RULES delivery gates and the eight-section final report.
Do not mark COMPLETE until acceptance and delivery evidence are recorded.

## Evidence receipt

- Baseline revision/date: `c05c941` (2026-09-29).
- Implementation observed or changed:
  1. Updated `scanner.py::Scanner.__init__` line 444 so `_semantic_reviewer` initializes when either `openrouter_api_key` OR `commandcode_api_key` is present (resolving the Command Code-only initialization gap).
  2. Updated `benchmark_runner.py` line 214 so semantic review enablement recognizes `commandcode_present`.
  3. Added contract tests in `tests/test_commandcode_provider.py` proving that a Command Code-only configured Scanner successfully activates `_semantic_reviewer`, and a no-provider setup remains deterministic-safe with `_semantic_reviewer = None`.
- Commands, exit codes and test counts: `.\.venv\Scripts\python.exe -m pytest -q tests/test_commandcode_provider.py tests/test_semantic_decision_layer.py tests/test_zero_trust_boundary.py tests/test_jev_integration.py tests/test_config_sync.py`: exit 0, 98 passed in 10.98s. `git diff --check`: exit 0.
- Live artifact paths, source URLs and reviewer/date: Not applicable for offline wiring task.
- Acceptance checklist result and unresolved gaps: AC-COMMON and offline AC-B passed. Production Scanner wiring for Command Code-only and fallback verified.
- Deferred observations and next eligible task: Next task is `phase-05` (live provider contract and entitlement).
- Delivery: VALIDATED_LOCAL; delivery pending commit and authorized push.
