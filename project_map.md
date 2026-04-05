# Bounty Hunter Radar — Project Map

> **Version:** 4.2 (Triple-Sink · Reputation Farming Pipeline · Dragnet Search · Token Fleet · Adaptive Sharding)
> **Last Updated:** April 2026
> **Architecture:** 5-module Python pipeline · Round-robin multi-language adaptive sharding · Language-agnostic 20K-token batch engine · Triple-sink output · 5-phase Zero-Trust verification · Dual-mode AI (Mercenary + Reputation Farming) · Multi-token fleet rotation

---

## Table of Contents
1. [Module Overview](#1-module-overview)
2. [Complete Feature Workflow](#2-complete-feature-workflow)
3. [Data Flow Diagram](#3-data-flow-diagram)
4. [Module-by-Module Processing Logic](#4-module-by-module-processing-logic)
5. [Function Interaction Map](#5-function-interaction-map)
6. [Data Models Reference](#6-data-models-reference)
7. [GraphQL Query Inventory](#7-graphql-query-inventory)
8. [Configuration Reference](#8-configuration-reference)
9. [Persistence & File I/O](#9-persistence--file-io)
10. [Error Handling Hierarchy](#10-error-handling-hierarchy)

---

## 1. Module Overview

| File | Role | Key Responsibilities |
|------|------|----------------------|
| `models.py` | **Schema + Business Rules** | All Pydantic models, Zero-Trust constants (bots, regex, associations), hard filters, authority gate, verification status, friendliness fields |
| `github_client.py` | **API Layer** | Multi-token fleet manager; GitHub GraphQL client: issue search, macro ecosystem search, **dragnet friendly repo search** (new), context fetch with bot detection; RAW COUNT diagnostic logging |
| `minimax_analyzer.py` | **AI Layer** | MiniMax-M2.7 dual-persona verifier: MICRO bounty validation + MACRO ecosystem audit, ROI scoring, imperative/narrative distinction, **Reputation Farming** friendliness audit (score ≥ 6.0) |
| `scanner.py` | **Orchestration Layer** | 5-phase Zero-Trust pipeline, **tri-search** (issue + macro + friendly), tiered gatekeeper (3 tiers), adaptive sharding (50/500-star steps), sink initialization on startup, amnesia cure priority guard, atomic triple-sink I/O |
| `main.py` | **CLI Entrypoint** | Argument parsing, config building, daemon/single-run dispatch |
| `start.py` | **TUI Dashboard** | Rich terminal dashboard: multi-token fleet gauges, paid-only USD telemetry, triple-sink live counts, session-delta scanned counter, dynamic score threshold display |

---

## 2. Complete Feature Workflow

### 2.1 Adaptive Multi-Language Round-Robin Sharding

The `SearchSpaceSharder` iterates through **all languages before advancing star tiers**. Step sizes adapt based on the **star ceiling** of the shard being entered:

```
_step_for_tier(star_max):
  star_max >= 2000  →  500-star steps   (sparse high-star zone, prevents Search Desert)
  star_max <  2000  →   50-star steps   (dense medium/low-star zone)

Language Rotation Axis:
  Tier: ★4500..★5000  (500-star step at star_max >= 2000)
    → [Python]      → commit_and_advance()
    → [Rust]        → commit_and_advance()
    → [Go]          → commit_and_advance()
    → [Solidity]    → commit_and_advance()  ← lang wraps → advance star tier
  Tier: ★4000..★4499
    → [Python]      ...

State persisted to .scan_state.json:
  { "current_lang_index": 2, "current_star_max": 4500, "current_star_min": 4000 }
```

**Sub-Shard Mode:** If a bucket returns ≥ 1000 nodes, it's auto-divided into 10-star sub-shards to eliminate GitHub's 1000-result blind spot.

**Migration:** Old `.scan_state.json` keys (`current_lang_idx`, `current_star_high`, `current_step`) are automatically translated to the new schema on first load.

### 2.2 Triple-Sink Zero-Trust Pipeline (Tri-Search)

```
Entry Points
├── main.py     → python main.py [--daemon] [--continuous] [--dry-run]
└── start.py    → python start.py  (Rich TUI wrapping daemon)
         │
         ▼
   Scanner.__init__()
   ├── _load_scanned_history()
   ├── _migrate_legacy_target_json()
   └── Sink Initialization: verify all 3 sinks can be written; create empty "[\n]" if missing
         │
   Scanner.run_scan()
         │
   ┌─────┴────────────────────────────────────────────────────────────────┐
   │         ITERATION LOOP (≤10 or ∞ in continuous mode)                 │
   │                                                                        │
   │  sharder.get_current_shard()  → (lang, star_min, star_max)          │
   │  Fixed 2-year date window (date_start → date_end)                   │
   │                                                                        │
   │  ═══════════════════════════════════════════════════════════════════  │
   │  PHASE 1: TRI-SEARCH ──────────────────────────────────────────────  │
   │  ├── GitHubClient.search_issues(lang, star_min, star_max, ...)       │
   │  │     Query: "/bounty $" is:issue is:open no:assignee               │
   │  │            language:X stars:N..M updated:DATE..DATE               │
   │  │     → List[IssueData], total_found (RAW COUNT logged)             │
   │  ├── GitHubClient.search_macro_ecosystems(lang, star_min, star_max)  │
   │  │     Query: grant OR bounty OR funding OR "ecosystem fund"         │
   │  │            in:readme,description language:X stars:N..M            │
   │  │     Fetches: README.md, README.rst, .github/FUNDING.yml inline    │
   │  │     → List[MacroTargetData] (RAW COUNT logged)                    │
   │  └── GitHubClient.search_friendly_repos(lang, star_min, star_max)   │
   │        Query: is:public archived:false language:X stars:N..M         │
   │        (Dragnet — ALL active repos in shard passed to AI filter)     │
   │        → List[MacroTargetData] (RAW COUNT logged)                    │
   │                                                                        │
   │  sharder.commit_and_advance(total_found)                             │
   │    → advance lang_index; wrap → drop star tier (adaptive step)      │
   │                                                                        │
   │  DEDUPLICATION + AMNESIA CURE (with SINK PRIORITY GUARD) ─────────   │
   │  ├── Skip URLs already in seen_urls (session-level set)              │
   │  └── Skip URLs in scanned_history unless updated_at advanced         │
   │        (HOT TARGET BYPASS: re-process if updated_at is newer)        │
   │        (PRIORITY GUARD: issue > repo > friendly — no downgrades)     │
   │                                                                        │
   │  ═══════════════════════════════════════════════════════════════════  │
   │  PHASE 2: STRUCTURAL HARD FILTERS (no API calls) ─────────────────   │
   │  ├── IssueData.passes_hard_filters()                                  │
   │  │     state == "OPEN" AND assignees_count == 0                      │
   │  │     AND linked_pr_count == 0                                      │
   │  └── MacroTargetData.passes_hard_filters()                           │
   │        repo_value_score >= 2 AND merge_rate >= 0.15                  │
   │    All rejections logged at INFO: "Dropped: <reason>"                │
   │                                                                        │
   │  ═══════════════════════════════════════════════════════════════════  │
   │  PHASE 3: CONTEXT FETCH + AUTHORITY GATE ──────────────────────────  │
   │  ThreadPoolExecutor (min(20, len(filtered_targets)) workers)         │
   │  │                                                                    │
   │  ├── MacroTargetData → passes directly (README already fetched)      │
   │  │                                                                    │
   │  └── IssueData → GitHubClient.fetch_issue_context(issue)            │
   │        ┌──── AUTHORITY GATE (Zero-Trust Phase 1) ────────────────┐   │
   │        │ IssueData.passes_authority_filters()                      │   │
   │        │  · Scans body + all comments for BOUNTY_COMMAND_REGEX    │   │
   │        │  · Requires at least one command from AUTHORITY or BOT   │   │
   │        │  · NARRATIVE-only issues → REJECT                        │   │
   │        │  · CONTRIBUTOR/NONE command with no bot confirm → REJECT  │   │
   │        │  · Rejected: _force_unpaid=True → still AI-analyzed for  │   │
   │        │    friendliness_score (may land in target_friendly.json)  │   │
   │        └────────────────────────────────────────────────────────── ┘  │
   │                                                                        │
   │  ═══════════════════════════════════════════════════════════════════  │
   │  PHASE 4: LANGUAGE-AGNOSTIC TOKEN BATCHING + AI (DUAL-PURPOSE) ───  │
   │  Survivors appended to _ai_pending_queue (instance-level)            │
   │  _ai_pending_tokens accumulates across iterations and languages       │
   │                                                                        │
   │  Flush conditions (checked each iteration):                           │
   │    1. _ai_pending_tokens >= ai_max_tokens  → flush (force=False)    │
   │    2. Warm-up period (<30 min since start) AND queue has ≥1 item    │
   │       → flush immediately (force=True)                               │
   │    3. ≥120s since last flush AND queue has ≥1 item                  │
   │       → periodic flush (force=True)                                  │
   │  finally: _flush_ai_queue(force=True) ← drains remaining on exit    │
   │                                                                        │
   │  MiniMaxAnalyzer.analyze_batch(batch):                               │
   │  ├── Issues  → SYSTEM_PROMPT_MICRO (Command vs Narrative, ROI,      │
   │  │             + Reputation Farming friendliness_score + ai_policy)  │
   │  └── Macros  → SYSTEM_PROMPT_MACRO (Proof of Payment, 6-month,      │
   │                + Reputation Farming friendliness_score + ai_policy)  │
   │  → List[MiniMaxVerdict]  (always includes friendliness fields)       │
   │                                                                        │
   │  ═══════════════════════════════════════════════════════════════════  │
   │  PHASE 5: TIERED GATEKEEPER + TRIPLE-SINK DISPATCH ────────────────  │
   │                                                                        │
   │  TIER 1 — PAID ISSUES (target_issue.json)                            │
   │    Condition: verdict.is_paid_bounty == True AND isinstance(IssueCtx)│
   │    Gate: NONE — money justifies difficulty; friendliness ignored      │
   │    Diamond detection: repo_url in known_repos → entry.diamond=True   │
   │    verification_status: determine_verification_status()              │
   │    → _record_scanned_target(sink="issue")                            │
   │    → entry.entry_type = "issue"                                       │
   │                                                                        │
   │  TIER 2 — PAID ECOSYSTEMS (target_repo.json)                         │
   │    Condition: verdict.is_paid_bounty == True AND isinstance(Macro)   │
   │    Gate: NONE — grant existence is sufficient; friendliness ignored   │
   │    verification_status: VERIFIED if has_funding_yml AND is_funded    │
   │    → _record_scanned_target(sink="repo")                             │
   │    → entry.entry_type = "repo"                                        │
   │                                                                        │
   │  TIER 3 — REPUTATION FARMING / TRAINING (target_friendly.json)      │
   │    Condition: verdict.is_paid_bounty == False                         │
   │    Gate: STRICT — verdict.friendliness_score >= min_friendly_score   │
   │      (default: 6.0 — "maintainer is chill, easy PRs accepted")       │
   │    If score < threshold → stats["gatekept"] += 1 → continue          │
   │    verification_status: "FRIENDLY"                                    │
   │    → _record_scanned_target(sink="friendly")                         │
   │    → entry.entry_type = "friendly"                                    │
   │                                                                        │
   │  ALL tiers: _safe_write_triple_sinks()                                │
   │    → _atomic_merge_sink(resolved_issue_path, issues)                  │
   │    → _atomic_merge_sink(resolved_repo_path, repos)                    │
   │    → _atomic_merge_sink(resolved_friendly_path, friendlies)           │
   └─────────────────────────────────────────────────────────────────────── ┘
         │
         ▼
   ScanResult returned → qualified[], stats{}
```

### 2.3 HOT TARGET Lifecycle

```
First scan:
  scanned_history[url] = { amount: "$100", updated_at: "2025-03-01", verified: false, sink: "issue" }

Second scan (issue updated):
  item.updated_at = "2025-04-01" > history["updated_at"] = "2025-03-01"
  → Amnesia cure bypassed → re-analyzed with old_amount = "$100"
  → AI detects new amount = "$500"
  → logger.WARNING "🚨 HOT TARGET ALERT: ... changed from $100 to $500!"
  → history[url]["amount"] updated to "$500"

Priority Guard (downgrade prevention):
  URL was recorded as sink="issue" (priority 3)
  Later scan yields verdict.is_paid_bounty = false, friendliness_score = 9
  → _record_scanned_target(url, sink="friendly")
  → SINK_PRIORITY["friendly"]=1 < SINK_PRIORITY["issue"]=3
  → logger.DEBUG "Amnesia guard: skipping sink downgrade for url (issue → friendly)"
  → Record DISCARDED — paid entry preserved in target_issue.json

Bounty cancellation:
  prev_amount = "$500", new amount = "unknown"
  → logger.WARNING "⚠️ BOUNTY CANCELLATION SUSPECTED: url dropped $500 → unknown"
```

---

## 3. Data Flow Diagram

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                              EXTERNAL APIs                                    │
│  ┌─────────────────────────────────┐   ┌──────────────────────────────────┐  │
│  │  GitHub GraphQL API             │   │  MiniMax Chat Completions API    │  │
│  │  api.github.com/graphql         │   │  api.minimax.io/v1/chat/         │  │
│  │  Auth: Bearer GITHUB_TOKEN[s]   │   │  Auth: Bearer MINIMAX_API_KEY    │  │
│  │  Fleet: up to N tokens rotating │   │  Model: MiniMax-M2.7             │  │
│  │  3 GraphQL query types          │   │  Reputation Farming scoring      │  │
│  └─────────────────────────────────┘   └──────────────────────────────────┘  │
└──────────────────────────────────────────────────────────────────────────────┘
           │                                          │
  ┌────────┴────────┐                      ┌──────────┴──────────┐
  │  github_client  │                      │  minimax_analyzer   │
  │                 │                      │                     │
  │ search_issues() │ → IssueData[]        │ analyze_batch()     │
  │ search_macro()  │ → MacroTargetData[]  │ _parse_batch_verdicts│
  │ search_friendly()│→ MacroTargetData[]  │ _call_api(retry)    │
  │ fetch_context() │ → IssueContext       │ (MICRO+MACRO+RepFarm│
  │ TokenFleetMgr   │                      │  friendliness ≥ 6.0)│
  └────────┬────────┘                      └──────────┬──────────┘
           │                                          │
           └──────────────────┬───────────────────────┘
                              │
                     ┌────────┴────────┐
                     │   scanner.py    │
                     │  5-phase loop   │
                     │  authority gate │
                     │  tiered gkeeper │
                     │  priority guard │
                     └────────┬────────┘
                              │
              ┌───────────────┼────────────────────┐
              │               │                    │
       ┌──────┴──┐    ┌───────┴──┐    ┌────────────┴──┐
       │target   │    │target    │    │target         │
       │_issue   │    │_repo     │    │_friendly      │
       │.json    │    │.json     │    │.json          │
       │(💰 Paid)│    │(🏛️ Eco) │    │(🤝 Rep Farm)  │
       └─────────┘    └──────────┘    └───────────────┘
                              │
                     ┌────────┴────────┐
                     │scanned_history  │
                     │.json            │
                     │(sink priority + │
                     │ HOT TARGET +    │
                     │ cancellation)   │
                     └─────────────────┘
```

---

## 4. Module-by-Module Processing Logic

### 4.1 `models.py` — Schema, Business Rules, Zero-Trust Constants

#### Module-Level Constants

| Constant | Type | Value / Purpose |
|----------|------|-----------------|
| `KNOWN_BOUNTY_BOTS` | `frozenset[str]` | 14 recognized bots: `algora-io[bot]`, `polar-sh[bot]`, `opencollective-bot[bot]`, `bountysource[bot]`, `gitcoin-bot[bot]`, `drip-bot[bot]`, `drife-bot`, `gitcoin-passport`, `scaffold-eth-bot` and `[bot]` aliases |
| `AUTHORITY_ASSOCIATIONS` | `frozenset[str]` | `{"OWNER", "MEMBER", "COLLABORATOR"}` — who can post binding commands |
| `BOUNTY_COMMAND_REGEX` | `re.Pattern` | Matches `/bounty $N`, `/polar pledge`, `/algora bounty $N` (IGNORECASE, MULTILINE) |
| `VERIFICATION_VERIFIED` | `str` | `"VERIFIED"` |
| `VERIFICATION_UNVERIFIED` | `str` | `"UNVERIFIED"` |
| `VERIFICATION_SUSPECTED` | `str` | `"SUSPECTED"` |

> **`ScanConfig`** — Triple-Sink Configuration
- Built via `ScanConfig.from_env(**cli_overrides)` — merges `.env` + CLI overrides
- **`target_issue_file`**: Tier 1 paid issue sink (default: `target_issue.json`, `TARGET_ISSUE_FILE` env)
- **`target_repo_file`**: Tier 2 paid ecosystem sink (default: `target_repo.json`, `TARGET_REPO_FILE` env)
- **`target_friendly_file`**: Tier 3 reputation farming sink (default: `target_friendly.json`, `TARGET_FRIENDLY_FILE` env)
- **`min_friendly_score`**: float 1.0–10.0, threshold for Tier 3 gate (**default: `6.0`**, `MIN_FRIENDLY_SCORE` env)
- **`ai_max_tokens`**: default `20000` (range 5000–100000), `AI_MAX_TOKENS` env
- **`resolved_issue_path`** (property): `output_dir / target_issue_file`
- **`resolved_repo_path`** (property): `output_dir / target_repo_file`
- **`resolved_friendly_path`** (property): `output_dir / target_friendly_file`

#### `IssueData` — Friendliness Fields
- `friendliness_score: int = 0` — populated from AI verdict
- `ai_policy: str = "Unknown"` — `Welcoming | Neutral | Restrictive`
- `contributor_readiness: str = "Unknown"` — contextual note

#### `MacroTargetData` — Friendliness Fields
- `friendliness_score: int = 0`
- `ai_policy: str = "Unknown"`
- `contributor_readiness: str = "Unknown"`
- `passes_hard_filters()`: `repo_value_score >= 2 AND merge_rate >= 0.15`
  - *(Note: threshold was lowered from 4 to 2 to allow more repos through to AI)*

#### `MiniMaxVerdict` — Extended
| Field | Type | Notes |
|-------|------|-------|
| `target_url` | `str` | Exact URL from TARGET_ID |
| `is_paid_bounty` | `bool` | Core paid/unpaid gate |
| `bounty_amount` | `str` | Amount or pool estimate |
| `issue_difficulty` | `int` | 1–10 |
| `issue_info` | `str` | 2–3 sentence summary |
| `reasoning` | `str` | Evidence citation |
| `priority_score` | `str` | ROI category |
| `roi_summary` | `str` | Full ROI analysis + "Strict but Paid" note if applicable |
| `friendliness_score` | `int` | **Always populated**, 1–10 |
| `ai_policy` | `str` | **Always populated**: Welcoming / Neutral / Restrictive |

#### `TargetEntry` — Final output schema (all three sinks)
| Field | Type | Notes |
|-------|------|-------|
| `entry_type` | `str` | `"issue"` \| `"repo"` \| `"friendly"` |
| `issue_url` | `str` | Issue URL; macro: `{repo_url}#ecosystem` |
| `repo_url` | `str` | Parent repository URL |
| `language` | `str` | Primary language |
| `stars` | `int` | Star count at scan time |
| `bounty_amount` | `str` | Amount, pool estimate, or `"unknown"` for training |
| `repo_fund_status` | `str` | Platform funding status string |
| `priority_score` | `str` | AI-assigned ROI category |
| `roi_summary` | `str` | Full ROI analysis text |
| `issue_difficulty` | `int` | Complexity 1–10 |
| `issue_info` | `str` | Technical description |
| `friendliness_score` | `int` | AI-assigned 1–10 (always present) |
| `ai_policy` | `str` | Welcoming / Neutral / Restrictive (always present) |
| `diamond_target` | `bool` | True if repo already in target_repo.json (cross-sink signal) |
| `verification_status` | `str` | `VERIFIED` \| `UNVERIFIED` \| `SUSPECTED` \| `FRIENDLY` |
| `scanned_at` | `str` | UTC ISO-8601 timestamp |

---

### 4.2 `github_client.py` — Multi-Token Fleet API Client

#### `TokenFleetManager` — Multi-Token Rotation
New class managing a fleet of N GitHub tokens:
- `get_token()` — Returns active token; auto-rotates if `remaining < 25%`
- `_rotate_to_next_healthy()` — Finds the next token above 25% threshold
- `get_all_token_gauges()` — Returns compact `"T1:→85% T2: 100% T3:⚠️EX"` string for TUI
- `get_active_token_suffix()` — Returns last 4 chars of active token for display
- Fleet-wide pause if ALL tokens exhausted (waits until earliest reset)

**Class constants:** `MAX_RETRIES = 7`, `BASE_BACKOFF_S = 2.0`, `MAX_BACKOFF_S = 180.0`, `PAGE_SIZE = 20`, `RATE_LIMIT_PAUSE_THRESHOLD = 0.25`

**Humanization delays:** `HUMAN_DELAY_MIN_S = 5.0`, `HUMAN_DELAY_MAX_S = 10.0` (search), `3.0–7.0s` (context fetch)

#### `search_issues()` — Bounty Issue Search
```
Query: "/bounty $" is:issue is:open no:assignee language:X stars:N..M updated:DATE..DATE
Logs: "RAW COUNT: N matching issues available on GitHub for this shard."
Logs: "RAW COUNT: Issue search complete. Fetched N issues across X."
Returns: (List[IssueData], total_count)
```

#### `search_macro_ecosystems()` — Grant/Fund Ecosystem Search
```
Query: grant OR bounty OR funding OR "ecosystem fund" in:readme,description language:X stars:N..M updated:DATE..DATE
Fetches: README.md, README.rst, .github/FUNDING.yml inline in GraphQL
Logs: "RAW COUNT: Macro search complete. Fetched N ecosystems across X."
Returns: List[MacroTargetData]
```

#### `search_friendly_repos()` — Reputation Farming Dragnet (NEW)
```
Query: is:public archived:false language:X stars:N..M updated:DATE..DATE
Strategy: Dragnet — pulls ALL active repos in the shard, no keyword filter.
          AI (Reputation Farming prompt) acts as the intelligence filter.
Reuses: SEARCH_MACRO_REPOS_QUERY GraphQL (same fields: README, FUNDING.yml, PRs)
Logs: "RAW COUNT: Friendly search complete. Fetched N ecosystems across X."
Returns: List[MacroTargetData]
```

#### `fetch_issue_context()` — Post-Search Context Enrichment
- Fetches: `issue{body, comments(first: 15), timelineItems(last: 50)}`
- Bot detection: scans comments for `is_known_bot AND has_bounty_command`
- Linked PR detection: `CrossReferencedEvent`, `ConnectedEvent`
- Freshness sync: uses live `updatedAt` if newer than search index
- Humanized delay applied after each fetch

#### Rate Limiting & Retry
- `_proactive_rate_limit_pause()`: Pauses if `remaining < 25% of total`
- `_execute_graphql()`: Up to 7 retries — HTTP 429/403, 500/502/503, timeout, connection errors
- Per-token state tracked via `TokenStatus`; fleet state updated after every response

---

### 4.3 `minimax_analyzer.py` — Zero-Trust AI Strategist (Reputation Farming Mode)

#### Dual-Purpose Prompts: Mercenary + Reputation Farming

Both `SYSTEM_PROMPT_MICRO` and `SYSTEM_PROMPT_MACRO` enforce a **mandatory Reputation Farming Friendliness Audit**:

```
RULE 4 / RULE 3 — REPUTATION FARMING FRIENDLINESS AUDIT (MANDATORY FOR ALL TARGETS):
  friendliness_score (1-10):
    "Evaluate the repository for 'Reputation Farming' potential. Does the
     README/CONTRIBUTING indicate a non-toxic maintainer? Do they have a high
     probability of accepting simple PRs from newcomers? A score of 6.0+ means the
     maintainer is chill, easy to work with, and good for warming up a GitHub account.
     Score harshly if there are strict bureaucratic rules or toxic tones."
  ai_policy: "Welcoming" | "Neutral" | "Restrictive"

  CONTEXTUAL REASONING RULES:
  A) PAID TARGET (is_paid_bounty: true):
     Do NOT gate on friendliness. Note "Strict but Paid" in roi_summary if restrictive.
  B) UNPAID TARGET (is_paid_bounty: false):
     Flag Toxic/Restrictive projects in reasoning.
     Score < 6 = waste of time without pay (Reputation Farming threshold).
     Only welcoming repos worth targeting unpaid.
```

#### `SYSTEM_PROMPT_MICRO` — Bounty Validator (4 rules)
1. **COMMAND vs NARRATIVE** — Most critical; imperative `/bounty $N` vs narrative discussion
2. **AUTHORIZATION** — OWNER/MEMBER/COLLABORATOR or recognized bounty bot
3. **SPAM/TROLL REJECTION** — > $50,000, template text
4. **REPUTATION FARMING FRIENDLINESS AUDIT** — Mandatory, dual-mode contextual reasoning

#### `SYSTEM_PROMPT_MACRO` — Ecosystem Auditor (3 rules)
1. **PROOF OF PAYMENT** — Concrete evidence required (announced grants, explicit programs)
2. **RECENCY (6-month window)** — Undated or stale evidence → reject
3. **REPUTATION FARMING FRIENDLINESS AUDIT** — Mandatory, dual-mode contextual reasoning

#### `analyze_batch()` — Language-Agnostic Batch Dispatch
- Separates `micro_targets` (IssueContext) from `macro_targets` (MacroTargetData)
- Calls `_analyze_batch_type()` for each group with appropriate system prompt
- Returns combined `List[MiniMaxVerdict]`

#### `_analyze_batch_type()` — Binary-Split Fail-Safe
- On failure: recursively splits batch in half, retries each half independently
- Max split depth: `config.max_split_depth` (default: 3)
- At max depth: returns `_hard_reject_verdict()` for all targets in failed batch

#### `_call_minimax()` — API Call with Retry
- `max_tokens: 800` per response (compact JSON extraction)
- `temperature: 0.1` (near-deterministic)
- Rate limit guard: enforces ≥1s between API calls (class-level `_last_api_call_time`)
- HTTP 429/403 → parse `Retry-After` → sleep; default 3600s if unparseable

#### `_parse_batch_verdicts()` — Extended
- Extracts `friendliness_score`: `max(1, min(10, int(float(str(raw_friendly)))))`, fallback `0`
- Extracts `ai_policy` string (stripped)
- Both fields populated into every `MiniMaxVerdict`
- Strips markdown fences if AI wraps JSON in triple-backticks despite instructions

---

### 4.4 `scanner.py` — Zero-Trust Orchestration Pipeline

#### `SearchSpaceSharder.\_step_for_tier()` — Adaptive Scale (Updated)
```python
if star_max >= 2000:
    return 500   # Wide steps for sparse high-star territory
return 50        # Fine steps for dense low-star territory
```
*(Previous logic used 4 tiers: 50/25/15/10 — now simplified to 2 tiers for cleaner coverage)*

#### `Scanner.__init__()` — Sink Initialization (NEW)
On every startup, after legacy migration:
```python
for path in [resolved_issue_path, resolved_repo_path, resolved_friendly_path]:
    if not path.exists():
        logger.info("Initializing empty sink: %s", path.name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[\n]")
```
Guarantees all sinks are writable before the first iteration runs.

#### `run_scan()` — Phase 1: Tri-Search (Updated)
```python
candidates, total_found = self._github.search_issues(...)
macros = self._github.search_macro_ecosystems(...)
friendly = self._github.search_friendly_repos(...)    # NEW
# ...
for item in candidates + macros + friendly:            # NEW — all three combined
```

#### `run_scan()` — Rejection Diagnostic Logging (Updated)
All rejections now logged at `INFO` level (previously `DEBUG`) with "Dropped: " prefix:
- `"Dropped: Pre-context rejected [repo]: <reason>"`
- `"Dropped: Post-context rejected <url>: <reason>"`
- `"Dropped: Authority gate rejected <url>: <reason>"`

#### `run_scan()` — AI Queue Flush Logic
Three flush triggers checked per iteration:
```python
is_warmup = (time.time() - _start_time) < 1800  # 30-minute warm-up window

# Trigger 1: Token pool full
if _ai_pending_tokens >= ai_max_tokens:
    _flush_ai_queue(force=False)

# Trigger 2: Warm-up mode — flush immediately on any target
elif is_warmup and len(_ai_pending_queue) >= 1:
    _flush_ai_queue(force=True)   # "🚀 [WARM-UP]"

# Trigger 3: Periodic — flush if 120s+ since last flush
elif len(_ai_pending_queue) >= 1 and time_since_flush >= 120:
    _flush_ai_queue(force=True)   # "⏰ [PERIODIC]"
```

#### `_flush_ai_queue()` — Tiered Gatekeeper (Phase 5)
```python
# TIER 1: Paid Issue → target_issue.json
if verdict.is_paid_bounty and is_issue_ctx:
    if entry.repo_url in known_repos:
        entry.diamond_target = True   # Diamond detection
    entry.entry_type = "issue"
    _record_scanned_target(..., sink="issue")

# TIER 2: Paid Ecosystem → target_repo.json
elif verdict.is_paid_bounty and not is_issue_ctx:
    entry.entry_type = "repo"
    _record_scanned_target(..., sink="repo")

# TIER 3: Reputation Farming → target_friendly.json
elif not verdict.is_paid_bounty:
    min_score = config.min_friendly_score   # default 6.0
    if verdict.friendliness_score >= min_score:
        entry.entry_type = "friendly"
        _record_scanned_target(..., sink="friendly")
    else:
        stats["gatekept"] += 1
        _record_scanned_target(..., sink="friendly")   # still mark as seen
        continue
```

#### `_record_scanned_target()` — Sink Priority Guard
```python
SINK_PRIORITY = {"issue": 3, "repo": 2, "friendly": 1}
if SINK_PRIORITY.get(sink, 0) < SINK_PRIORITY.get(prev_sink, 0):
    logger.debug("Amnesia guard: skipping sink downgrade for %s (%s → %s)", ...)
    return  # Paid entry preserved; downgrade silently discarded
```

#### `_safe_write_triple_sinks()` — Atomic Triple Write
```python
issues   = [t.model_dump() for t in _target_results if t.entry_type == "issue"]
repos    = [t.model_dump() for t in _target_results if t.entry_type == "repo"]
friendly = [t.model_dump() for t in _target_results if t.entry_type == "friendly"]

_atomic_merge_sink(resolved_issue_path, issues)
_atomic_merge_sink(resolved_repo_path, repos)
_atomic_merge_sink(resolved_friendly_path, friendly)
```
Each sink written independently via `tempfile + os.replace`. A crash in one does not affect the others. Deduplication key: `issue_url`.

---

### 4.5 `main.py` — CLI Entrypoint

**CLI Flags:**

| Flag | Field | Default |
|------|-------|---------|
| `--tokens` | `github_tokens` | `GITHUB_TOKENS` env |
| `--languages` | `target_languages` | `TARGET_LANGUAGES` env |
| `--stars-min` | `star_range_min` | 50 |
| `--stars-max` | `star_range_max` | 5000 |
| `--min-qualified` | `min_qualified_repos` | 10 |
| `--max-issues` | `max_repos` | 20 |
| `--ai-batch-size` | `ai_batch_size` | 10 |
| `--ai-max-tokens` | `ai_max_tokens` | 20000 |
| `--max-search-pages` | `max_search_pages` | 5 |
| `--output-dir` | `output_dir` | `.` |
| `--target-issue-file` | `target_issue_file` | `target_issue.json` |
| `--target-repo-file` | `target_repo_file` | `target_repo.json` |
| `--target-friendly-file` | `target_friendly_file` | `target_friendly.json` |
| `--min-friendly-score` | `min_friendly_score` | `6.0` |
| `--daemon` | `daemon_mode` | False |
| `--daemon-sleep` | `daemon_sleep_minutes` | 15 |
| `--dry-run` | `dry_run` | False |
| `--continuous` | `continuous_mode` | False |
| `--verbose / -v` | `verbose` | False |

**`main()` dispatch:** Non-daemon runs once; daemon loops; exit codes 0/1/2/3/130.

---

### 4.6 `start.py` — Triple-Sink Rich TUI Dashboard

**Architecture:** Background `daemon_runner` thread (continuous scan loop) + `rich.live.Live` foreground renderer (4 refreshes/sec).

Config: `ScanConfig.from_env(daemon_mode=True, continuous_mode=True, daemon_sleep_minutes=5)`

#### `update_stats()` — File-polling with mtime optimization
```python
# Paid sinks
paid_data = []
paid_data.extend(json.loads(issue_file.read_bytes()))    # target_issue.json
paid_data.extend(json.loads(repo_file.read_bytes()))     # target_repo.json

# Friendly/Training sink
friendly_data = []
friendly_data.extend(json.loads(friendly_file.read_bytes()))  # target_friendly.json
```

**USD Telemetry — paid sinks ONLY (Tier 3 never contributes to USD totals):**
```python
for item in paid_data:   # ← friendly_data deliberately excluded
    usd = _parse_usd(item.get("bounty_amount", "unknown"))
    if vstatus == VERIFICATION_VERIFIED:
        verified_usd += usd
    else:
        potential_usd += usd
```

**Session-scanned delta:** On first load, baselines `initial_history_count`. Each subsequent update shows `current_len - initial_history_count` as "Scanned this session".

**Fleet state:** Reads live `current_scanner._github.fleet` for token gauges and active token suffix.

#### Dashboard Layout (7 rows)
```
┌──────── B O U N T Y   H U N T E R   R A D A R  V4.2  ·  T H E   A U T O N O M O U S   P R E D A T O R ─────┐
│ Zero-Trust Engine    │ Langs: Python, Rust... | Stars: ★500–10000 │ Runtime: 07:20:19         │
│                      │                                            │ Status: Scanning ●         │
│ Fleet Tactics        │ T1:→85% T2: 100% T3:⚠️EX T4:→78%         │ Token: ···bFZU             │
│ Sharding Matrix      │ Cursor: Python ★7051..7100                 │ Scanned this session: 0    │
│ AI Strategist        │ 🎯 MiniMax-M2.7 | Max: 20K tokens          │ Env: 20000                 │
│                      │                                            │ ✅ Verified: $0.00          │
│ Verification Matrix  │ ✅ VERIFIED: 0  ⚠️ UNVERIFIED: 0  🔍: 0  │ ⚠️ Potential: $0.00        │
│                      │ 🏛️ Ecosystems: 0  🤝 Training: 0          │                             │
│                      │               (score ≥ 6)                 │                             │
│ Sink Targets         │ No hot repos yet.                          │ 💰 0 Bounties               │
│                      │                                            │ 🏛️ 0 Ecosystems             │
│                      │                                            │ 🤝 0 Training Grounds       │
│                      │                                            │ Scanned: 0                  │
│ Data Storage         │ Dir: C:\...\data                           │ scanned_history.json        │
│                      │ target_issue.json / target_repo.json       │                             │
│                      │ / target_friendly.json                     │                             │
└────────────────────────────────────────────────────────────────────────────────────────────────┘
│ Strategic Intelligence Stream                                                                   │
│ 07:19:43 │ RAW COUNT: 0 matching issues available on GitHub for this shard.                    │
│ 07:19:44 │ RAW COUNT: Issue search complete. Fetched 0 issues across Rust.                     │
│ 07:19:45 │ GitHub friendly search query: is:public archived:false language:...                 │
│ 07:19:46 │ Dropped: Pre-context rejected [repo/name]: Merge rate too low (0.00)               │
│ 07:19:47 │ 🚀 [WARM-UP] Flushing AI queue immediately (5 targets / 18360 tokens).            │
│ 07:19:48 │ ✅ [TIER-1 BOUNTY] [VERIFIED]: org/repo#42 → $500 (Low-Hanging Fruit)             │
│ 07:19:49 │ 🤝 [TIER-3 FRIENDLY] score=7.0/6.0: org/chill-repo (Welcoming)                   │
└────────────────────────────────────────────────────────────────────────────────────────────────┘
```

**Score threshold display:** Dynamic — reads `config.min_friendly_score` and renders `(score ≥ {int(config.min_friendly_score)})`.

---

## 5. Function Interaction Map

```
main() / start.py daemon_runner()
    │
    ├─→ ScanConfig.from_env(**cli_overrides)
    │         └─→ validate_output_dir() + validate_target_languages()
    │             min_friendly_score ← float(os.getenv("MIN_FRIENDLY_SCORE", "6.0"))
    │             target_friendly_file ← "target_friendly.json"
    │             resolved_friendly_path = output_dir / target_friendly_file
    │
    └─→ Scanner(config)
              ├─→ _load_scanned_history()  [migrate old list fmt if needed]
              ├─→ _migrate_legacy_target_json()  [one-time dual-sink migration]
              ├─→ Sink Initialization  [create empty sinks if missing]
              └─→ run_scan()
                        │
                        ├─→ GitHubClient.search_issues(...)    → IssueData[], total_found
                        ├─→ GitHubClient.search_macro(...)     → MacroTargetData[]
                        ├─→ GitHubClient.search_friendly(...)  → MacroTargetData[]  [NEW]
                        ├─→ [Dedup + Amnesia Cure + Priority Guard]
                        ├─→ [passes_hard_filters() → "Dropped:" logged at INFO]
                        ├─→ ThreadPoolExecutor(max_workers=min(20, n)):
                        │     fetch_issue_context()
                        │     └─→ passes_authority_filters()
                        │           → _force_unpaid=True if rejected
                        │
                        ├─→ _ai_pending_queue.append(ctx)
                        ├─→ Flush checks (token pool / warm-up / periodic)
                        └─→ finally: _flush_ai_queue(force=True)
                                    │
                                    └─→ minimax.analyze_batch(batch)
                                          ├─→ SYSTEM_PROMPT_MICRO (+ Rep Farming)
                                          ├─→ SYSTEM_PROMPT_MACRO (+ Rep Farming)
                                          └─→ List[MiniMaxVerdict]
                                                    │
                                          ┌─────────┴──────────┐
                                          │  Tiered Gatekeeper  │
                                          ├─→ TIER 1 (paid issue) + diamond detection
                                          │    _record_scanned_target(sink="issue")
                                          │    entry.entry_type = "issue"
                                          ├─→ TIER 2 (paid ecosystem)
                                          │    _record_scanned_target(sink="repo")
                                          │    entry.entry_type = "repo"
                                          └─→ TIER 3 (score ≥ min_friendly_score)
                                               _record_scanned_target(sink="friendly")
                                               entry.entry_type = "friendly"
                                                    │
                                          _safe_write_triple_sinks()
                                          ├─→ _atomic_merge_sink(issue_path, issues)
                                          ├─→ _atomic_merge_sink(repo_path, repos)
                                          └─→ _atomic_merge_sink(friendly_path, friendlies)
```

---

## 6. Data Models Reference

```
ScanConfig
├── github_tokens: List[str] (required, comma-parsed from GITHUB_TOKENS or GITHUB_TOKEN)
├── minimax_api_key: str (required)
├── target_languages: List[str] (required, comma-parsed, ordered)
├── star_range_min/max: int (50/5000)
├── min_qualified_repos: int (10)
├── ai_batch_size: int (10)
├── ai_max_tokens: int (20000, range 5000-100000)
├── max_search_pages: int (5)
├── max_split_depth: int (3)
├── output_dir: str (resolved absolute path, auto-created)
├── target_issue_file: str (default: "target_issue.json")     ← Tier 1
├── target_repo_file: str (default: "target_repo.json")       ← Tier 2
├── target_friendly_file: str (default: "target_friendly.json")← Tier 3
├── min_friendly_score: float 1.0-10.0 (default: 6.0)        ← Tier 3 gate (Rep Farming threshold)
├── daemon_mode, dry_run, verbose, continuous_mode: bool
├── daemon_sleep_minutes: int (15)
├── resolved_issue_path → str  (property)
├── resolved_repo_path  → str  (property)
└── resolved_friendly_path → str  (property)

TokenStatus  [new in v4.2]
├── token: str
├── index: int
├── remaining: Optional[int]
├── total: int (default: 5000)
├── reset_at: Optional[str]
├── fraction_remaining → float  (property)
├── is_exhausted → bool  (< 25% remaining)  (property)
└── display_name → str  ("Token#N")  (property)

TokenFleetManager  [new in v4.2]
├── get_token() → str  (returns active token, auto-rotates)
├── update_token_state(token, remaining, total, reset_at)
├── get_fleet_summary() → str
├── get_active_token_suffix() → str  (last 4 chars)
└── get_all_token_gauges() → str  (compact TUI string)

IssueCommentData
├── author: str
├── author_association: str (OWNER|MEMBER|COLLABORATOR|CONTRIBUTOR|NONE)
├── body: str
├── created_at: Optional[str]
├── is_authority → bool  (property)
├── is_known_bot → bool  (property)
└── has_bounty_command → bool  (property)

IssueData
├── issue_number, issue_url, title, body, state: str
├── created_at, updated_at: Optional[str]
├── assignees_count, linked_pr_count: int
├── repo_url, repo_name_with_owner: str
├── language: Optional[str], stars: int
├── repo_funding: RepositoryFundingData
├── comments: List[IssueCommentData]
├── friendliness_score: int = 0
├── ai_policy: str = "Unknown"
├── contributor_readiness: str = "Unknown"
├── bot_confirmed: bool
├── passes_hard_filters() → (bool, str)
├── passes_authority_filters() → (bool, str)
└── determine_verification_status() → str

MacroTargetData
├── repo_url, repo_name_with_owner: str
├── description, readme: str
├── language: Optional[str], stars: int, updated_at: Optional[str]
├── merged_prs, closed_prs: int
├── repo_funding: RepositoryFundingData
├── friendliness_score: int = 0
├── ai_policy: str = "Unknown"
├── contributor_readiness: str = "Unknown"
├── has_funding_yml: bool
├── merge_rate → float  (property)
├── repo_value_score → int 1-10  (property, penalizes missing FUNDING.yml)
└── passes_hard_filters() → (bool, str)  [score >= 2 AND merge_rate >= 0.15]

MiniMaxVerdict
├── target_url: str
├── is_paid_bounty: bool
├── bounty_amount: str
├── issue_difficulty: int (1-10)
├── issue_info: str
├── reasoning: str
├── priority_score: str
├── roi_summary: str
├── friendliness_score: int (1-10, always populated)
└── ai_policy: str (Welcoming|Neutral|Restrictive, always populated)

TargetEntry  [written to one of three sinks by entry_type]
├── entry_type: str ("issue" → Tier 1 | "repo" → Tier 2 | "friendly" → Tier 3)
├── issue_url: str
├── repo_url: str
├── language: str, stars: int
├── bounty_amount: str ("unknown" for friendly)
├── repo_fund_status: str
├── priority_score: str
├── roi_summary: str (may contain "Strict but Paid" note)
├── issue_difficulty: int
├── issue_info: str
├── friendliness_score: int (always present)
├── ai_policy: str (always present)
├── diamond_target: bool (True if repo also in target_repo.json)
├── verification_status: str  (VERIFIED|UNVERIFIED|SUSPECTED|FRIENDLY)
└── scanned_at: str  (UTC ISO-8601)

scanned_history entry
├── amount: str
├── updated_at: str
├── verified: bool
└── sink: str ("issue"|"repo"|"friendly")   ← priority guard key
```

---

## 7. GraphQL Query Inventory

| Query | Constant | `type:` | Key Fields |
|-------|----------|---------|------------|
| Issue Search | `SEARCH_ISSUES_QUERY` | `ISSUE` | number, url, title, state, updatedAt, assignees, repository{url, stars, language} |
| Issue Context | `ISSUE_CONTEXT_QUERY` | per-repo | hasSponsorshipsEnabled, fundingLinks, issue{body, comments(15), timelineItems(last:50)} |
| Macro/Friendly Search | `SEARCH_MACRO_REPOS_QUERY` | `REPOSITORY` | url, nameWithOwner, description, stars, updatedAt, hasSponsorshipsEnabled, fundingLinks, pullRequests{MERGED, CLOSED}, readme_md, readme_rst, funding_yml |

> **Note:** `search_macro_ecosystems()` and `search_friendly_repos()` both reuse `SEARCH_MACRO_REPOS_QUERY` — they are differentiated only by their query string, not by GraphQL structure.

**Example Issue search query string:**
```
"/bounty $" is:issue is:open no:assignee language:Python stars:420..580 updated:2024-04-05..2026-04-05
```

**Example Macro search query string:**
```
grant OR bounty OR funding OR "ecosystem fund" in:readme,description language:Rust stars:2076..2100 updated:2024-04-05..2026-04-05
```

**Example Friendly (Dragnet) search query string:**
```
is:public archived:false language:Go stars:2076..2100 updated:2024-04-05..2026-04-05
```

---

## 8. Configuration Reference

### Required Environment Variables

| Variable | Description |
|----------|-------------|
| `GITHUB_TOKENS` | Comma-separated GitHub PATs (`ghp_A,ghp_B,...`) — fleet rotates when any token hits < 25% |
| `GITHUB_TOKEN` | Single token fallback (if `GITHUB_TOKENS` not set) |
| `MINIMAX_API_KEY` | MiniMax API key (model: MiniMax-M2.7) |
| `TARGET_LANGUAGES` | Comma-separated, **ordered** list: `"Python,Rust,Go,Solidity"` |

### Optional Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `SCAN_OUTPUT_DIR` | `.` (cwd) | Output directory for all generated files |
| `TARGET_ISSUE_FILE` | `target_issue.json` | **Tier 1**: Paid issue sink filename |
| `TARGET_REPO_FILE` | `target_repo.json` | **Tier 2**: Paid ecosystem sink filename |
| `TARGET_FRIENDLY_FILE` | `target_friendly.json` | **Tier 3**: Reputation Farming sink filename |
| `MIN_FRIENDLY_SCORE` | `6.0` | Minimum AI friendliness score (1–10) for Tier 3 qualification |
| `STAR_RANGE_MIN` | `50` | Lower bound of the star bucket grid |
| `STAR_RANGE_MAX` | `5000` | Upper bound of the star bucket grid |
| `MIN_QUALIFIED_REPOS` | `10` | Stop after N targets across all sinks (non-continuous mode) |
| `AI_BATCH_SIZE` | `10` | Issues per concurrent AI batch |
| `AI_MAX_TOKENS` | `20000` | Max tokens per AI batch before flush (range: 5000–100000) |
| `MAX_SPLIT_DEPTH` | `3` | Max recursive binary-split depth on AI batch failure |
| `DAEMON_MODE` | `false` | `"true"` for continuous daemon loop |
| `DAEMON_SLEEP_MINUTES` | `15` | Minutes between daemon cycles |
| `CONTINUOUS_MODE` | `false` | `"true"` to run continuously (no max iteration limit) |

---

## 9. Persistence & File I/O

### `target_issue.json` (Tier 1 — Paid Issues)
- **Format**: JSON array of `TargetEntry` dicts where `entry_type == "issue"`
- **Key field**: `issue_url`
- **Write**: Atomic `tempfile + os.replace`
- **Override**: `TARGET_ISSUE_FILE` env var or `--target-issue-file` CLI arg
- **Init**: Created as `[\n]` on startup if missing

### `target_repo.json` (Tier 2 — Paid Ecosystems)
- **Format**: JSON array of `TargetEntry` dicts where `entry_type == "repo"`
- **Key field**: `issue_url` (macro repos use `{repo_url}#ecosystem`)
- **Write**: Atomic `tempfile + os.replace`, independent of Tier 1
- **Override**: `TARGET_REPO_FILE` env var or `--target-repo-file` CLI arg
- **Init**: Created as `[\n]` on startup if missing

### `target_friendly.json` (Tier 3 — Reputation Farming)
- **Format**: JSON array of `TargetEntry` dicts where `entry_type == "friendly"`
- **Key field**: `issue_url`
- **Content**: Repos with `friendliness_score >= MIN_FRIENDLY_SCORE (6.0)`, `bounty_amount == "unknown"`
- **USD**: Deliberately excluded from all financial telemetry in `start.py`
- **Purpose**: Finding beginner-friendly repos to farm GitHub activity/reputation while waiting for paid bounties
- **Override**: `TARGET_FRIENDLY_FILE` env var or `--target-friendly-file` CLI arg
- **Init**: Created as `[\n]` on startup if missing

### Legacy migration (`target.json` as paid sink)
On first `Scanner.__init__()`, if a legacy-format `target.json` exists:
- Items with `entry_type == "issue"` or `None` → written to `target_issue.json` (if not already present)
- Items with `entry_type == "repo"` → written to `target_repo.json` (if not already present)
- Pure Tier-3 / empty files → skipped
- `target.json` renamed to `target.json.bak`

### `.scan_state.json`
- **Format**: `{ "current_lang_index": N, "current_star_max": M, "current_star_min": K, ["sub_shards": [[min,max],...]] }`
- **Write**: Atomic `tempfile + os.replace` on every `commit_and_advance()` call
- **Sub-shard key**: Present only when a bucket yielded ≥ 1000 results and is being sub-divided

### `scanned_history.json`
- **Format (v4.2)**: `{ "url": { "amount": "$X", "updated_at": "ISO", "verified": bool, "sink": "issue|repo|friendly" } }`
- **Migration**: Old list format and v2 dict format auto-migrated on first load
- **Purpose**:
  1. **Amnesia cure** — skip re-analysis of unchanged targets
  2. **HOT TARGET** — if `updated_at` advances, re-analyze (with old_amount for price comparison)
  3. **Cancellation detection** — if amount drops, log WARNING
  4. **Sink priority guard** — `sink` field prevents paid entries from being downgraded on rescan
- **Priority**: `issue (3) > repo (2) > friendly (1)` — downgrades silently discarded (logged at DEBUG)

---

## 10. Error Handling Hierarchy

```
GitHubClient
├── GitHubClientError (base)
│     └── GitHubRateLimitError
├── HTTP 429/403 → parse Retry-After / X-RateLimit-Reset / rateLimit.resetAt → sleep → retry
├── HTTP 500/502/503 → exponential backoff (BASE=2s, MAX=180s) + jitter → retry ×7
├── httpx.TimeoutException → backoff → retry
├── httpx.ConnectError → backoff → retry
└── TokenFleetManager: ALL tokens < 25% → fleet-wide pause until earliest reset

MiniMaxAnalyzer
├── MiniMaxAnalyzerError (base)
│     └── MiniMaxNullChoicesError (API returned null choices — safety filter triggered)
├── HTTP 429/403 → parse Retry-After → sleep (default: 3600s if unparseable)
├── HTTP 500/502/503 → exponential backoff (BASE=3s, MAX=90s) → retry ×4
├── _parse_batch_verdicts() outer try/except
│     ├── JSON parse failure → raise MiniMaxAnalyzerError → binary split
│     ├── friendliness_score invalid → fallback 0 (below threshold → gatekept)
│     └── markdown fence stripping on AI non-compliance
├── analyze_batch() binary-split retry: max_split_depth=3 (configurable)
│     └── At max depth: _hard_reject_verdict() for all failed targets
└── Rate limit guard: ≥1s between API calls enforced at class level

Scanner
├── ScannerError (base)
├── Phase 1 failure (iteration 1) → raise ScannerError → main.py exits 2
├── Phase 1 failure (later iteration) → break → finally: _flush_ai_queue(force=True)
├── Context fetch failure → logger.error, skip target (no crash)
├── AI batch complete failure → logger.error, continue next batch
├── _atomic_merge_sink() failure → logger.CRITICAL (only that sink affected, others continue)
├── Sink priority downgrade → logger.DEBUG, record discarded silently
└── Sink init failure → logger.CRITICAL (startup warning only, scan continues)

main.py Exit Codes
├── 0   → Success
├── 1   → Configuration validation failed (ValidationError / ValueError)
├── 2   → ScannerError on first iteration
├── 3   → Unhandled exception
└── 130 → KeyboardInterrupt
```
