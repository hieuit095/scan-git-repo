# Paid Opportunity Radar

## Purpose

Find real, current paid opportunities that an external contributor can claim,
with enough source evidence to make a decision. This repository owns discovery,
qualification and opportunity intelligence. It does not implement tasks, exploit
targets or submit pull requests to discovered repositories.

Production tracks are `paid_issue`, `paid_repo`, `security` and `grant`.
Reputation/friendly-repository discovery remains a legacy compatibility concern;
friendliness alone must never qualify for money output. This resolves the broader
historical two-goal description in AGENTS.md using MASTER_PLAN.txt sections 1–3
and the current production registry.

## Repository sources of truth

Chat history is not a source of truth. Persist decisions, evidence references and
task status in this repository before handing work to another agent.

| Document | Owns |
| --- | --- |
| [AGENTS.md](AGENTS.md) | Agent entry point and execution workflow |
| [RULES.md](RULES.md) | Immutable constraints; no progress tracking |
| [PLAN.md](PLAN.md) | Roadmap, dependencies and legacy phase mapping |
| [CURRENT_STATE.md](CURRENT_STATE.md) | Dated observations, evidence, blockers and next task |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Runtime flow, boundaries and intended architecture |
| [DECISIONS.md](DECISIONS.md) | Why decisions were chosen and their consequences |
| [ACCEPTANCE_CRITERIA.md](ACCEPTANCE_CRITERIA.md) | Evidence required to accept work |
| [tasks/phase-01.md](tasks/phase-01.md) onward | Bounded executable assignments and per-task evidence |

Code and reproducible results describe **what exists**; RULES and the product
constitution describe **what is required**. A code/policy mismatch is a gap,
not permission to weaken policy. CURRENT_STATE owns current status; PLAN owns
ordering. Keep task status and CURRENT_STATE synchronized in the same change.

[MASTER_PLAN.txt](MASTER_PLAN.txt) remains the detailed product constitution.
Its sections 35–41 and 54 contain historical progress labels, not current proof.
[ROADMAP_TO_PAID_RADAR.md](ROADMAP_TO_PAID_RADAR.md) preserves detailed A–H
requirements. The new task IDs do not renumber historical implementation phases.
[GEMINI.md](GEMINI.md) is an alternate agent entry point.
[project_map.md](project_map.md) and much of [README.md](README.md) describe older
versions; consult ARCHITECTURE and actual code before relying on them.

If normative requirements conflict, record the exact conflict and stop the
dependent change. Do not silently replace rules with a chat inference.

## Success

A small auditable list of paid opportunities is more useful than many unverified
search hits. Measure qualified yield, audited precision, observed misses, current
claimability, source validity and API cost. Zero qualified results can be correct.
MVP and production readiness require repeated live evidence, not fixture counts.
