# Architecture

Survey baseline: `405eda4`, 2026-09-29. This is a code-grounded map, not a claim
that the live acceptance gates have passed.

## Current runtime

```mermaid
flowchart TD
    CLI[main.py / start.py daemon] --> Config[models.ScanConfig]
    Config --> Scan[scanner.Scanner.run_scan]
    Scan --> Discovery[discovery channels + GitHubClient]
    Discovery --> Union[CandidateUnion: identity and provenance]
    Union --> Tracks[Per-track routing and deterministic verifiers]
    Tracks --> Semantic[Paid-issue SemanticReviewer when enabled]
    Semantic --> Sources[Source/span validation and reconciliation]
    Sources --> Gate[models.verify_money_track_outcome]
    Tracks --> Gate
    Gate --> Results[Canonical entries: qualified / review / rejected]
    Results --> Sink[target_repo.json]
    Results --> Handoff[Actionable handoff_manifest.json]
```

The macro/repository route also queues AI analysis through AIOrchestrator;
`finalize_verdict` grounds provider output before track aggregation. The diagram
does not imply all candidates call JEV or that every program becomes a task.

| Owner | Runtime responsibility | Related tests |
| --- | --- | --- |
| `main.py`, `start.py`, `models.ScanConfig` | CLI, daemon and configuration | `tests/test_config_sync.py` |
| `github_client.py` | GitHub transport, token fleet, rate limits, source retrieval | `tests/test_discovery_runtime.py` |
| `discovery.py` | Query families, channels, candidate union, provenance and coverage | `tests/test_discovery_foundation.py`, `tests/test_phase_d_discovery_recall.py` |
| `paid_issues.py` | Payment, authority, claimability and liveness for issues | `tests/test_paid_issue_claimability.py`, `tests/test_payment_current_state.py` |
| `security_bounties.py`, `grants.py`, `models.py` | Program evidence, current state and final eligibility | `tests/test_phase_e_current_state.py`, `tests/test_zero_trust_boundary.py` |
| `semantic_review.py` | Packet, probabilities, source spans, cache and reconciliation | `tests/test_semantic_decision_layer.py` |
| `ai_orchestrator.py` | Macro provider failover and separate issue semantic routing | `tests/test_commandcode_provider.py`, `tests/test_jev_integration.py` |
| `jev_analyzer.py`, `commandcode_client.py`, `openrouter_analyzer.py`, `minimax_analyzer.py` | Provider request/response adapters | `tests/test_jev_native_contract.py`, `tests/test_commandcode_provider.py` |
| `scanner.py`, `models.TargetEntry` | Scheduling, routing, aggregation, sink and handoff | `tests/test_multitrack_isolation.py`, `tests/test_downstream_handoff.py` |
| `benchmark_runner.py`, `semantic_evaluator.py` | Isolated baseline/audit and three-mode evaluation | `tests/test_benchmark_harness.py`, `tests/test_semantic_evaluator.py` |

Production registry: MacroRepositoryDiscoveryChannel, PaidIssueDiscoveryChannel,
SecurityBountyDiscoveryChannel and DeveloperGrantDiscoveryChannel. Friendly repository
code exists but is dormant in this registry. Candidate canonical identity and
per-track outcomes prevent duplicate query hits from being counted as new opportunities.

## State and outputs

State under the configured output directory includes `.scan_state.json` (sharder),
`.discovery_coverage.json` (coverage/cursors), `scanned_history.json` (reprocessing)
and `.semantic_cache.json` (semantic packets). Default output is `target_repo.json`;
`handoff_manifest.json` is a derived actionable consumer view. Consult ScanConfig
for overrides and models for exact schemas, rather than copying legacy README examples.
Writers use temporary-file/replace paths; failure/restart guarantees still need
acceptance evidence. Isolation applies to all these files during benchmarks.

## Prompt inventory and trust boundary

| Prompt location | Consumers / purpose | Boundary |
| --- | --- | --- |
| `prompts.py::SYSTEM_PROMPT` | OpenRouterAnalyzer and MiniMaxAnalyzer macro analysis | Legacy verdict/score language is advisory; Python revalidates |
| `jev_analyzer.py` decision questions | Typed repository JEV decisions | No answer is payment evidence |
| `semantic_review.py::build_jev_semantic_questions` | Atomic paid-issue questions and source selection | Probabilities and citations require validation |
| `ai_orchestrator.py::escalate_semantic_issue` | One optional issue semantic LLM review | Supplied source IDs only; no invented money/actors/time |
| `MASTER_PLAN.txt` section 53 and roadmap section 6 | Implementation-agent instructions | Converted to bounded task prompts under `tasks/` |

No separate implementation-prompts document was found in the tracked file inventory.
Runtime model prompts and implementation-agent prompts serve different purposes.
This documentation change does not rewrite runtime prompts.

## Intended architecture and known gaps

The target pipeline is deterministic facts/fast decisions → JEV for ambiguity →
one optional LLM review → source validation → Python final gate. Product outcomes
are QUALIFIED, REVIEW and REJECT; internal enums remain implementation details.

At the survey baseline, `Scanner.__init__` constructs SemanticReviewer only when
`semantic_review_enabled` and `openrouter_api_key` are truthy. Command Code-only
credentials therefore do not activate that production branch despite transport
support. Phase 04 must test and resolve this explicitly. Benchmark defaults also
derive semantic enablement from OpenRouter presence; provider parity must be checked.
Macro AI analysis still has legacy verdict/score prompts and separate fallback
behavior. Do not describe the target fast path as universal current behavior.

For current acceptance status and next actions see [CURRENT_STATE.md](CURRENT_STATE.md).
