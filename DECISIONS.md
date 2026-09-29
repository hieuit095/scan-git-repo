# Architecture decisions

These entries record rationale, not retrospective proof of implementation. Add a
dated entry with context, choice, consequences, alternatives and source when a
decision changes. Never rewrite an old decision silently.

## D001 — Repository-owned state (2026-09-29, adopted)

Context: progress was scattered across master-plan labels, roadmap text, code and
commit titles. Choice: RULES owns constraints, PLAN owns order, CURRENT_STATE owns
status, tasks own scoped receipts. Chat is not authoritative. Consequence: a new
agent can resume from files; updates must synchronize status and evidence. Alternative
rejected: relying on chat summaries or copying mutable status into every document.
Source: maintainer's documentation request.

## D002 — Money-only production scope (existing policy, restated 2026-09-29)

Context: historical AGENTS/README discuss reputation; MASTER_PLAN sections 1–3
and the Scanner registry focus on paid opportunities. Choice: retain four money
tracks and legacy friendliness parsing without money qualification. Consequence:
clear business boundary; no reputation-engine expansion in this roadmap.
Alternative rejected: treating funded/friendly repositories as paid tasks.

## D003 — Python owns facts and final policy (existing policy)

Context: model confidence cannot prove payment or eligibility. Choice: source-backed
facts, deterministic authority and a centralized final gate. JEV interprets atomic
semantics; an optional LLM handles residual ambiguity. Consequence: fail closed and
accept lower yield rather than invent evidence. Alternative rejected: model verdict
or arbitrary score directly controlling the sink. Source: MASTER_PLAN sections 6–12.

## D004 — Reuse the current implementation (2026-09-29, adopted)

Context: code already contains A–E/G work while old plans call it future work.
Choice: verify and repair existing routes instead of reimplementing phases from
their titles. New task IDs map to A–H and historical 11–16. Consequence: earliest
missing acceptance gate wins, even when later code exists. Alternative rejected:
claiming completion from commit messages or blindly restarting the architecture.

## D005 — Evidence before expansion (existing policy)

Choice: compare deterministic/JEV/JEV+LLM on a fixed audited corpus before deleting
rules; add discovery families or one platform adapter only for measured misses.
Economic ranking is deferred until real qualified inventory warrants it. Consequence:
KEEP_RULES and SKIPPED_CONDITIONAL are legitimate recorded outcomes, not hidden failures.
Source: MASTER_PLAN sections 17–18, 25–34 and roadmap C–F/H.

## D006 — Keep scanner and downstream execution separate (existing policy)

Choice: a compact source-backed handoff is the boundary; confirmed programs and
actionable tasks remain distinct. Consequence: the scanner does not clone, exploit,
implement or submit on targets. Source: MASTER_PLAN sections 1, 22 and 40.

## D007 — Preserve delivery requirements explicitly (2026-09-29, adopted)

Context: MASTER_PLAN section 29 requires commit, push, synchronized origin/main and
clean tree; documentation maintenance does not itself request publication or live
scanning. Choice: record validation and delivery independently; use DELIVERY_PENDING
when only a local commit exists. Consequence: no unsupported COMPLETE claim and no
implicit weakening of the constitution. Publication is a distinct scoped action.
