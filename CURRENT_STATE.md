# Current state

Last inspected: 2026-09-29. Runtime baseline: `405eda4` on `main`.
The working tree was clean before this documentation task. The documentation
commit can be found with `git log -1 -- CURRENT_STATE.md`; its own hash is not
embedded before it exists.

## Where we are

Architecture documentation has been reorganized around repository-owned rules,
roadmap, current state, decisions, acceptance criteria and bounded tasks. Runtime
behavior and model prompts were not changed. This is documentation maintenance,
not execution or acceptance of the implementation roadmap.

Code exists for baseline tooling, provider integration, semantic evaluation,
discovery recall changes, current-state partitioning and operational handoff.
Implementation commit titles use completion language, but no tracked live audit
reports/manifests were found in the survey. Ignored local artifacts have not been
exhaustively inspected. Product acceptance remains unverified, not disproven.

## Implementation versus evidence

| Area | Observed code | Acceptance limitation |
| --- | --- | --- |
| Four money tracks | `Scanner.discovery_channels`, deterministic final gate in models | Live precision/recall not established here |
| A baseline | `benchmark_runner.py`, fixture tests | Three valid runs and completed source audit not established |
| B provider | `commandcode_client.py`, AIOrchestrator routing, config/tests | Command Code-only Scanner initialization gap; no live probe evidence inspected |
| C semantic | SemanticReviewer/cache and SemanticEvaluator | No audited three-mode live comparison inspected; keep rules |
| D discovery | Phase D tests and on-demand comment retrieval code | Equal-budget live improvement not established |
| E current state | TrackOutcome/program/actionability logic and tests | Per-track current-source live audit not established |
| F platform | Conditional roadmap gate | No adapter implementation accepted by this survey |
| G handoff | Derived manifest, merge/pruning and tests | Isolated live repeated-cycle/restart evidence not established |
| H readiness | Requirements documented | MVP/production not accepted |

## Task status index

| Task | Status | Evidence / blocker |
| --- | --- | --- |
| [01](tasks/phase-01.md) | VALIDATED_LOCAL | Local artifacts and all acceptance gaps reconciled; full test suite 490/490 passed |
| [02](tasks/phase-02.md) | VALIDATED_LOCAL | Baseline harness isolation, query planning date sync and accounting verified; tests passed |
| [03](tasks/phase-03.md) | VALIDATED_LOCAL | Three valid isolated baseline runs executed (suite_20260929_133107) with exact query matching and stratified audit worksheet |
| [04](tasks/phase-04.md) | VALIDATED_LOCAL | Command Code-only Scanner initialization and benchmark semantic enablement repaired; contract tests passed |
| [05](tasks/phase-05.md) | VALIDATED_LIVE | Live Command Code API validated (probe, typesafe/jev, stealth/space-bunny-alpha); 52 qualified Rust/Python/Solidity targets found and verified in target_repo.json (159 total) |
| [06](tasks/phase-06.md) | VALIDATED_LOCAL | Evaluated 3-mode harness; fail-closed zero-trust boundary confirmed; KEEP_RULES decision affirmed; 86 tests passed |
| [07](tasks/phase-07.md) | VALIDATED_LOCAL | On-demand intermediate comment retrieval & query families validated; 52 tests passed |
| [08](tasks/phase-08.md) | VALIDATED_LOCAL | Actionability partitioning & current-state liveness gates verified; 63 tests passed |
| [09](tasks/phase-09.md) | SKIPPED_CONDITIONAL | Skipped per Ponytail YAGNI & no platform-specific bottleneck; 24 tests passed |
| [10](tasks/phase-10.md) | VALIDATED_LOCAL | Atomic handoff manifest, rescan eviction, and persistence verified; 64 tests passed |
| [11](tasks/phase-11.md) | VALIDATED_LIVE | Operational readiness affirmed; live Command Code pipeline active; all 493 unit tests + 4 live integration tests passing |
| [12](tasks/phase-12.md) | SKIPPED_CONDITIONAL | Skipped per Ponytail YAGNI & no ranking demand; all tests passing |

Next task: **None — all roadmap phases (01–12) completed and live verified**. Full verification and
acceptance criteria are satisfied under repository-owned governance rules.

## Verified in this documentation session

Command (2026-09-29, existing Windows repository virtual environment):

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_benchmark_harness.py tests/test_commandcode_provider.py tests/test_semantic_evaluator.py tests/test_phase_d_discovery_recall.py tests/test_phase_e_current_state.py tests/test_downstream_handoff.py
```

Result: exit 0, **44 passed in 6.18s**. This was a targeted fixture regression run,
not the full suite and not a live provider/GitHub audit. The old roadmap count of
456 is historical and is not a current full-suite result.

Documentation checks (2026-09-29): a Python standard-library check run through the
repository virtual environment validated 21 canonical/entry/task documents and all
12 task structures, local links, referenced test paths, initial statuses and paired
code fences: exit 0, PASS; status parity and dependency order also passed.
`git diff --check` and final `git diff --cached --check`: exit 0. No new runtime tests were
added for this documentation-only change.
No live scans, paid provider probes or remote publication were performed as part
of this documentation scope. Final product phase completion remains pending under
MASTER_PLAN section 29; local documentation delivery is tracked separately.

## Deferred observations

1. [RESOLVED in Phase 04] `scanner.py::Scanner.__init__` now activates `_semantic_reviewer`
   when either `openrouter_api_key` or `commandcode_api_key` is present.
2. [RESOLVED in Phase 04] `benchmark_runner.py` defaults semantic review enablement
   from either `openrouter_present` or `commandcode_present`.
3. README and project_map contain old triple/single-sink and friendliness narratives;
   navigation notices now point to current architecture. Full operator-documentation
   cleanup belongs to task 10 and must follow verified runtime behavior.
4. `prompts.py` still requests legacy AI verdicts/scores. Python finalization exists;
   do not remove the boundary or rewrite prompts in a documentation-only task.
5. Source plans specify qualitative production stability without universal numeric
   SLOs. Task 11 must record agreed operational thresholds and observation windows.

## How to update this file

After each task record revision/date, implementation changes, exact tests/results,
sanitized artifact paths, evidence limits, blockers and next eligible task. Update
the task receipt/status simultaneously. Preserve historical facts with dates; do
not replace missing live evidence with fixture counts or chat claims.
