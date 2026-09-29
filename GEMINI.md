# Agent entry point

Read and follow [AGENTS.md](AGENTS.md). The canonical workflow is:

1. Read [RULES.md](RULES.md), [PLAN.md](PLAN.md), [CURRENT_STATE.md](CURRENT_STATE.md).
2. Select the next eligible task from PLAN and read its complete prompt.
3. Inspect actual code, callers and tests; report current behavior before editing.
4. Implement only the task scope, run tests, fix failures and verify acceptance.
5. Update CURRENT_STATE and the task receipt, review the diff and commit scoped files.
6. Continue only when prerequisites and the active request allow it.

Use [PROJECT.md](PROJECT.md), [ARCHITECTURE.md](ARCHITECTURE.md),
[DECISIONS.md](DECISIONS.md) and [ACCEPTANCE_CRITERIA.md](ACCEPTANCE_CRITERIA.md).
Chat history is not a source of truth. Do not maintain a second independent set of
rules here. Do not infer completion from model output, commit titles or old plans.
