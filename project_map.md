> Historical architecture map: portions below describe an older runtime.
> Use [ARCHITECTURE.md](ARCHITECTURE.md) for the current code-grounded map and
> [CURRENT_STATE.md](CURRENT_STATE.md) for evidence/status. Do not implement from
> old removed-query, single-sink, provider or filter descriptions without checking code.

# Ecosystem Due Diligence Radar — Project Map

> **Version:** 5.3 (Community Vitality PR Filter + OpenRouter Free Fleet)
> **Last Updated:** April 2026
> **Architecture:** 5-module Python pipeline · Round-robin multi-language adaptive sharding · Language-agnostic 20K-token batch engine · Single-sink output · 3-phase pipeline · MiniMax & OpenRouter Due Diligence AI Fleet · Multi-token fleet rotation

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
| `models.py` | **Schema + Business Rules** | All Pydantic models, hard filters, merge_rate guard, verification status, new ecosystem schemas |
| `github_client.py` | **API Layer** | Multi-token fleet manager; GitHub GraphQL client: macro ecosystem search only (no issue search, no friendly dragnet) |
| `minimax_analyzer.py` | **AI Layer** | MiniMax & OpenRouter Due Diligence AI Fleet: legitimacy check, activity correlation, ROI scoring |
| `scanner.py` | **Orchestration Layer** | 3-phase pipeline (search → hard filters → AI), adaptive sharding, single-sink atomic I/O |
| `main.py` | **CLI Entrypoint** | Argument parsing, config building, daemon/single-run dispatch |
| `start.py` | **TUI Dashboard** | Rich terminal dashboard: ecosystem-only metrics, single-sink live counts, session-delta scanned counter |

---

## 2. Complete Feature Workflow

### 2.1 Adaptive Multi-Language Round-Robin Sharding

The `SearchSpaceSharder` iterates through **all languages before advancing star tiers**. Step sizes adapt based on the **star ceiling** of the shard being entered:

```
_step_for_tier(star_max):
  star_max >= 5000  →  50-star steps   (sparse high-star zone)
  star_max >= 2000  →  25-star steps   (moderate density)
  star_max >= 1000  →  15-star steps   (higher density)
  star_max <  1000  →  10-star steps   (very dense low-star zone)

Language Rotation Axis:
  Tier: ★4500..★5000  (50-star step at star_max >= 5000)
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

### 2.2 Ecosystem Due Diligence Pipeline (Macro-Only, Single Sink)

```
Entry Points
├── main.py     → python main.py [--daemon] [--continuous] [--dry-run]
└── start.py    → python start.py  (Rich TUI wrapping daemon)
         │
         ▼
   Scanner.__init__()
   ├── _load_scanned_history()
   └── Sink Initialization: verify single sink can be written; create empty "[\n]" if missing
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
   │  PHASE 1: MACRO ECOSYSTEM SEARCH ONLY ───────────────────────────  │
   │  └── GitHubClient.search_macro_ecosystems(lang, star_min, star_max)   │
   │        3 keyword chunks (≤5 OR operators each — GitHub API limit):
   │          Chunk 1: grant/funding/foundation/ecosystem fund keywords
   │          Chunk 2: stipend/reward/incentivized/retroPGF/gitcoin/algora
   │          Chunk 3: opencollective/bounty/sponsor/retroPGF keywords
   │        Each chunk paginated (max_search_pages); results deduped by repo_url
   │        Fetches: README.md, README.rst, .github/FUNDING.yml,
   │                 CONTRIBUTING.md, GOVERNANCE.md, docs/GRANTS.md inline
   │        → List[MacroTargetData] (deduplicated, RAW COUNT logged)       │
   │                                                                        │
   │  sharder.commit_and_advance(total_found)                             │
   │    → advance lang_index; wrap → drop star tier (adaptive step)      │
   │                                                                        │
   │  DEDUPLICATION ─────────────────────────────────────────────────────  │
   │  ├── Skip URLs already in seen_urls (session-level set)              │
   │  └── Skip URLs in scanned_history unless updated_at advanced         │
   │                                                                        │
   │  ═══════════════════════════════════════════════════════════════════  │
   │  PHASE 2: STRUCTURAL HARD FILTERS (no API calls) ─────────────────  │
   │  └── MacroTargetData.passes_hard_filters()                           │
   │        repo_value_score >= 2 AND merge_rate >= 0.15 AND merged_prs > 100                 │
   │        SAFETY CATCH #1: Zero-division guard in merge_rate (total=0 → 0.0)│
   │    All rejections logged at INFO: "Dropped: Hard filter rejected [<repo>]: <reason>" │
   │                                                                        │
   │  ═══════════════════════════════════════════════════════════════════  │
   │  PHASE 3: TOKEN-AWARE BATCHING + AI DUE DILIGENCE ───────────────  │
   │  Survivors appended to _ai_pending_queue (instance-level)            │
   │  _ai_pending_tokens accumulates across iterations and languages     │
   │                                                                        │
   │  Flush conditions (checked each iteration):                           │
   │    1. _ai_pending_tokens >= ai_max_tokens  → flush (force=False)  │
   │    2. Warm-up period (<30 min since start) AND queue has ≥1 item    │
   │       → flush immediately (force=True)                             │
   │    3. ≥120s since last flush AND queue has ≥1 item  (SAFETY CATCH #3)│
   │       → periodic flush (force=True)                                 │
   │  finally: _flush_ai_queue(force=True) ← drains remaining on exit    │
   │                                                                        │
   │  Analyzer (MiniMax or OpenRouter).analyze_batch(batch):                               │
   │  └── All targets → Due Diligence SYSTEM_PROMPT (JSON schema)        │
   │  → List[MiniMaxVerdict]  (verification_status, funding_scale,       │
   │                             legitimacy_score, roi_summary, reasoning)  │
   │                                                                        │
   │  ═══════════════════════════════════════════════════════════════════  │
   │  PHASE 4: AI VERDICT FILTER — Gold Mine Gate + Friendliness Overrule ──
   │  _flush_ai_queue() applies dual-path gate before sink write:        │
   │    Path 1 — Gold Mine: VERIFIED AND legitimacy_score >= 6           │
   │    Path 2 — Friendly Seed: friendliness_score >= 9 (overrides low    │
   │             legitimacy; for emerging ecosystems with strong community)│
   │    Otherwise → logged as JUNK DISCARDED, never written to sink      │
   │  Result: target_repo.json stores high-confidence "gold" repos AND    │
   │          highly welcoming "friendly seed" ecosystems                 │
   │                                                                        │
   │  SINGLE-SINK WRITE: target_repo.json ──────────────────────  │
   │  All qualified targets → _create_target_entry() → TargetEntry       │
   │  → _safe_write_sink() → _atomic_write_sink()                        │
   └───────────────────────────────────────────────────────────────────────
         │
         ▼
   ScanResult returned → qualified[], stats{}
```

---

## 3. Data Flow Diagram

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                              EXTERNAL APIs                                    │
│  ┌─────────────────────────────────┐   ┌──────────────────────────────────┐  │
│  │  GitHub GraphQL API             │   │  MiniMax Chat Completions API    │  │
│  │  api.github.com/graphql         │   │  api.minimax.io/v1/chat/        │  │
│  │  Auth: Bearer GITHUB_TOKEN[s]   │   │  completions                    │  │
│  │  Fleet: up to N tokens rotating  │   │  Auth: Bearer MINIMAX_API_KEY    │  │
│  │  1 GraphQL query type          │   │  Model: MiniMax-M2.7             │  │
│  └─────────────────────────────────┘   │  JSON output via system prompt   │  │
│                                         └──────────────────────────────────┘  │
└──────────────────────────────────────────────────────────────────────────────┘
           │                                          │
  ┌────────┴────────┐                      ┌──────────┴──────────┐
  │  github_client  │                      │  minimax_analyzer   │
  │                 │                      │                     │
  │ search_macro() │ → MacroTargetData[] │ analyze_batch()     │
  │ TokenFleetMgr  │                      │ _parse_batch_verdicts│
  └────────┬────────┘                      └──────────┬──────────┘
           │                                          │
           └──────────────────┬───────────────────────┘
                              │
                     ┌────────┴────────┐
                     │   scanner.py    │
                     │  3-phase loop   │
                     │  hard filters   │
                     │  single sink    │
                     └────────┬────────┘
                              │
                     ┌────────┴────────┐
                     │target_repo │
                     │    .json        │
                     └─────────────────┘
```

---

## 4. Module-by-Module Processing Logic

### 4.1 `models.py` — Schema, Business Rules, Verification Constants

#### Module-Level Constants

| Constant | Type | Value / Purpose |
|----------|------|-----------------|
| `VERIFICATION_VERIFIED` | `str` | `"VERIFIED"` — legitimate funding confirmed |
| `VERIFICATION_UNVERIFIED` | `str` | `"UNVERIFIED"` — funding claimed but unconfirmed |
| `VERIFICATION_SUSPECTED` | `str` | `"SUSPECTED"` — sketchy or unclear |

> **`ScanConfig`** — Ecosystem-Only Configuration
- Built via `ScanConfig.from_env(**cli_overrides)` — merges `.env` + CLI overrides
- **`target_repo_file`**: Single output sink (default: `target_repo.json`, `TARGET_REPO_FILE` env)
- **`ai_max_tokens`**: default `20000` (range 5000–100000), `AI_MAX_TOKENS` env
- **`resolved_target_repo_path`** (property): `output_dir / target_repo_file`

#### `MacroTargetData`
- **`merge_rate`** (property): `merged_prs / (merged_prs + closed_prs)` — **SAFETY CATCH #1**: if total == 0, returns `0.0` (no ZeroDivisionError)
- **`repo_value_score`** (property): 1-10 score based on funding signals, merge rate, and README keywords
- **`passes_hard_filters()`**: `repo_value_score >= 2 AND merge_rate >= 0.15 AND merged_prs > 100` — dead projects filtered out

#### `MiniMaxVerdict` — v5.2 Ecosystem Schema
| Field | Type | Notes |
|-------|------|-------|
| `target_url` | `str` | Exact repository URL |
| `entry_type` | `str` | Always `"repo"` for ecosystem targets |
| `verification_status` | `str` | `VERIFIED` \| `SUSPECTED` |
| `language` | `str` | Lowercase language name |
| `funding_scale` | `str` | E.g., `"$50k Grant Pool"`, `"Monthly Stipends"`, `"unknown"` |
| `legitimacy_score` | `int` | 1-10: Based on evidence of past payouts and PR merge rates |
| `friendliness_score` | `int` | 1-10: Community welcome and openness. Overrule: score >= 9 bypasses legitimacy threshold |
| `roi_summary` | `str` | Brief analysis of effort vs. reward |
| `reasoning` | `str` | 1–3 sentences citing specific proof of payment history or active grants |

#### `TargetEntry` — Final output schema (single sink)
| Field | Type | Notes |
|-------|------|-------|
| `entry_type` | `str` | Always `"repo"` |
| `repo_url` | `str` | Primary key — repository URL |
| `target` | `str` | Alias for `repo_url` (backward compat for git_pr_loop.ps1) |
| `language` | `str` | Lowercase language name |
| `verification_status` | `str` | `VERIFIED` \| `SUSPECTED` |
| `funding_scale` | `str` | E.g., `"$50k Grant Pool"` |
| `legitimacy_score` | `int` | 1-10 |
| `friendliness_score` | `int` | 1-10: Friendly seed threshold = 9 |
| `roi_summary` | `str` | Effort vs. reward analysis |
| `reasoning` | `str` | Deep analysis citing proof |
| `repo_fund_status` | `str` | Platform funding status string |
| `scanned_at` | `str` | UTC ISO-8601 timestamp |

Removed: `issue_url`, `issue_info`, `bounty_amount`, `diamond_target`, `ai_policy`, `contributor_readiness`

---

### 4.2 `github_client.py` — Multi-Token Fleet API Client

#### `TokenFleetManager` — Multi-Token Rotation
- `get_token()` — Returns active token; auto-rotates if `remaining < 25%`
- `_rotate_to_next_healthy()` — Finds the next token above 25% threshold
- `get_all_token_gauges()` — Returns compact `"T1:→85% T2: 100% T3:⚠️EX"` string for TUI
- `get_active_token_suffix()` — Returns last 4 chars of active token for display
- Fleet-wide pause if ALL tokens exhausted (waits until earliest reset)

**Class constants:** `MAX_RETRIES = 7`, `BASE_BACKOFF_S = 2.0`, `MAX_BACKOFF_S = 180.0`, `PAGE_SIZE = 20`, `RATE_LIMIT_PAUSE_THRESHOLD = 0.25`

**Humanization delays:** `HUMAN_DELAY_MIN_S = 5.0`, `HUMAN_DELAY_MAX_S = 10.0`

#### `search_macro_ecosystems()` — Grant/Fund Ecosystem Search (ONLY search function)
```
KEYWORD_CHUNKS (≤5 OR operators each — GitHub Search API limit):
  Chunk 1: grant OR funding OR "ecosystem fund" OR "foundation grant" OR
            "grant program" OR "developer grants"
  Chunk 2: "monthly stipend" OR "contributor reward" OR incentivized OR
            retroPGF OR gitcoin OR algora
  Chunk 3: opencollective OR bounty OR sponsor OR "retroactive public goods"

Execution: Iterates all chunks; paginates each (up to max_search_pages).
           Results accumulated across chunks, then deduplicated by repo_url.

Query (per chunk): (chunk) in:readme,description language:X stars:N..M updated:DATE..DATE
Fetches: README.md, README.rst, .github/FUNDING.yml, CONTRIBUTING.md, GOVERNANCE.md,
         docs/GRANTS.md inline in GraphQL
Logs: "RAW COUNT: Macro search complete. Fetched N ecosystems (deduped: D) across X."
Returns: List[MacroTargetData] (deduplicated)
```

**Removed:** `search_issues()`, `search_friendly_repos()`, `fetch_issue_context()`, `SEARCH_ISSUES_QUERY`, `ISSUE_CONTEXT_QUERY`

#### Rate Limiting & Retry
- `_proactive_rate_limit_pause()`: No-op (rotation handled in `get_token()`)
- `_execute_graphql()`: Up to 7 retries — HTTP 429/403, 500/502/503, timeout, connection errors
- Per-token state tracked via `TokenStatus`; fleet state updated after every response

---

### 4.3 `minimax_analyzer.py` & `openrouter_analyzer.py` — Ecosystem Due Diligence AI

Supports dynamic backend routing (`llm_provider`). `openrouter_analyzer.py` features an automatic model rotation mechanism across free tier models (e.g., `google/gemma-4-31b-it:free`) to handle 429/402 limits seamlessly.

#### System Prompt: Due Diligence Expert Persona

```
You are an Open Source Due Diligence Expert. Your objective is to audit GitHub repositories
to find highly legitimate ecosystem funds, foundation grants, and structured contributor payouts.
You perform deep analysis to verify legitimacy, payout history, and ROI.
```

#### Due Diligence Directives

1. **LEGITIMACY CHECK** (Most Important — Zero-Tolerance Policy):
   - VERIFIED: Has at least TWO of: (a) named grant program or past beneficiaries, (b) evidence of actual payouts (receipts, tx hashes, beneficiary lists), (c) active Algora/OpenCollective/Foundation funding page with recent activity. Mere mention of "grants" or "funding" without proof = SUSPECTED.
   - SUSPECTED (Score 1-2): No explicit evidence of grant program, past payouts, or funding infrastructure. Vague "we have grants" language with no specifics, dead project, no payment evidence — assign score 1-2 ONLY.

2. **ACTIVITY CORRELATION**:
   - High merge rate (>40%) + grant evidence = high legitimacy
   - Low merge rate (<15%) + grant claims = suspicious
   - A dead project with a grant promise is a SCAM

3. **ROI SCORING** (Effort vs. Reward):
   - Large, complex codebases with tiny grants = poor ROI
   - Focused, small projects with meaningful grants = good ROI

#### `_parse_batch_verdicts()` — v5.0 Schema
- Extracts `target`, `verification_status`, `funding_scale`, `legitimacy_score`, `roi_summary`, `reasoning`
- `entry_type` always set to `"repo"` (never `"issue"`)
- `legitimacy_score` clamped to 0–10

---

### 4.4 `scanner.py` — Ecosystem Due Diligence Orchestration

#### `Scanner.__init__()` — Sink Initialization
On every startup:
```python
sink_path = Path(config.resolved_target_repo_path)
if not sink_path.exists():
    sink_path.parent.mkdir(parents=True, exist_ok=True)
    sink_path.write_text("[\n]")
```

#### `run_scan()` — Phase 1: Macro Search Only
```python
macros = self._github.search_macro_ecosystems(lang, star_min, star_max, date_start, date_end)
total_found = len(macros)  # Used for shard advancement
# ... deduplication on repo_url only ...
```

#### `run_scan()` — Hard Filter Rejection Logging
All rejections logged at `INFO` level: `"Dropped: Hard filter rejected [<repo>]: <reason>"`

#### `run_scan()` — AI Queue Flush Logic (SAFETY CATCH #3: Queue Stagnation Prevention)
Three flush triggers checked per iteration:
```python
is_warmup = (time.time() - _start_time) < 1800  # 30-minute warm-up window

# Trigger 1: Token pool full
if _ai_pending_tokens >= ai_max_tokens:
    _flush_ai_queue(force=False)

# Trigger 2: Warm-up mode — flush immediately on any target
elif is_warmup and len(_ai_pending_queue) >= 1:
    _flush_ai_queue(force=True)   # "🚀 [WARM-UP]"

# Trigger 3: Periodic — flush if 120s+ since last flush (prevents stagnation)
elif len(_ai_pending_queue) >= 1 and time_since_flush >= 120:
    _flush_ai_queue(force=True)   # "⏰ [PERIODIC]"
```

#### `_flush_ai_queue()` — Gold Mine Filter + Single-Sink Write
```python
for macro in current_batch:
    verdict = verdicts.get(macro.repo_url)
    entry = _create_target_entry(macro, verdict)

    # Gold Mine Gate: VERIFIED AND legitimacy_score >= 6
    if verdict.verification_status == VERIFICATION_VERIFIED and verdict.legitimacy_score >= 6:
        qualified_entries.append(entry)
        self._target_results.append(entry)
        logger.info("✅ [GOLD MINE FOUND]: %s | Score: %d", url, verdict.legitimacy_score)
    else:
        logger.warning("🗑️ [JUNK DISCARDED]: %s | Status: %s | Reason: %s", ...)

_safe_write_sink()  # → _atomic_write_sink(target_repo_path)
```

#### `_safe_write_sink()` — Atomic Single Write
```python
entries_to_write = [t.model_dump(by_alias=True) for t in self._target_results]
_atomic_write_sink(Path(config.resolved_target_repo_path), entries_to_write)
```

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
| `--ai-batch-size` | `ai_batch_size` | 10 |
| `--ai-max-tokens` | `ai_max_tokens` | 20000 |
| `--max-search-pages` | `max_search_pages` | 5 |
| `--output-dir` | `output_dir` | `.` |
| `--target-repo-file` | `target_repo_file` | `target_repo.json` |
| `--daemon` | `daemon_mode` | False |
| `--daemon-sleep` | `daemon_sleep_minutes` | 15 |
| `--dry-run` | `dry_run` | False |
| `--continuous` | `continuous_mode` | False |
| `--verbose / -v` | `verbose` | False |

**Removed flags:** `--target-issue-file`, `--target-repo-file`, `--target-friendly-file`, `--min-friendly-score`

---

### 4.6 `start.py` — Ecosystem Due Diligence TUI Dashboard

**Architecture:** Background `daemon_runner` thread (continuous scan loop) + `rich.live.Live` foreground renderer (4 refreshes/sec).

Config: `ScanConfig.from_env(daemon_mode=True, continuous_mode=True, daemon_sleep_minutes=5)`

#### `update_stats()` — File-polling with mtime optimization
```python
eco_data = json.loads(ecosystems_file.read_bytes())  # Single file: target_repo.json
for item in eco_data:
    vstatus = item.get("verification_status")
    funding_scale = item.get("funding_scale", "unknown")
    # verified_usd / potential_usd computed from funding_scale parsing
```

**Removed metrics:** `bounty_count`, `friendly_count`, `avg_usd_str`, `hot_repos`, `known_issue_prices`

#### Dashboard Layout (V5.0)
```
┌──────── ECOSYSTEM DUE DILIGENCE RADAR v5.0 ──────────────────────────────────────────┐
│ Zero-Trust Engine    │ Langs: Python, Rust... | Stars: ★500–5000    │ Runtime: 07:20:19 │
│                      │                                            │ Status: Scanning ●  │
│ Fleet Tactics        │ T1:→85% T2: 100% T3:⚠️EX T4:→78%           │ Token: ···bFZU    │
│ Sharding Matrix      │ Cursor: Python ★7051..7100                 │ Scanned: 142       │
│ AI Strategist        │ 🎯 MiniMax-M2.7 | Max: 20K tokens          │ Env: 20000         │
│ Ecosystem Verify     │ ✅ VERIFIED: 12  ⚠️ UNVERIFIED: 0  🔍: 8   │ ✅ Verified: $0    │
│ Ecosystem Radar      │ 🏛️ Funded Ecosystems: 20                     │ ⚠️ Potential: $0  │
│ Data Storage         │ Dir: C:\...\data                           │ Scanned: 142 total │
│                      │ target_repo.json                      │                    │
└──────────────────────────────────────────────────────────────────────────────────────────┘
│ Strategic Intelligence Stream                                                               │
│ 07:19:43 │ RAW COUNT: Macro search complete. Fetched 47 ecosystems across Python.        │
│ 07:19:44 │ Dropped: Hard filter rejected [some/dead-repo]: Merge rate too low (0.0%)       │
│ 07:19:45 │ 🚀 [WARM-UP] Flushing AI queue immediately (3 targets / 8420 tokens).          │
│ 07:19:46 │ ✅ [ECOSYSTEM] [VERIFIED]: https://github.com/owner/repo | legitimacy=8 | $50k │
└────────────────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 5. Function Interaction Map

```
main() / start.py daemon_runner()
    │
    ├─→ ScanConfig.from_env(**cli_overrides)
    │         └─→ validate_output_dir() + validate_target_languages()
    │             target_repo_file ← "target_repo.json"
    │             resolved_target_repo_path = output_dir / target_repo_file
    │
    └─→ Scanner(config)
              ├─→ _load_scanned_history()  [simplified dict: repo_url → {updated_at}]
              └─→ run_scan()
                        │
                        └─→ GitHubClient.search_macro_ecosystems(...) → MacroTargetData[]
                            [Dedup on repo_url]
                            [passes_hard_filters() → "Dropped:" logged at INFO]
                            ├─→ _ai_pending_queue.append(macro)
                            ├─→ Flush checks (token pool / warm-up / 120s periodic)
                            └─→ finally: _flush_ai_queue(force=True)
                                      │
                                      └─→ minimax.analyze_batch(batch)
                                            └─→ Due Diligence SYSTEM_PROMPT
                                                └─→ List[MiniMaxVerdict]
                                                    │
                                      _create_target_entry(macro, verdict)
                                                │
                                      _safe_write_sink()
                                      └─→ _atomic_write_sink(target_repo_path)
```

---

## 6. Data Models Reference

```
ScanConfig
├── github_tokens: List[str] (required, comma-parsed from GITHUB_TOKENS or GITHUB_TOKEN)
├── minimax_api_key: str
├── openrouter_api_key: str
├── llm_provider: str (default: "openrouter")
├── minimax_group_id: Optional[str] (loaded from MINIMAX_GROUP_ID env)
├── target_languages: List[str] (required, comma-parsed, ordered)
├── star_range_min/max: int (50/5000)
├── min_qualified_repos: int (10)
├── ai_batch_size: int (10)
├── ai_max_tokens: int (20000, range 5000-100000)
├── max_search_pages: int (5)
├── max_split_depth: int (3)
├── output_dir: str (resolved absolute path, auto-created)
├── target_repo_file: str (default: "target_repo.json")
├── daemon_mode, dry_run, verbose, continuous_mode: bool
├── daemon_sleep_minutes: int (15)
└── resolved_target_repo_path → str  (property)

TokenStatus
├── token: str
├── index: int
├── remaining: Optional[int]
├── total: int (default: 5000)
├── reset_at: Optional[str]
├── fraction_remaining → float  (property)
├── is_exhausted → bool  (< 25% remaining)  (property)
└── display_name → str  ("Token#N")  (property)

TokenFleetManager
├── get_token() → str  (returns active token, auto-rotates)
├── update_token_state(token, remaining, total, reset_at)
├── get_fleet_summary() → str
├── get_active_token_suffix() → str  (last 4 chars)
└── get_all_token_gauges() → str  (compact TUI string)

MacroTargetData
├── repo_url, repo_name_with_owner: str
├── description, readme: str
├── language: Optional[str], stars: int, updated_at: Optional[str]
├── merged_prs, closed_prs: int
├── repo_funding: RepositoryFundingData
├── has_funding_yml: bool
├── merge_rate → float  (SAFETY CATCH: returns 0.0 when total==0)
├── repo_value_score → int 1-10  (property, penalizes missing FUNDING.yml)
└── passes_hard_filters() → (bool, str)  [score >= 2 AND merge_rate >= 0.15]

MiniMaxVerdict  [v5.0]
├── target_url: str
├── entry_type: str (always "repo")
├── verification_status: str (VERIFIED | SUSPECTED)
├── language: str
├── funding_scale: str (e.g., "$50k Grant Pool", "unknown")
├── legitimacy_score: int (0-10)
├── roi_summary: str
└── reasoning: str

TargetEntry  [v5.0 — single sink]
├── entry_type: str (always "repo")
├── repo_url: str (primary key)
├── target: str (alias for repo_url)
├── language: str
├── verification_status: str (VERIFIED | SUSPECTED)
├── funding_scale: str
├── legitimacy_score: int
├── roi_summary: str
├── reasoning: str
├── repo_fund_status: str
└── scanned_at: str  (UTC ISO-8601)

scanned_history entry  [simplified v5.0]
├── updated_at: str
└── repo_url: str
```

---

## 7. GraphQL Query Inventory

| Query | Constant | `type:` | Key Fields |
|-------|----------|---------|------------|
| Macro Ecosystem Search | `SEARCH_MACRO_REPOS_QUERY` | `REPOSITORY` | url, nameWithOwner, description, stars, updatedAt, hasSponsorshipsEnabled, fundingLinks, mergedPRs: pullRequests(states: MERGED), readme_md, readme_rst, funding_yml, contributing, governance, grants_md |

**Removed:** `SEARCH_ISSUES_QUERY`, `ISSUE_CONTEXT_QUERY`

**Example Macro search query string (per chunk — each chunk is a separate API call):**
```
# Chunk 1 (6 keywords, 5 ORs)
(grant OR funding OR "ecosystem fund" OR "foundation grant" OR "grant program" OR "developer grants")
  in:readme,description language:Rust stars:2076..2100 updated:2024-04-05..2026-04-05

# Chunk 2 (6 keywords, 5 ORs)
("monthly stipend" OR "contributor reward" OR incentivized OR retroPGF OR gitcoin OR algora)
  in:readme,description language:Rust stars:2076..2100 updated:2024-04-05..2026-04-05

# Chunk 3 (4 keywords, 3 ORs)
(opencollective OR bounty OR sponsor OR "retroactive public goods")
  in:readme,description language:Rust stars:2076..2100 updated:2024-04-05..2026-04-05
```

> **Why chunks?** GitHub Search API silently rejects queries with >5 OR operators, returning 0 results.
> Results are deduplicated by `repo_url` after all chunks complete.

---

## 8. Configuration Reference

### Required Environment Variables

| Variable | Description |
|----------|-------------|
| `GITHUB_TOKENS` | Comma-separated GitHub PATs (`ghp_A,ghp_B,...`) — fleet rotates when any token hits < 25% |
| `GITHUB_TOKEN` | Single token fallback (if `GITHUB_TOKENS` not set) |
| `MINIMAX_API_KEY` | MiniMax API key (model: MiniMax-M2.7) |
| `MINIMAX_GROUP_ID` | MiniMax Group ID (optional, from MiniMax dashboard) |
| `TARGET_LANGUAGES` | Comma-separated, **ordered** list: `"Python,Rust,Go,Solidity"` |

### Optional Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `SCAN_OUTPUT_DIR` | `.` (cwd) | Output directory |
| `TARGET_REPO_FILE` | `target_repo.json` | Single ecosystem output sink |
| `STAR_RANGE_MIN` | `50` | Lower bound of the star bucket grid |
| `STAR_RANGE_MAX` | `5000` | Upper bound of the star bucket grid |
| `MIN_QUALIFIED_REPOS` | `10` | Stop after N qualified ecosystems (non-continuous mode) |
| `AI_BATCH_SIZE` | `10` | Targets per concurrent AI batch |
| `AI_MAX_TOKENS` | `20000` | Max tokens per AI batch before flush (range: 5000–100000) |
| `MAX_SPLIT_DEPTH` | `3` | Max recursive binary-split depth on AI batch failure |
| `DAEMON_MODE` | `false` | `"true"` for continuous daemon loop |
| `DAEMON_SLEEP_MINUTES` | `15` | Minutes between daemon cycles |
| `CONTINUOUS_MODE` | `false` | `"true"` to run continuously |

**Removed:** `TARGET_ISSUE_FILE`, `TARGET_REPO_FILE`, `TARGET_FRIENDLY_FILE`, `MIN_FRIENDLY_SCORE`

---

## 9. Persistence & File I/O

### `target_repo.json` (Single Sink — Gold Mine Filtered)
- **Gold Mine Filter**: Only entries with `verification_status == "VERIFIED"` AND `legitimacy_score >= 6` are written. All other verdicts (SUSPECTED, or VERIFIED with score < 6) are logged as `JUNK DISCARDED` and never written.
- **Format**: JSON array of `TargetEntry` dicts where `entry_type == "repo"` and `verification_status == "VERIFIED"`
- **Key field**: `repo_url` / `target`
- **Write**: Atomic `tempfile + os.replace`
- **Override**: `TARGET_REPO_FILE` env var or `--target-repo-file` CLI arg
- **Init**: Created as `[\n]` on startup if missing
- **Pre-cleanup**: Run `cleanup_gold_mine.py --confirm` to purge legacy non-gold entries

**Removed sinks:** `target_issue.json`, `target_friendly.json`

### `.scan_state.json`
- **Format**: `{ "current_lang_index": N, "current_star_max": M, "current_star_min": K, ["sub_shards": [[min,max],...]] }`
- **Write**: Atomic `tempfile + os.replace` on every `commit_and_advance()` call
- **Sub-shard key**: Present only when a bucket yielded ≥ 1000 results and is being sub-divided

### `scanned_history.json`
- **Format (v5.0)**: `{ "repo_url": { "updated_at": "ISO", "repo_url": "..." } }`
- **Migration**: Old `{url: {amount, updated_at, verified, sink}}` format auto-migrated on first load
- **Purpose**:
  1. **Amnesia cure** — skip re-analysis of unchanged targets
  2. **Re-process** — if `updated_at` advances, re-analyze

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
├── Auth debug logging: key length + first/last 3 chars of Bearer prefix logged before every request (full key never printed)
├── MiniMaxAnalyzerError (base)
│     └── MiniMaxNullChoicesError (API returned null choices — safety filter triggered)
├── HTTP 429/403 → parse Retry-After → sleep (default: 3600s if unparseable)
├── HTTP 500/502/503 → exponential backoff (BASE=3s, MAX=90s) → retry ×4
├── _parse_batch_verdicts() outer try/except
│     ├── JSON parse failure → raise MiniMaxAnalyzerError → binary split
│     └── legitimacy_score invalid → fallback 0
├── analyze_batch() binary-split retry: max_split_depth=3 (configurable)
│     └── At max depth: _hard_reject_verdict() for all failed targets
└── Rate limit guard: ≥1s between API calls enforced at class level

Scanner
├── ScannerError (base)
├── Phase 1 failure (iteration 1) → raise ScannerError → main.py exits 2
├── Phase 1 failure (later iteration) → break → finally: _flush_ai_queue(force=True)
├── AI batch complete failure → logger.error, continue next batch
├── _atomic_write_sink() failure → logger.CRITICAL (non-atomic fallback)
└── Sink init failure → logger.CRITICAL (startup warning only, scan continues)

Safety Catches
├── #1 Zero-Division: merge_rate returns 0.0 when total==0 (dead project → hard filter reject)
├── #2 Pydantic Alias: target field (alias of repo_url) serializes correctly via by_alias=True
└── #3 Queue Stagnation: 120s periodic flush ensures small macro-only batches don't sit forever

main.py Exit Codes
├── 0   → Success
├── 1   → Configuration validation failed (ValidationError / ValueError)
├── 2   → ScannerError on first iteration
├── 3   → Unhandled exception
└── 130 → KeyboardInterrupt
```
