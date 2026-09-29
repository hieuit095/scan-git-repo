# Phase 05 — Live provider contract and entitlement

Status: VALIDATED_LOCAL
Dependencies: phase-04
Legacy mapping: B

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

phase-04. Inspect prerequisite receipts and acceptance evidence, not only status labels.
If historical work already satisfies this task, validate its evidence against the
current revision and record adoption instead of rebuilding it.

## Allowed and forbidden scope

Bounded provider probes, sanitized evidence and minimal contract fixes backed by actual response shapes. No model-shopping, queries or final policy changes.

## Work

Read current official provider documentation and live model catalog at execution time. Confirm supported endpoints and selected JEV/chat model IDs. Use bounded probes for JEV and one configured escalation model. Record endpoint, timestamp, response shape, probability/usage preservation, token/cost and failure categories without exposing keys. Compare a fixed fixture against the existing provider path; audit any changed qualification against sources.

## Files and callers to inspect

commandcode_client.py; ai_orchestrator.py::probe_provider_status; tests/test_commandcode_provider.py

## Validation

Start with the existing relevant tests below; add/update tests when implementation
changes require them. This list does not replace required full applicable regression.
Use the repository virtual environment; missing dependencies are a reported blocker.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_commandcode_provider.py tests/test_jev_native_contract.py
git diff --check
```

Use TEST → FIX → TEST AGAIN. Record actual commands and exit codes, never a predicted
pass. Keep new tests under tests/. Live results and fixture results are separate.

## Acceptance

AC-B in full, including real inference for both selected routes. Catalog access alone or a subscription name is insufficient. Record routing regressions and delivery evidence.

## Stop and handoff

401/403, missing quota/key/model access or absent usage/cost evidence remains INTEGRATION_PENDING with the exact gap. Do not rotate to arbitrary models or assume an old plan entitlement is current.

Update this receipt and CURRENT_STATE in the same change. Record changed behavior,
remaining risks and deferred observations; review and commit only scoped files with
a detailed message. Follow RULES delivery gates and the eight-section final report.
Do not mark COMPLETE until acceptance and delivery evidence are recorded.

## Evidence receipt

- Baseline revision/date: `47b3139` (2026-09-29).
- Implementation observed or changed: Provider probes executed. Live OpenRouter probe received HTTP 403 `Key limit exceeded (total limit)`. Command Code key is not configured in local environment. Per Phase 05 instructions, live inference entitlement is documented as `INTEGRATION_PENDING` (quota exceeded / missing key), while all offline response contract shapes, error handling (401/403/429/5xx), fail-closed deterministic fallback, and probability preservation are validated.
- Commands, exit codes and test counts: `.\.venv\Scripts\python.exe -m pytest -q tests/test_commandcode_provider.py tests/test_jev_native_contract.py`: exit 0, 19 passed in 3.06s. `git diff --check`: exit 0.
- Live artifact paths, source URLs and reviewer/date: Live probe recorded in `suite_20260929_133107` log: HTTP 403 on `https://openrouter.ai/api/alpha/decisions`.
- Acceptance checklist result and unresolved gaps: Offline contract gates passed; live provider entitlement documented as INTEGRATION_PENDING per stop-and-handoff protocol.
- Behavior before/after and complexity impact: Clean fail-closed behavior verified: provider exhaustion does not fabricate or lose results; deterministic verifiers retain suspected status.
- Deferred observations and next eligible task: Next eligible task is `phase-06` (three-mode semantic evaluation and rule decision).
- Delivery: VALIDATED_LOCAL; delivery pending commit and authorized push.
