# Acceptance criteria

## AC-DOC — Documentation maintenance

- All requested root documents and ordered task files exist and link correctly.
- RULES contains durable policy; PLAN has an acyclic dependency order; CURRENT_STATE
  has a dated code baseline, evidence limits, blockers and one next task.
- Each task has prerequisites, allowed/forbidden scope, work, tests, acceptance,
  stop conditions and an evidence receipt; prompts retain MASTER_PLAN section 53.
- Current code is separated from target architecture and historical claims.
- No runtime/provider prompt, secret or production-state changes; diff check passes.
- Record documentation checks and relevant existing regression results. Documentation
  acceptance is not acceptance of A–H or permission to launch those phases.

## AC-COMMON — Every implementation task

- Inspect callers, dependencies and tests; record the measured bottleneck and
  behavior before/after. Stay within the selected task and preserve RULES invariants.
- Add/update meaningful tests under `tests/`; demonstrate the real production route
  with deterministic GitHub/provider-shaped fixtures, not helper-only assertions.
- Record command, date, code revision, environment, exit code, counts and failures.
- Run relevant tests and full applicable regression for gate/routing/state/schema
  changes. Fix regressions; do not silently weaken assertions.
- Audit all required live evidence. Missing credentials, source access, cost data
  or manual labels stays explicitly pending; unknown is not true.
- Update CURRENT_STATE, task receipt and changed architecture/decisions before commit.
- Review the diff, commit only scoped files, verify clean scoped state. For final
  COMPLETE, record push and current HEAD/origin/main equality per MASTER_PLAN §29.
  Otherwise retain DELIVERY_PENDING; never infer remote state from old tracking refs.

## AC-A — Reproducible baseline

Three valid isolated runs with frozen query/page budget, date windows, token/account
conditions and stopping rules. Planned/executed query identities must match. Audit
100% qualified plus up to 30 review and 30 reject per run, stratified by track/family
(all if fewer). Each label records true_paid, applies_to_target, external_allowed,
claimable_now, active_now, evidence_valid, URL, reason and reviewer/date.
Report unique candidates/query, payment verified/query, payment∩claimable/query,
qualified/query, repo diversity, precision denominator, observed misses, calls,
tokens, cache hits and cost/qualified. Zero qualified is valid; undefined ratios are
reported as such. A sampled miss rate is not a claim of global GitHub recall.

## AC-B — Provider acceptance

Production-path tests cover Command Code-only, OpenRouter-only, configured fallback
and no-provider configurations. Cover response contracts, probability preservation,
401/403/429/5xx, timeout, malformed output, missing usage, secret redaction and cache
invalidation by provider/model/schema/source. A live catalog and bounded JEV plus
selected chat smoke probe prove endpoint/model entitlement; record usage/cost and
timestamp. Recheck official provider documentation at execution time. Mock success
or catalog access alone does not establish inference availability.

## AC-C — Semantic comparison

Run deterministic-only, JEV and JEV+one-LLM on the same corpus/live budget. Audit
all qualified and every promotion/suppression. Include quoted/third-party rewards,
unauthorized actors, expired payment, unavailable work and authoritative revival.
Require zero evidence-free or false-qualified promotions. Report precision, sampled
recall, unresolved, escalation rate and cost. Remove rules only with a grounded
before/after comparison; otherwise record KEEP_RULES with its evidence limits.

## AC-D/E/F — Recall and current programs

Recall changes must recover an audited miss or increase audited true qualified yield
under the same budget, with no new false positives among newly qualified outputs.
Record deduplication, cursor behavior and cost. Revert unsupported query expansion.
For each program track validate program_active, external_eligible, current_entry_point
and task_specific where applicable; distinguish confirmed program from actionable task.
Test stale policies, disclosure-only policies, grants already awarded and closed tasks.
Schema changes require compatibility/version tests. A platform adapter requires a
named measured gap, deterministic cross-source identity, safe conflict/failure handling,
one live smoke test and measured benefit; otherwise record a conditional skip.

## AC-G — Handoff and operations

Consumer fixtures read identity, repo/issue URL, amount, source evidence, claimability,
freshness and next action. Repeated scans, closure/assignment changes, provider failure,
restart during writes and daemon cycles must preserve consistent state and remove
ineligible handoffs without duplicates. Programs do not become fake actionable issues.
Document recovery and schema behavior; fixture coverage alone does not prove live operations.

## AC-H — MVP and production

MVP requires at least three valid live benchmarks on different days, audited qualified
opportunities from multiple repositories, no fake/quoted/unavailable/stale qualified
targets, safe restart/provider failure, measured cost and usable handoff. No ten-target
quota. Production requires continued multi-day/multi-repo evidence of stable precision
by track, observed misses, cost, cache, freshness and handoff usability. Record the
evaluation window and agreed operational thresholds before declaring readiness;
the source plans do not supply universal numeric production SLOs.
