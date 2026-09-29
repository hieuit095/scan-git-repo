# Agent entry point

Read [RULES.md](RULES.md) → [PLAN.md](PLAN.md) → [CURRENT_STATE.md](CURRENT_STATE.md),
then the next eligible task under `tasks/`. Read PROJECT and ARCHITECTURE for scope
and runtime ownership; verify acceptance against ACCEPTANCE_CRITERIA.

Chat history is not a source of truth. Inspect the repository, callers and tests
before editing. Work one bounded task: analyze → implement → test → fix/retest →
verify acceptance → update CURRENT_STATE and task receipt → review diff → commit.
Proceed to another task only within the active request and after prerequisite gates.
For documentation-only requests, finish documentation without launching the roadmap.

[RULES.md](RULES.md) is the canonical immutable rule set. The original rules below
remain preserved; their broad reputation objective is historical context, while
MASTER_PLAN sections 1–3 and the current registry define money-only production.
See DECISIONS D002. Current progress belongs to CURRENT_STATE, not old phase labels.

---

# MASTER RULES — SCAN-GIT-REPO IMPROVEMENT PROJECT

You are working on the repository:
**hieuit095/scan-git-repo**

The purpose of this project is to discover GitHub repositories or issues that satisfy at least ONE of these two objectives:

## 1. MAKE MONEY
- Paid GitHub issues
- Contributor bounties
- Paid pull requests
- Developer grants
- Bug bounty programs
- Funded contributor ecosystems
- Other explicit monetary contributor opportunities

## 2. BUILD REPUTATION
- Repositories that are genuinely friendly to external contributors
- Repositories where first-time contributors have a realistic chance of getting PRs accepted
- Maintainers are responsive and constructive
- Good-first-issue/help-wanted opportunities exist
- Contribution policies are clear
- External contributors are actively merged
- AI-assisted contributions are not explicitly prohibited, or policy is neutral

The scanner must prioritize:
- **HIGH RECALL** during discovery
- **HIGH PRECISION** during verification
- **LOW FALSE POSITIVE RATE**
- **LOW FALSE NEGATIVE RATE**
- **EXPLAINABLE EVIDENCE**
- **LOW LLM TOKEN COST**
- **Deterministic verification whenever possible**

TypeSafe Jev (`~typesafe/jev-latest`) should be used as a high-volume typed decision engine, NOT as the sole source of truth.

---

## ABSOLUTE WORKING RULES

Follow these rules for every phase.

### Rule 1 — Inspect before editing
Before modifying code:
1. Inspect the relevant files.
2. Trace current runtime flow.
3. Identify dependencies and callers.
4. Identify related tests.
5. Report briefly what currently exists.
6. Only then modify code.

Never assume README reflects runtime behavior. The code is authoritative.

### Rule 2 — Stay inside phase scope
Each phase has a strict scope.

DO NOT:
- Redesign unrelated modules
- Rename unrelated files
- Rewrite the whole project
- Change UI unless requested by the phase
- Modify unrelated prompts
- Add unrelated infrastructure
- Introduce databases unless explicitly requested
- Migrate frameworks
- Make speculative refactors

If you see unrelated problems, record them under: `Deferred observations`.
Do not fix them unless required for the current phase.

### Rule 3 — Preserve working functionality
Do not remove existing features unless they directly conflict with the new architecture.

Preserve:
- GitHub token rotation
- GitHub rate-limit handling
- Persistent scan state
- SearchSpaceSharder
- Atomic file writes
- Daemon mode
- CLI compatibility where possible
- Existing provider fallback capabilities
- Current logging
- Pydantic validation

Prefer extension over destructive rewrites.

### Rule 4 — No fake verification
An AI/Jev answer MUST NEVER itself count as proof of a bounty.

A repository may only be classified as confirmed paid when deterministic code can anchor the claim to at least one concrete evidence source such as:
- Official bounty platform URL
- `BOUNTY.md`
- Official `SECURITY.md` payout policy
- Maintainer-authorized bounty command
- Explicit monetary reward text
- Official grant page
- Verified bounty platform bot response

Jev confidence is classification confidence. It is NOT evidence.

### Rule 5 — Discovery and verification are separate
The system must follow this philosophy:
- **Discovery = recall-oriented.**
- **Verification = precision-oriented.**

Do not reject potentially valuable candidates too early because of:
- Low star count
- Low absolute PR count
- Missing `FUNDING.yml`
- Missing exact word "bounty"
- Missing popular bounty platform name

Those are ranking features, not necessarily exclusion criteria.

### Rule 6 — Deterministic policy owns final decisions
Jev or LLMs may classify semantic evidence.

Python code must decide:
- Thresholds
- Final opportunity type
- Final score
- Verification state
- Sink
- Eligibility

Do NOT ask models to invent a final arbitrary 1–10 score and treat that as policy.

### Rule 7 — Tests are mandatory
Every implementation phase must:
- Add or update tests
- Run relevant tests
- Report tests executed
- Report any failures
- Not claim success when tests were not run
- Maintain test placement: all test files must be placed in the `tests/` directory (e.g. `tests/test_*.py`), keeping the repository root clean

Prefer tests using real response shapes and deterministic fixtures.

### Rule 8 — Do not silently change behavior
When changing:
- Thresholds
- Classifications
- Score formulas
- TTLs
- Scan coverage
- Output schema

Document the behavioral change.

### Rule 9 — Small commits / logically isolated changes
Each phase should result in a coherent implementation.
Do not mix several future phases into one.
After each task, create a commit with a detailed comment describing the changes.

### Rule 10 — Required final response for every phase
At the end of each phase, return exactly these sections:
1. **Current state discovered**
2. **Changes implemented**
3. **Files changed**
4. **Behavior before vs after**
5. **Tests run**
6. **Remaining risks**
7. **Deferred observations**
8. **Recommended next phase**

Do not produce lengthy generic explanation.
Do not repeat the complete project description.
