# Immutable project rules

These constraints consolidate [AGENTS.md](AGENTS.md) and
[MASTER_PLAN.txt](MASTER_PLAN.txt). Agents must not modify them to pass a task.
Only an explicit maintainer instruction may amend a rule; record the reason and
impact in DECISIONS.md. Task status, schedules and changing defaults belong elsewhere.

## R1 — Scope and authority

Build discovery, qualification and opportunity intelligence for the four money
tracks. Preserve legacy compatibility without activating friendly-only money
results. Do not turn the scanner into a coding, pentest or submission agent.
Repository files and verifiable artifacts, never chat history, carry project state.

## R2 — Inspect before editing

Read the relevant files, trace callers and runtime flow, inspect dependencies and
related tests, then report the current behavior before editing. Preserve unrelated
dirty work. Work on one bounded task; record unrelated issues as deferred observations.

## R3 — Discovery and verification

Discovery optimizes recall; verification optimizes precision. Low stars, low PR
counts, missing FUNDING.yml or absent bounty keywords are not sufficient reasons
to exclude an otherwise valid opportunity. Expand queries only for a measured
blind spot and compare under a fixed budget.

## R4 — Evidence is external to AI

AI IS NOT EVIDENCE. Python/GitHub facts own identity, actor, association, issue
state, labels, timestamps, money text and URLs. AI may interpret existing source
spans, never invent or promote facts or authority. Validate cited source identity,
text, actor, association and timestamp before using semantic output.
Random commenters, links alone, funding/sponsorship, quoted rewards, recent random
comments and an OPEN issue do not independently prove payment or availability.

## R5 — Final qualification

Python owns thresholds, score, opportunity type, verification state, sink and
eligibility. A paid issue qualifies only with VERIFIED payment, CLAIMABLE work,
FRESH or REVIVED liveness, authoritative payment evidence, a payable type and a
passing final zero-trust gate. Amount comes from winning payment evidence or is
unknown. Repo-level programs must not masquerade as actionable issue tasks.
Unknown, conflicting or ungrounded semantic results cannot create qualified output.

## R6 — Bounded semantics

Use deterministic extraction and obvious decisions first, JEV for atomic semantic
questions, then at most one optional LLM escalation per semantic packet/version.
Preserve probabilities. Keep models configurable and provider logic outside business
policy. Preserve bounded transport failover, not model-shopping or consensus loops.
Provider failure preserves safe deterministic results; unresolved cases need review.
Cache by candidate identity, relevant source content, provider/model and schema.

## R7 — Simplicity and compatibility

Preserve token rotation, rate limits, persistent state, SearchSpaceSharder, atomic
writes, daemon mode, CLI compatibility where possible, provider fallback, logging
and Pydantic validation. No unrelated redesign, UI change, database, framework
migration, speculative adapter, track, agent or abstraction. New abstractions need
two real production callers or a centralized critical policy. New semantic states
need a live case not representable by payment, claimability and liveness.
Regex additions need a proven live error and a simple precise deterministic rule.

## R8 — Verification and behavioral changes

Every implementation task adds or updates meaningful tests under `tests/` and runs
relevant tests. Cover the production path, not only helpers. Run broader regression
for policy/routing/persistence changes. Record commands, exit codes and failures.
Never weaken assertions to hide bugs. Document before/after changes to thresholds,
classifications, scoring, TTLs, coverage, provider routing or schema.
Documentation-only work checks links, consistency and diff; it does not need
artificial runtime tests or confer implementation acceptance.

## R9 — Live evidence and cost

Fixtures, commit titles and exit 0 are not proof of live precision, recall, quota
or provider availability. Benchmarks use isolated fresh state, fixed queries/pages,
date windows, account conditions and stopping rules. Planned/executed queries must
match or the run is invalid. Audit all qualified and bounded stratified review/reject
samples. Do not impose a quota of ten qualified targets or relax evidence to improve yield.
Never commit secrets or production state. Live runs must have explicit bounded scope
and cost; a documentation request does not start paid provider calls.

## R10 — Completion and delivery

Run TEST → FIX → TEST AGAIN until required checks and acceptance gates pass.
Update CURRENT_STATE and the task receipt before a detailed, task-scoped commit.
Do not commit unrelated files. Do not start a dependent task while a prerequisite
gate is unmet. Missing credentials or evidence mean pending/blocked, never complete.

MASTER_PLAN section 29 also requires successful push, HEAD equal to origin/main
and a clean tree for its final COMPLETE label. Record local validation and delivery
separately. Commit success alone is not published completion. Do not force-push,
reset unrelated work or claim remote synchronization without checking it. Publication
must be within the active task authorization; otherwise record DELIVERY_PENDING.

## R11 — Reporting

Use exactly these phase-report sections: Current state discovered; Changes
implemented; Files changed; Behavior before vs after; Tests run; Remaining risks;
Deferred observations; Recommended next phase. Within those sections answer the
measured bottleneck, complexity impact, new capability, future simplification and
contribution to finding real paid opportunities. Keep reports concise and evidenced.
