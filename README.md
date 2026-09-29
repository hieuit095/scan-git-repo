> Current project navigation: [PROJECT](PROJECT.md) · [ARCHITECTURE](ARCHITECTURE.md)
> · [RULES](RULES.md) · [PLAN](PLAN.md) · [CURRENT_STATE](CURRENT_STATE.md).
> Several sections below describe historical modes and sinks. Current production
> uses four money tracks, `target_repo.json` and a derived actionable handoff.
> Use the linked architecture and runtime code for current behavior; legacy feature
> descriptions do not establish acceptance or activate friendly-only discovery.

# Bounty Hunter Radar

> **Autonomous Zero-Trust intelligence system for discovering paid GitHub bounty issues, funded open-source ecosystems, and high-quality training-ground repositories — with a triple-sink storage architecture.**

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![AI: MiniMax-M2.7](https://img.shields.io/badge/AI-MiniMax--M2.7-purple.svg)](https://www.minimaxi.com/)
[![Status: Active](https://img.shields.io/badge/status-active-brightgreen.svg)]()\

---

## Vision

The open-source ecosystem is increasingly financially rewarding — but identifying *real*, *verified*, and *claimable* paid opportunities buried across hundreds of thousands of GitHub repositories is a manual, full-time job.

**Bounty Hunter Radar** eliminates this entirely. It runs 24/7 as an autonomous intelligence pipeline operating in two distinct modes:

**Mercenary Mode** — Hunting paid opportunities:
1. **Micro-Targets** — Individual paid issues with verified `/bounty $N` slash commands posted by maintainers, confirmed by Algora, Polar, or similar platforms.
2. **Macro-Targets** — Repositories operating formal grant programs, ecosystem funds, or paid contributor programs with documented proof of recent payment.

**Training Mode** — Building reputation while bounties are scarce:
3. **Friendly Repos** — High-quality, welcoming repositories that score above `MIN_FRIENDLY_SCORE`. No money required, but the maintainers must be courteous, responsive, and open to newcomers (including AI-assisted contributions).

Every finding passes a **Zero-Trust verification pipeline** before it reaches the output files. The system assumes every match is spam until it proves otherwise.

---

## Core Philosophy: Bifurcated Strategy

| Mode | Target | Gate | Sink |
|------|--------|------|------|
| **Mercenary** | Paid Issues (`entry_type = "issue"`) | None — money justifies difficulty | `target_issue.json` |
| **Mercenary** | Funded Ecosystems (`entry_type = "repo"`) | None — fund existence is sufficient | `target_repo.json` |
| **Training** | Unpaid repos | `friendliness_score >= MIN_FRIENDLY_SCORE` | `target.json` |

> Friendly targets are **never mixed with paid targets**. USD telemetry is computed only from paid sinks.

---

## Goals

| Goal | Implementation |
|------|---------------|
| **Never save a fake bounty** | 5-layer Zero-Trust pipeline rejects everything that can't prove payment |
| **Reject narrative-only matches** | Regex + AI distinguishes imperative commands from discussion |
| **Require authority to post** | Bounty commands only accepted from OWNER, MEMBER, COLLABORATOR, or platform bots |
| **Require bot confirmation for VERIFIED status** | `bot_confirmed` flag set when a known platform bot acknowledges the reward |
| **Never re-analyze unchanged targets** | Amnesia cure tracks `updated_at` + sink priority in `scanned_history.json` |
| **Never downgrade a paid target to training** | Sink priority guard: Issue (3) > Repo (2) > Friendly (1) — can only upgrade |
| **Never miss a price increase** | HOT TARGET system re-analyzes updated issues with previous amount injected into AI |
| **Alert on bounty cancellations** | Amount drops to `unknown`/`0` → WARNING logged for operator review |
| **Survive GitHub rate limits** | Proactive 25%-threshold pause + 7-retry exponential backoff |
| **Run unattended forever** | Daemon mode + Rich TUI dashboard |

---

## Features

### 🎯 Triple-Sink Discovery Engine

Every scan cycle searches for two types of financial targets simultaneously, with a third qualifying path for unpaid-but-welcoming repos:

**Micro-Target (Issue) Search — Sink: `target_issue.json`:**
- GitHub GraphQL searches for issues matching `"/bounty $" is:issue is:open no:assignee`
- Uses `updated:` date filter — catches old issues that just received a `/bounty` comment
- **Round-Robin Language Sharding**: cycles through every configured language at the current star bucket before descending to the next tier
- **Star-Bucket Grid**: fixed 50-star steps descend from `STAR_RANGE_MAX` to `STAR_RANGE_MIN`. State persisted in `.scan_state.json`

**Macro-Target (Ecosystem) Search — Sink: `target_repo.json`:**
- Searches repository READMEs and descriptions for: `"Grant Program"`, `"Ecosystem Fund"`, `"Paid Contributors"`, `"Bounty"`
- Fetches `README.md`, `README.rst` (fallback), and `.github/FUNDING.yml` inline in a single GraphQL query
- No extra API calls required; merge rate is computed at search time

**Training Ground (Unpaid) — Sink: `target.json`:**
- Any target that fails the paid gate but scores `friendliness_score >= MIN_FRIENDLY_SCORE`
- Evaluated by the same AI — no extra passes required; friendliness is always scored
- Strict AI filter: Toxic or restrictive repos flagged and rejected regardless of quality

---

### 🔀 Language-Agnostic High-Density Batch Engine

Targets from every shard iteration and every language accumulate into a shared **AI_MAX_TOKENS pending queue** (default: 45,000). Batches are dispatched to MiniMax only when the queue reaches maximum density:

```
[Python ★5000..4950] → +17 contexts → queue: 9 800 tokens
[JavaScript ★5000..4950] → +22 contexts → queue: 22 100 tokens
[Rust ★5000..4950] → +8 contexts → queue: 29 300 tokens
...
[Solidity ★5000..4950] → +14 contexts → queue: 45 700 tokens ← FLUSH!
→ MiniMax receives 1 batch: 61 mixed targets, 45 700 tokens

Tokens accumulate natively across language shards and star bounds without forcing premature flushes.
```

Set `AI_MAX_TOKENS` (env) or `--ai-max-tokens` (CLI) to tune flush frequency. Lower values trigger more frequent API calls but finer-grained batching.

At scan end, any remaining queued targets are force-flushed as a final batch.

---

### 🛡️ Zero-Trust 5-Layer Verification

The system applies five independent filter layers. A paid target must pass **all of them**. A training target must pass layers 1–4 and the friendliness threshold.

**Layer 1 — GraphQL Structural Filters** (enforced at query time):
- `is:open` — Only open issues
- `no:assignee` — Nobody has claimed it yet
- `is:issue` — Not PRs or discussions

**Layer 2 — Python Hard Filters** (pre-context, no API calls):
- Issues: `state == "OPEN"` AND `assignees_count == 0` AND `linked_pr_count == 0`
- Ecosystems: `repo_value_score >= 4` AND `merge_rate >= 0.15`

**Layer 3 — Context Fetch + Authority Gate** (post-context, Phase 1 Zero-Trust):

After fetching full issue body, 15 comments, and timeline items:

1. Hard filters are re-run (catches stale GitHub search index)
2. **Authority Gate** (`passes_authority_filters()`):
   - Scans all comments and the issue body for `BOUNTY_COMMAND_REGEX` (`/bounty $N`, `/polar pledge`)
   - **Rejects** if no valid command pattern exists (narrative-only → **REJECTED**)
   - **Rejects** if the command came only from a `CONTRIBUTOR` or `NONE` with no platform bot
   - **Accepts** if command is from `OWNER`, `MEMBER`, or `COLLABORATOR` — or if a known bounty bot confirmed

**Layer 4 — AI Semantic Verification** (MiniMax-M2.7):
- Unified `SYSTEM_PROMPT` with OpenAI-compatible `AnalysisResult` JSON schema
- Issues: COMMAND vs NARRATIVE distinction, authorization, spam rejection, hard-cap at $50k
- Ecosystems: proof of payment within 6 months, FUNDING.yml signal
- AI returns: `entry_type`, `verification_status`, `language`, `issue_info` (structured), `bounty_amount`, `reasoning`

**Layer 5 — Entry-Type-Based Sink Dispatch** (routes to one of three sinks):

| Tier | Condition | Friendliness Gate | Destination |
|------|-----------|------------------|-------------|
| **Tier 1** | `entry_type == "issue"` | ❌ Ignored — money justifies difficulty | `target_issue.json` |
| **Tier 2** | `entry_type == "repo"` | ❌ Ignored — fund existence is sufficient | `target_repo.json` |
| **Tier 3** | `entry_type == "friendly"` or `SUSPECTED` with no bounty | ✅ `score >= MIN_FRIENDLY_SCORE` required | `target.json` |

---

### 🤝 Dual-Purpose Friendliness Audit

The AI always evaluates **both** financial viability and maintainer culture in a single pass:

**Mercenary Mode:** Paid targets bypass all friendliness gates — money is the only currency.

**Training Mode:** Unpaid targets require `friendliness_score >= MIN_FRIENDLY_SCORE`. The AI evaluates maintainer tone, response speed, and receptiveness to newcomers.

---

### 🔐 Bot Confirmation & Verification Matrix

After a target passes all layers, it receives a `verification_status`:

| Status | Criteria | Dashboard |
|--------|----------|-----------| 
| `VERIFIED` | Authority command (`OWNER`/`MEMBER`/`COLLABORATOR`) **AND** platform bot confirmed | ✅ |
| `UNVERIFIED` | Authority command only — no bot confirmation | ⚠️ |
| `SUSPECTED` | Neither authority command nor bot clear (defensive fallback) | 🔍 |
| `FRIENDLY` | Training Ground target — no paid bounty, high friendliness score | 🤝 |

For Macro-Targets (ecosystems): `VERIFIED` requires both `has_funding_yml == True` AND active `repo_funding`.

**Known bounty platform bots** (auto-detected):
- `algora-io[bot]`, `algora[bot]`
- `polar-sh[bot]`, `polar[bot]`
- `opencollective-bot[bot]`, `opencollective[bot]`
- `bountysource[bot]`, `bountysource-salt[bot]`
- `gitcoin-bot[bot]`, `drip-bot[bot]`

---

### 🚨 HOT TARGET Alert System & Amnesia Cure

`scanned_history.json` records each URL with `amount`, `updated_at`, `verified`, and `sink`:

```json
{
  "https://github.com/org/repo/issues/42": {
    "amount": "$100",
    "updated_at": "2025-03-01T10:00:00Z",
    "verified": true,
    "sink": "issue"
  }
}
```

**Amnesia Cure Priority Guard** — Sink priority: `issue (3) > repo (2) > friendly (1)`. A URL previously stored as a paid bounty (`"sink": "issue"`) can **never** be demoted to `"sink": "friendly"` on rescan. Prevents paid repos from appearing in the Training Ground file.

When an issue's `updated_at` advances beyond the stored value:
- Amnesia cure is bypassed — target is re-analyzed
- Previous `old_amount` is injected: *"Previously recorded bounty was $100. Check if it increased!"*
- If AI detects a price increase → `🚨 HOT TARGET ALERT: $100 → $500!`

---

### 📂 Triple-Sink Output Format

Qualified targets are written to **three separate files**:

**`target_issue.json`** — Tier 1: Paid micro-targets (issues):
```json
[
  {
    "entry_type": "issue",
    "issue_url": "https://github.com/org/repo/issues/123",
    "repo_url": "https://github.com/org/repo",
    "target": "https://github.com/org/repo",
    "language": "python",
    "bounty_amount": "$500",
    "repo_fund_status": "Funded (POLAR, OPEN_COLLECTIVE)",
    "issue_info": { "number": 123, "title": "Fix bug in auth", "body": "..." },
    "verification_status": "VERIFIED",
    "scanned_at": "2026-04-04T06:00:00+00:00"
  }
]
```

**`target_repo.json`** — Tier 2: Paid macro-targets (funded ecosystems):
```json
[
  {
    "entry_type": "repo",
    "issue_url": "https://github.com/org/ecosystem#ecosystem",
    "repo_url": "https://github.com/org/ecosystem",
    "target": "https://github.com/org/ecosystem",
    "language": "rust",
    "bounty_amount": "$500-$2000",
    "repo_fund_status": "Funded (GitHub Sponsors)",
    "issue_info": null,
    "verification_status": "VERIFIED",
    "scanned_at": "2026-04-04T06:00:00+00:00"
  }
]
```

**`target.json`** — Tier 3: Training Ground (unpaid, high-friendliness repos):
```json
[
  {
    "entry_type": "friendly",
    "repo_url": "https://github.com/org/welcoming-repo",
    "target": "https://github.com/org/welcoming-repo",
    "language": "go",
    "bounty_amount": "unknown",
    "issue_info": null,
    "verification_status": "FRIENDLY",
    "scanned_at": "2026-04-04T06:00:00+00:00"
  }
]
```

All three files use atomic `tempfile + os.replace` writes. Each sink is independent — a failure in one does not affect the others.

---

### 🖥️ Triple-Sink Rich Dashboard (`start.py`)

Launch with `python start.py` for a live terminal UI showing real-time financial tracking:

```
┌──────── BOUNTY HUNTER RADAR · ZERO-TRUST ──────────────────────────────┐
│ Zero-Trust Engine    │ Langs: Python,Rust | Stars: ★500–20000 │Scanning●│
│ Sharding Matrix      │ Cursor: Go ★4901..4950                  │ Dynamic │
│ AI Strategist        │ MiniMax-M2.7 | MICRO + MACRO prompts   │✅ $3,750 │
│ Verification Matrix  │ ✅ VERIFIED:8 · ⚠️ UNVERIFIED:3 · 🔍:1  │⚠️ $1,250 │
│                      │ 🌐 Ecosystems: 5 · 🤝 Training: 12      │(score≥9) │
│ Sink Targets         │ ✅ solana-labs ($2k | 4 bounties)       │💰 11 Bounties│
│                      │                                         │🏛️ 5 Ecosystems│
│                      │                                         │🤝 12 Training│
│ Data Storage         │ target_issue.json / target_repo.json /  │Scanned: 847│
│                      │ target.json                             │         │
└────────────────────────────────────────────────────────────────────────┘
│ Strategic Intelligence Stream                                           │
│ 06:01:15 │ ✅ [TIER-1 BOUNTY] [VERIFIED]: org/repo#42 → $500         │
│ 06:01:17 │ ✅ [TIER-2 ECOSYSTEM]: org/eco#ecosystem → unknown        │
│ 06:01:19 │ 🤝 [TIER-3 FRIENDLY] score=9.0/9.0: org/repo (Welcoming)  │
│ 06:01:21 │ Gatekept (no bounty, low friendliness 5.0/9.0): ...       │
└────────────────────────────────────────────────────────────────────────┘
```

> **USD telemetry** (`✅ Verified` and `⚠️ Potential`) counts **only** from `target_issue.json` and `target_repo.json`. The `target.json` Training Ground sink is deliberately excluded from financial calculations.

---

### 🔄 Daemon & Run Modes

| Mode | Command | Behavior |
|------|---------|----------|
| **Single scan** | `python main.py` | Runs until `min_qualified_repos` found, then exits |
| **Daemon** | `python main.py --daemon` | Continuous: `scan → sleep → scan → ...` |
| **Continuous** | `python main.py --continuous` | No stop condition; iterates forever in one scan |
| **Dry run** | `python main.py --dry-run` | Full pipeline including AI; does NOT write files |
| **TUI** | `python start.py` | Daemon wrapped in Rich live dashboard |

---

## Quick Start

### 1. Clone and install

```bash
git clone https://github.com/your-username/scan-git-repo.git
cd scan-git-repo
python -m venv .venv

# Windows
.venv\Scripts\activate
# macOS/Linux
source .venv/bin/activate

pip install -r requirements.txt
pip install rich        # Required for start.py TUI dashboard
```

### 2. Configure

```bash
cp .env.example .env
```

Edit `.env`:
```env
# Required
GITHUB_TOKEN=ghp_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
MINIMAX_API_KEY=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
TARGET_LANGUAGES="Python,JavaScript,Rust"

# Paid sink filenames (optional)
SCAN_OUTPUT_DIR=./data/results
TARGET_ISSUE_FILE=target_issue.json
TARGET_REPO_FILE=target_repo.json
TARGET_FRIENDLY_FILE=target.json

# Training Ground threshold (optional — default 7.0, raise for stricter curation)
MIN_FRIENDLY_SCORE=9.0

# Scanner tuning (optional)
STAR_RANGE_MIN=500
STAR_RANGE_MAX=20000
MIN_QUALIFIED_REPOS=20
DAEMON_SLEEP_MINUTES=15
```

### 3. Run

```bash
# One-shot scan
python main.py

# Daemon (runs forever)
python main.py --daemon --daemon-sleep 20

# Live TUI dashboard
python start.py

# Dry run (no files written)
python main.py --dry-run --verbose

# Custom friendliness threshold
python main.py --min-friendly-score 8.5

# Custom parameters
python main.py \
  --languages "Go,Rust,TypeScript" \
  --stars-min 500 --stars-max 15000 \
  --min-qualified 30 --verbose
```

---

## Environment Variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `GITHUB_TOKEN` | ✅ | — | GitHub PAT (`public_repo` scope) |
| `MINIMAX_API_KEY` | ✅ | — | MiniMax API key |
| `TARGET_LANGUAGES` | ✅ | — | `"Python,JavaScript,Rust,Go,Solidity"` (order = rotation sequence) |
| `SCAN_OUTPUT_DIR` | ➖ | `.` | Output directory for all generated files |
| `TARGET_ISSUE_FILE` | ➖ | `target_issue.json` | Tier 1: Paid issue sink filename |
| `TARGET_REPO_FILE` | ➖ | `target_repo.json` | Tier 2: Paid ecosystem sink filename |
| `TARGET_FRIENDLY_FILE` | ➖ | `target.json` | Tier 3: Training Ground sink filename |
| `MIN_FRIENDLY_SCORE` | ➖ | `7.0` | Friendliness threshold (1–10) for unpaid repos to qualify |
| `STAR_RANGE_MIN` | ➖ | `50` | Lower bound of the star bucket grid |
| `STAR_RANGE_MAX` | ➖ | `5000` | Upper bound of the star bucket grid |
| `MIN_QUALIFIED_REPOS` | ➖ | `10` | Stop after N qualified targets (paid + training combined) |
| `AI_BATCH_SIZE` | ➖ | `10` | Parallel AI batch size |
| `AI_MAX_TOKENS` | ➖ | `45000` | Max tokens per MiniMax request (range: 5000-100000) |
| `DAEMON_MODE` | ➖ | `false` | `"true"` to run as daemon |
| `DAEMON_SLEEP_MINUTES` | ➖ | `15` | Minutes between daemon cycles |
| `CONTINUOUS_MODE` | ➖ | `false` | `"true"` to run iterations forever without stopping |

---

## CLI Reference

```
python main.py [OPTIONS]

Options:
  --languages TEXT              Target languages (overrides TARGET_LANGUAGES)
  --stars-min INT               Minimum repo stars
  --stars-max INT               Maximum repo stars
  --min-qualified INT           Target number of qualified targets to find
  --max-issues INT              Max issues to process per iteration
  --ai-batch-size INT           Issues per AI verification batch
  --ai-max-tokens INT           Max tokens per AI batch (default: 45000)
  --max-search-pages INT        GitHub search pages per language per iteration
  --output-dir TEXT             Output directory for generated files
  --target-issue-file TEXT      Filename for paid issue sink (default: target_issue.json)
  --target-repo-file TEXT       Filename for paid ecosystem sink (default: target_repo.json)
  --target-friendly-file TEXT   Filename for training ground sink (default: target.json)
  --min-friendly-score FLOAT    Friendliness threshold for unpaid repos (default: 7.0)
  --daemon                      Run in infinite daemon loop
  --daemon-sleep INT            Sleep minutes between daemon cycles
  --dry-run                     Full pipeline but skip all file writes
  --continuous                  No stop condition; run iterations forever
  --verbose, -v                 Debug-level logging
  -h, --help                    Show this message and exit
```

---

## Project Structure

```
scan-git-repo/
├── main.py              # CLI entrypoint + daemon dispatcher
├── start.py             # Rich TUI dashboard (triple-sink aggregation, paid-only USD)
├── scanner.py           # 5-phase Zero-Trust pipeline, tiered gatekeeper, triple-sink I/O
├── github_client.py     # GitHub GraphQL client (3 queries, FUNDING.yml, bot detection)
├── minimax_analyzer.py  # AI verifier (MICRO + MACRO dual-persona prompts, batch API)
├── models.py            # Pydantic schemas, Zero-Trust constants, authority/verification logic
├── requirements.txt     # httpx, pydantic, python-dotenv
├── .env                 # Local environment configuration (gitignored)
├── .env.example         # Template for environment configuration
├── target_issue.json    # [generated] Tier 1: Verified bounty issues
├── target_repo.json     # [generated] Tier 2: Funded ecosystem repos
├── target.json          # [generated] Tier 3: Training Ground (friendly, unpaid repos)
├── .scan_state.json     # [generated] Round-robin shard cursor (lang_index + star bounds)
└── scanned_history.json # [generated] Amnesia cure, sink priority, HOT TARGET state
```

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│               Triple-Sink Hybrid Discovery Pipeline                  │
│                                                                      │
│  [GitHub API] ──→ [github_client.py]                                │
│                    ├── search_issues(lang, starsN..M)  → IssueData[]│
│                    ├── search_macro(lang, starsN..M)   → MacroData[]│
│                    └── fetch_issue_context()  →  bot_confirmed flag │
│                                │                                     │
│                         [scanner.py]                                 │
│                    ├── SearchSpaceSharder (round-robin lang+stars)  │
│                    ├── Phase 2: Hard Filters                        │
│                    ├── Phase 3: Authority Gate                      │
│                    ├── AIPendingQueue (AI_MAX_TOKENS cross-lang buffer) │
│                    ├── Phase 4: AI Verification ──→ [minimax_analyzer.py]│
│                    │           └── SYSTEM_PROMPT (unified, OpenAI-compatible JSON)│
│                    └── Phase 5: Tiered Gatekeeper                   │
│                         ├── TIER 1 (paid issue)  → target_issue.json│
│                         ├── TIER 2 (paid eco)    → target_repo.json │
│                         └── TIER 3 (score≥MIN)   → target.json      │
│                                │                                     │
│                    ┌───────────┴──────────┐                         │
│                    ▼              ▼         ▼                        │
│          target_issue.json  target_repo.json  target.json           │
│          (💰 Bounties)       (🏛️ Ecosystems)   (🤝 Training Grounds)│
└─────────────────────────────────────────────────────────────────────┘
             │
    [start.py / main.py]
    ✅ Verified USD + ⚠️ Potential USD  ← paid sinks only
    🤝 Training count (score ≥ MIN_FRIENDLY_SCORE)
    Sharding Matrix · Sink Targets · Live Log Stream
```

---

### `handoff_manifest.json` (Phase G / Downstream Agent Contract)
JSON array of actionable and confirmed program targets structured for autonomous agent execution:
```json
[
  {
    "schema_version": "2.0",
    "target_id": "github:issue:I_123",
    "repo": "https://github.com/org/repo",
    "issue_url": "https://github.com/org/repo/issues/42",
    "amount": "$500",
    "opportunity_type": "paid_issue",
    "evidence": "Offering $500 bounty for this issue",
    "claimability": "claimable",
    "freshness": "fresh",
    "recommended_next_action": "analyze_repository",
    "actionability_kind": "actionable_task",
    "program_active": true,
    "external_eligible": true,
    "current_entry_point": "https://github.com/org/repo/issues/42"
  }
]
```
- **Actionability Partitioning**: Distinguishes `actionable_task` (ready to claim and solve) from `confirmed_program` (bounty programs and developer grants requiring policy review).
- **Multi-Cycle Eviction**: When a rescan detects that an issue has been closed or claimed, it is immediately pruned from `handoff_manifest.json`.
- **Honest Empty State**: If no opportunities currently qualify, `handoff_manifest.json` writes `[]`, ensuring downstream consumers never execute against stale or phantom opportunities.

### `target_repo.json`
JSON array of comprehensive target entries containing per-track history, aggregate legitimacy scores, and verified evidence spans across all money tracks (`paid_issue`, `security`, `grant`, `paid_repo`).

### `scanned_history.json`
Enriched deduplication ledger tracking scanned targets, updated timestamps, and outcome history to avoid redundant processing.

### `.scan_state.json`
Persistent cursor for discovery coverage shards and search space bounds, ensuring clean resume after restarts.

---

## Operational Guide & Crash Recovery

### Running the Radar
```bash
# 1. Single execution run (discovery + deterministic qualification)
python main.py --languages Python,TypeScript --stars-min 50 --stars-max 50000

# 2. Continuous autonomous daemon mode
python main.py --daemon --daemon-sleep 15

# 3. Dry-run mode (verifies filters and evaluation without disk writes)
python main.py --dry-run
```

### Crash Recovery and Safe State
- **Atomic File Writes**: Sinks and handoff manifests are written to temporary files and renamed atomically with `os.replace` and `os.fsync`. If interrupted midway, existing files are preserved intact.
- **Fail-Closed Gate**: If any API error, token exhaustion, or unparseable payload occurs, the item fails closed and is marked `SUSPECTED` or `NONE`. It is never falsely promoted to qualified.
- **Rescan Safety**: When restarting, the scanner resumes from `.scan_state.json` and updates `scanned_history.json`.

---

## Requirements

- **Python 3.11+**
- `httpx >= 0.27` — Async/sync HTTP client with retry and rate-limit handling
- `pydantic >= 2.0` — Type validation and model serialization
- `python-dotenv >= 1.0` — `.env` configuration loader
- `rich` — Terminal dashboard (optional)

---

## License

MIT — See [LICENSE](LICENSE) for details.
