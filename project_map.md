# Bounty Hunter Radar — Project Map

> **Version:** 4.0 (Triple-Sink Hybrid Architecture · Tiered Gatekeeper · Friendliness Audit)
> **Last Updated:** April 2026
> **Architecture:** 5-module Python pipeline · Round-Robin multi-language sharding · Language-agnostic 45K-token batch engine · Triple-sink output · 5-phase Zero-Trust verification · Dual-mode AI (Mercenary + Training)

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
| `github_client.py` | **API Layer** | GitHub GraphQL client: issue search, macro ecosystem search (with FUNDING.yml), context fetch (with bot detection) |
| `minimax_analyzer.py` | **AI Layer** | MiniMax-M2.7 dual-persona verifier: MICRO bounty validation + MACRO ecosystem audit, ROI scoring, imperative/narrative distinction, friendliness audit |
| `scanner.py` | **Orchestration Layer** | 5-phase Zero-Trust pipeline, tiered gatekeeper (3 tiers), amnesia cure priority guard, atomic triple-sink I/O |
| `main.py` | **CLI Entrypoint** | Argument parsing, config building, daemon/single-run dispatch |
| `start.py` | **TUI Dashboard** | Rich terminal dashboard: paid-only USD telemetry, triple-sink live counts, 🤝 Training Ground tracker |

---

## 2. Complete Feature Workflow

### 2.1 Round-Robin Multi-Language Sharding

The `SearchSpaceSharder` iterates through **all languages before advancing star tiers**:

```
Language Rotation Axis  ─────────────────────────────────────────────────────
  Tier: ★4950..★5000
    → [Python]      → commit_and_advance()
    → [JavaScript]  → commit_and_advance()
    → [Rust]        → commit_and_advance()
    → [Go]          → commit_and_advance()
    → [Solidity]    → commit_and_advance()  ← lang wraps → advance star tier
  Tier: ★4900..★4949
    → [Python]      ...

State persisted to .scan_state.json:
  { "current_lang_index": 2, "current_star_max": 4950, "current_star_min": 4901 }
```

**Migration:** Old `.scan_state.json` keys (`current_lang_idx`, `current_star_high`, `current_step`) are automatically translated to the new schema on first load.

### 2.2 Triple-Sink Zero-Trust Pipeline

```
Entry Points
├── main.py     → python main.py [--daemon] [--continuous] [--dry-run]
└── start.py    → python start.py  (Rich TUI wrapping daemon)
         │
         ▼
   Scanner.run_scan()
   _migrate_legacy_target_json() [one-time on first init]
         │
   ┌─────┴────────────────────────────────────────────────────────────────┐
   │         ITERATION LOOP (≤10 or ∞ in continuous mode)                 │
   │                                                                        │
   │  sharder.get_current_shard()  → (lang, star_min, star_max)          │
   │  Fixed 2-year date window (date_start → date_end)                   │
   │                                                                        │
   │  ═══════════════════════════════════════════════════════════════════  │
   │  PHASE 1: DUAL SEARCH ─────────────────────────────────────────────  │
   │  ├── GitHubClient.search_issues(lang, star_min, star_max, ...)       │
   │  │     Query: "/bounty $" is:issue is:open no:assignee               │
   │  │            language:X stars:N..M updated:DATE..DATE               │
   │  │     → List[IssueData], total_found                                │
   │  └── GitHubClient.search_macro_ecosystems(lang, star_min, star_max)  │
   │        Query: "Grant Program" OR "Ecosystem Fund" in:readme          │
   │        Fetches: README.md, README.rst, .github/FUNDING.yml inline    │
   │        → List[MacroTargetData]                                       │
   │                                                                        │
   │  sharder.commit_and_advance(total_found)                             │
   │    → advance lang_index; wrap → drop star tier by 50                 │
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
   │        repo_value_score >= 4 AND merge_rate >= 0.15                  │
   │                                                                        │
   │  ═══════════════════════════════════════════════════════════════════  │
   │  PHASE 3: CONTEXT FETCH + AUTHORITY GATE ──────────────────────────  │
   │  ThreadPoolExecutor (N = batch_size workers)                         │
   │  │                                                                    │
   │  ├── MacroTargetData → passes directly (README already fetched)      │
   │  │                                                                    │
   │  └── IssueData → GitHubClient.fetch_issue_context(issue)            │
   │        ┌──── AUTHORITY GATE (Zero-Trust Phase 1) ────────────────┐   │
   │        │ IssueData.passes_authority_filters()                      │   │
   │        │  · Scans body + all comments for BOUNTY_COMMAND_REGEX    │   │
   │        │  · Requires at least one command from AUTHORITY or BOT   │   │
   │        │  · NARRATIVE-only issues (requests, questions) → REJECT  │   │
   │        │  · CONTRIBUTOR/NONE command with no bot confirm → REJECT  │   │
   │        │  · Rejected issues recorded in history (no AI token burn) │   │
   │        └────────────────────────────────────────────────────────── ┘  │
   │                                                                        │
   │  ═══════════════════════════════════════════════════════════════════  │
   │  PHASE 4: LANGUAGE-AGNOSTIC TOKEN BATCHING + AI (DUAL-PURPOSE) ───  │
   │  Survivors appended to _ai_pending_queue (instance-level)            │
   │  _ai_pending_tokens accumulates across iterations and languages       │
   │                                                                        │
   │  if _ai_pending_tokens >= 45,000:                                    │
   │      _flush_ai_queue(force=False)  ← sends one ≤45K-token batch     │
   │                                                                        │
   │  finally: _flush_ai_queue(force=True) ← drains all remaining targets │
   │                                                                        │
   │  MiniMaxAnalyzer.analyze_batch(batch):                               │
   │  ├── Issues  → SYSTEM_PROMPT_MICRO (Command vs Narrative, ROI,      │
   │  │             + MANDATORY friendliness_score + ai_policy)           │
   │  └── Macros  → SYSTEM_PROMPT_MACRO (Proof of Payment, 6-month,      │
   │                + MANDATORY friendliness_score + ai_policy)           │
   │  → List[MiniMaxVerdict]  (always includes friendliness fields)       │
   │                                                                        │
   │  ═══════════════════════════════════════════════════════════════════  │
   │  PHASE 5: TIERED GATEKEEPER + TRIPLE-SINK DISPATCH ────────────────  │
   │                                                                        │
   │  TIER 1 — PAID ISSUES (target_issue.json)                            │
   │    Condition: verdict.is_paid_bounty == True AND isinstance(IssueCtx)│
   │    Gate: NONE — money justifies difficulty; friendliness ignored      │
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
   │  TIER 3 — TRAINING GROUNDS (target.json)                             │
   │    Condition: verdict.is_paid_bounty == False                         │
   │    Gate: STRICT — verdict.friendliness_score >= config.min_friendly_score│
   │    If score < threshold → stats["gatekept"] += 1 → continue          │
   │    verification_status: "FRIENDLY"                                    │
   │    → _record_scanned_target(sink="friendly")                         │
   │    → entry.entry_type = "friendly"                                    │
   │                                                                        │
   │  ALL: _safe_write_triple_sinks()                                      │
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
│  │  Auth: Bearer GITHUB_TOKEN      │   │  Auth: Bearer MINIMAX_API_KEY    │  │
│  │  3 GraphQL queries              │   │  Model: MiniMax-M2.7             │  │
│  └─────────────────────────────────┘   └──────────────────────────────────┘  │
└──────────────────────────────────────────────────────────────────────────────┘
           │                                          │
  ┌────────┴────────┐                      ┌──────────┴──────────┐
  │  github_client  │                      │  minimax_analyzer   │
  │                 │                      │                     │
  │ search_issues() │ → IssueData[]        │ analyze_batch()     │
  │ search_macro()  │ → MacroTargetData[]  │ _parse_batch_verdicts│
  │ fetch_context() │ → IssueContext       │ _call_api(retry)    │
  │  (bot detect)   │                      │ (MICRO+MACRO+friend)│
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
       │_issue   │    │_repo     │    │.json          │
       │.json    │    │.json     │    │(Training)     │
       │(💰 Paid)│    │(🏛️ Eco) │    │(🤝 Friendly)  │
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
| `KNOWN_BOUNTY_BOTS` | `frozenset[str]` | 9 recognized bots: `algora-io[bot]`, `polar-sh[bot]`, `opencollective-bot[bot]`, `bountysource[bot]`, `gitcoin-bot[bot]`, `drip-bot[bot]`, and aliases |
| `AUTHORITY_ASSOCIATIONS` | `frozenset[str]` | `{"OWNER", "MEMBER", "COLLABORATOR"}` — who can post binding commands |
| `BOUNTY_COMMAND_REGEX` | `re.Pattern` | Matches `/bounty $N`, `/polar pledge`, `/algora bounty $N` |
| `VERIFICATION_VERIFIED` | `str` | `"VERIFIED"` |
| `VERIFICATION_UNVERIFIED` | `str` | `"UNVERIFIED"` |
| `VERIFICATION_SUSPECTED` | `str` | `"SUSPECTED"` |

> **`ScanConfig`** — Triple-Sink Configuration
- Built via `ScanConfig.from_env(**cli_overrides)` — merges `.env` + CLI overrides
- **`target_issue_file`**: Tier 1 paid issue sink (default: `target_issue.json`, `TARGET_ISSUE_FILE` env)
- **`target_repo_file`**: Tier 2 paid ecosystem sink (default: `target_repo.json`, `TARGET_REPO_FILE` env)
- **`target_friendly_file`**: Tier 3 training ground sink (default: `target.json`, `TARGET_FRIENDLY_FILE` env)
- **`min_friendly_score`**: float 1.0–10.0, threshold for Tier 3 gate (default: `7.0`, `MIN_FRIENDLY_SCORE` env)
- **`resolved_issue_path`** (property): `output_dir / target_issue_file`
- **`resolved_repo_path`** (property): `output_dir / target_repo_file`
- **`resolved_friendly_path`** (property): `output_dir / target_friendly_file`

#### `IssueData` — Friendliness Fields Added
- `friendliness_score: int = 0` — populated from AI verdict
- `ai_policy: str = "Unknown"` — `Welcoming | Neutral | Restrictive`
- `contributor_readiness: str = "Unknown"` — contextual note

#### `MacroTargetData` — Friendliness Fields Added
- `friendliness_score: int = 0`
- `ai_policy: str = "Unknown"`
- `contributor_readiness: str = "Unknown"`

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
| `issue_url` | `str` | Issue URL; macro: `{repo_url}#ecosystem`; friendly: repo URL |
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
| `verification_status` | `str` | `VERIFIED` \| `UNVERIFIED` \| `SUSPECTED` \| `FRIENDLY` |
| `scanned_at` | `str` | UTC ISO-8601 timestamp |

---

### 4.2 `github_client.py` — API Client

_(No changes in this session — see previous version for full details.)_

**Class constants:** `MAX_RETRIES = 7`, `BASE_BACKOFF_S = 2.0`, `MAX_BACKOFF_S = 180.0`, `PAGE_SIZE = 20`, `RATE_LIMIT_PAUSE_THRESHOLD = 0.25`

#### `search_issues()` / `search_macro_ecosystems()` / `fetch_issue_context()`
Unchanged. See §4.2 in v3.0 map for full details.

#### Rate Limiting & Retry
- `_proactive_rate_limit_pause()`: Pauses if `remaining < 25% of total`
- `_execute_graphql()`: Up to 7 retries — HTTP 429/403, 500/502/503, timeout, connection errors
- `_humanized_delay()`: 2–5s between searches, 1–3s between context fetches

---

### 4.3 `minimax_analyzer.py` — Zero-Trust AI Strategist

#### Dual-Purpose Prompts: Mercenary + Training Mode

Both `SYSTEM_PROMPT_MICRO` and `SYSTEM_PROMPT_MACRO` now enforce a **mandatory Friendliness Audit** as RULE 4/3 respectively:

```
RULE 4 — FRIENDLINESS AUDIT (MANDATORY FOR ALL TARGETS):
  Always evaluate and populate friendliness_score and ai_policy:
  - friendliness_score (1-10): maintainer tone, response speed, CONTRIBUTING.md
    quality, issue templates, receptiveness to AI code.
  - ai_policy: "Welcoming" | "Neutral" | "Restrictive"

  CONTEXTUAL REASONING RULES:
  A) PAID TARGET (is_paid_bounty: true):
     Do NOT gate on friendliness. Note "Strict but Paid" in roi_summary if restrictive.
  B) UNPAID TARGET (is_paid_bounty: false):
     Flag Toxic/Restrictive projects in reasoning.
     Score < 7 = waste of time without pay.
     Only welcoming repos worth targeting unpaid.
```

#### `SYSTEM_PROMPT_MICRO` — Bounty Validator (5 rules)
1. **COMMAND vs NARRATIVE** — Most critical
2. **AUTHORIZATION** — OWNER/MEMBER/COLLABORATOR or bot
3. **SPAM/TROLL REJECTION** — > $50,000, template text
4. **FRIENDLINESS AUDIT** — Mandatory, dual-mode contextual reasoning
5. **ROI ANALYSIS** — `priority_score` + `roi_summary`

#### `SYSTEM_PROMPT_MACRO` — Ecosystem Auditor (3 rules)
1. **PROOF OF PAYMENT** — Concrete evidence required
2. **RECENCY (6-month window)** — Undated or stale → reject
3. **FRIENDLINESS AUDIT** — Mandatory, dual-mode contextual reasoning

#### `_parse_batch_verdicts()` — Extended
- Extracts `friendliness_score` from each result item
  - Sanitized: `max(1, min(10, int(float(str(raw_friendly)))))`
  - Fallback on error: `0`
- Extracts `ai_policy` string, stripped
- Both fields populated into every `MiniMaxVerdict`

---

### 4.4 `scanner.py` — Zero-Trust Orchestration Pipeline

#### `_record_scanned_target(url, amount, updated_at, verified, sink)` — Extended

New `sink` parameter with **Priority Guard**:

```python
SINK_PRIORITY = {"issue": 3, "repo": 2, "friendly": 1}
if SINK_PRIORITY.get(sink, 0) < SINK_PRIORITY.get(prev_sink, 0):
    logger.debug("Amnesia guard: skipping sink downgrade for %s (%s → %s)", ...)
    return  # Silently discard — paid entry is preserved
```

The stored record now includes: `amount`, `updated_at`, `verified`, **`sink`**.

#### `_flush_ai_queue()` — Tiered Gatekeeper

Replaces the old binary `is_paid_bounty` gate with a 3-tier conditional:

```python
# TIER 1: Paid Issue
if verdict.is_paid_bounty and is_issue_ctx:
    verification_status = ctx.issue.determine_verification_status()
    _record_scanned_target(..., sink="issue")
    entry.entry_type = "issue"
    → target_issue.json

# TIER 2: Paid Ecosystem
elif verdict.is_paid_bounty and not is_issue_ctx:
    verification_status = VERIFIED if has_funding_yml AND is_funded else UNVERIFIED
    _record_scanned_target(..., sink="repo")
    entry.entry_type = "repo"
    → target_repo.json

# TIER 3: Training Ground (strict filter)
elif not verdict.is_paid_bounty:
    if verdict.friendliness_score >= config.min_friendly_score:
        _record_scanned_target(..., sink="friendly")
        entry.entry_type = "friendly"
        → target.json
    else:
        stats["gatekept"] += 1
        _record_scanned_target(..., sink="friendly")  # still record as seen
        continue
```

#### `_safe_write_triple_sinks()` — New (replaces `_safe_write_dual_sinks`)

```python
issues   = [t.model_dump() for t in _target_results if t.entry_type == "issue"]
repos    = [t.model_dump() for t in _target_results if t.entry_type == "repo"]
friendly = [t.model_dump() for t in _target_results if t.entry_type == "friendly"]

_atomic_merge_sink(resolved_issue_path, issues)
_atomic_merge_sink(resolved_repo_path, repos)
_atomic_merge_sink(resolved_friendly_path, friendly)
```

Each sink is written independently — a crash in one does not affect the others.

#### `_create_target_entry()` — Extended
Both `IssueContext` and `MacroTargetData` branches now pass `friendliness_score=verdict.friendliness_score` and `ai_policy=verdict.ai_policy` into `TargetEntry`.

---

### 4.5 `main.py` — CLI Entrypoint

**New CLI flags:**

| Flag | Field | Default |
|------|-------|---------|
| `--target-friendly-file` | `target_friendly_file` | `target.json` |
| `--min-friendly-score` | `min_friendly_score` | `7.0` |

**Updated env var help text:**

| Flag | Field | Default |
|------|-------|---------| 
| `--languages` | `target_languages` | `TARGET_LANGUAGES` env |
| `--stars-min` | `star_range_min` | 50 |
| `--stars-max` | `star_range_max` | 5000 |
| `--min-qualified` | `min_qualified_repos` | 10 |
| `--max-issues` | `max_repos` | 20 |
| `--ai-batch-size` | `ai_batch_size` | 10 |
| `--max-search-pages` | `max_search_pages` | 5 |
| `--output-dir` | `output_dir` | `.` |
| `--target-issue-file` | `target_issue_file` | `target_issue.json` |
| `--target-repo-file` | `target_repo_file` | `target_repo.json` |
| `--target-friendly-file` | `target_friendly_file` | `target.json` |
| `--min-friendly-score` | `min_friendly_score` | `7.0` |
| `--daemon` | `daemon_mode` | False |
| `--daemon-sleep` | `daemon_sleep_minutes` | 15 |
| `--dry-run` | `dry_run` | False |
| `--continuous` | `continuous_mode` | False |
| `--verbose / -v` | `verbose` | False |

**`main()` dispatch:** Unchanged — non-daemon runs once; daemon loops; exit codes 0/1/2/3/130.

---

### 4.6 `start.py` — Triple-Sink Rich TUI Dashboard

**Architecture:** Background `daemon_runner` thread + `rich.live.Live` foreground renderer (4x/sec).

**`update_stats()`** — Split data loading:

```python
paid_data = []       # Issues + Ecosystems from target_issue.json + target_repo.json
paid_data.extend(json.loads(issue_file.read_bytes()))
paid_data.extend(json.loads(repo_file.read_bytes()))

friendly_data = []   # Training Grounds from target.json
friendly_data.extend(json.loads(friendly_file.read_bytes()))
```

**USD Telemetry — paid sinks ONLY:**
```python
for item in paid_data:   # ← friendly_data deliberately excluded
    usd = _parse_usd(item.get("bounty_amount", "unknown"))
    if vstatus == VERIFICATION_VERIFIED:
        verified_usd += usd
    else:
        potential_usd += usd
```

`target.json` is counted for display (`friendly_count`) but **never** contributes to USD totals.

**Dashboard Layout (6 rows):**
```
┌──────── B O U N T Y   H U N T E R   R A D A R  ·  Z E R O - T R U S T ────────┐
│ Zero-Trust Engine    │ Langs: ... | Stars: ★N–M           │ Status: Scanning ●  │
│ Sharding Matrix      │ Cursor: Python ★4901..4950          │ [dim]Dynamic Scale  │
│ AI Strategist        │ MiniMax-M2.7 | MICRO + MACRO        │ ✅ Verified: $X.XX  │
│ Verification Matrix  │ ✅ VERIFIED:N  ⚠️ UNVERIFIED:N 🔍N  │ ⚠️ Potential: $Y.YY │
│                      │ 🌐 Ecosystems: N · 🤝 Training: N   │   (score ≥ 9)       │
│ Sink Targets         │ ✅ repo-name ($5k | 3 bounties)     │ 💰 N Bounties       │
│                      │                                     │ 🏛️ N Ecosystems     │
│                      │                                     │ 🤝 N Training Grounds│
│                      │                                     │ Scanned: N          │
│ Data Storage         │ target_issue.json / target_repo.json│ ./scanned_history   │
│                      │ / target.json                       │                     │
└────────────────────────────────────────────────────────────────────────────────┘
│ Strategic Intelligence Stream                                                   │
│ 05:42:01 │ ✅ [TIER-1 BOUNTY] [VERIFIED]: org/repo#42 → $500 (Low-Hanging)    │
│ 05:42:03 │ ✅ [TIER-2 ECOSYSTEM]: org/eco#ecosystem → $50k (High-Value)      │
│ 05:42:05 │ 🤝 [TIER-3 FRIENDLY] score=9.0/9.0: org/repo (Welcoming)          │
│ 05:42:07 │ Gatekept (no bounty, low friendliness 4.0/9.0): org/strict        │
│ 05:42:09 │ [SINK] -> target_issue.json atomically updated with 12 entries.    │
│ ...                                                                             │
└────────────────────────────────────────────────────────────────────────────────┘
```

---

## 5. Function Interaction Map

```
main() / start.py daemon_runner()
    │
    ├─→ ScanConfig.from_env(**cli_overrides)
    │         └─→ validate_output_dir() + validate_target_languages()
    │             min_friendly_score ← float(os.getenv("MIN_FRIENDLY_SCORE", "7.0"))
    │             resolved_friendly_path = output_dir / target_friendly_file
    │
    └─→ Scanner(config)
              ├─→ _load_scanned_history()  [migrate old list fmt if needed]
              ├─→ _migrate_legacy_target_json()  [one-time dual-sink migration]
              └─→ run_scan()
                        │
                        ├─→ GitHubClient.search_issues(...)    → IssueData[]
                        ├─→ GitHubClient.search_macro(...)     → MacroTargetData[]
                        ├─→ [Dedup + Amnesia Cure + Priority Guard]
                        ├─→ [passes_hard_filters() for each target]
                        ├─→ ThreadPoolExecutor: fetch_issue_context()
                        │     └─→ passes_authority_filters()
                        │
                        ├─→ _ai_pending_queue.append(ctx)
                        ├─→ if tokens >= 45000: _flush_ai_queue(force=False)
                        └─→ finally: _flush_ai_queue(force=True)
                                    │
                                    └─→ minimax.analyze_batch(batch)
                                          ├─→ SYSTEM_PROMPT_MICRO (+ friendliness)
                                          ├─→ SYSTEM_PROMPT_MACRO (+ friendliness)
                                          └─→ List[MiniMaxVerdict]
                                                    │
                                          ┌─────────┴──────────┐
                                          │  Tiered Gatekeeper  │
                                          ├─→ TIER 1 (paid issue)
                                          │    _record_scanned_target(sink="issue")
                                          │    entry.entry_type = "issue"
                                          ├─→ TIER 2 (paid eco)
                                          │    _record_scanned_target(sink="repo")
                                          │    entry.entry_type = "repo"
                                          └─→ TIER 3 (unpaid, score >= threshold)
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
├── github_token, minimax_api_key: str (required)
├── target_languages: List[str] (required, comma-parsed, ordered)
├── star_range_min/max: int (50/5000)
├── min_qualified_repos: int (10)
├── ai_batch_size: int (10)
├── max_search_pages: int (5)
├── output_dir: str (resolved absolute path, auto-created)
├── target_issue_file: str (default: "target_issue.json")     ← Tier 1
├── target_repo_file: str (default: "target_repo.json")       ← Tier 2
├── target_friendly_file: str (default: "target.json")        ← Tier 3 [NEW]
├── min_friendly_score: float 1.0-10.0 (default: 7.0)        ← Tier 3 gate [NEW]
├── daemon_mode, dry_run, verbose, continuous_mode: bool
├── daemon_sleep_minutes: int (15)
├── resolved_issue_path → str  (property)
├── resolved_repo_path  → str  (property)
└── resolved_friendly_path → str  (property)                  [NEW]

IssueCommentData
├── author: str
├── author_association: str (OWNER|MEMBER|COLLABORATOR|CONTRIBUTOR|NONE)
├── body: str
├── created_at: Optional[str]
├── is_authority → bool  (property)
├── is_known_bot → bool  (property)
└── has_bounty_command → bool  (property)

IssueData
├── ... (standard fields)
├── friendliness_score: int = 0                               [NEW]
├── ai_policy: str = "Unknown"                                [NEW]
├── contributor_readiness: str = "Unknown"                    [NEW]
├── bot_confirmed: bool
├── passes_hard_filters() → (bool, str)
├── passes_authority_filters() → (bool, str)
└── determine_verification_status() → str

MacroTargetData
├── ... (standard fields)
├── friendliness_score: int = 0                               [NEW]
├── ai_policy: str = "Unknown"                                [NEW]
├── contributor_readiness: str = "Unknown"                    [NEW]
├── has_funding_yml: bool
├── merge_rate → float  (property)
├── repo_value_score → int 1-10  (property)
└── passes_hard_filters() → (bool, str)

MiniMaxVerdict
├── target_url: str
├── is_paid_bounty: bool
├── bounty_amount: str
├── issue_difficulty: int (1-10)
├── issue_info: str
├── reasoning: str
├── priority_score: str
├── roi_summary: str
├── friendliness_score: int (1-10, always populated)         [NEW]
└── ai_policy: str (Welcoming|Neutral|Restrictive, always)   [NEW]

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
├── friendliness_score: int (always present)                 [NEW]
├── ai_policy: str (always present)                          [NEW]
├── verification_status: str  (VERIFIED|UNVERIFIED|SUSPECTED|FRIENDLY)
└── scanned_at: str  (UTC ISO-8601)

scanned_history entry
├── amount: str
├── updated_at: str
├── verified: bool
└── sink: str ("issue"|"repo"|"friendly")                    [NEW — priority guard]
```

---

## 7. GraphQL Query Inventory

| Query | Constant | `type:` | Key Fields |
|-------|----------|---------|------------|
| Issue Search | `SEARCH_ISSUES_QUERY` | `ISSUE` | number, url, title, state, updatedAt, assignees, repository{url, stars, language} |
| Issue Context | `ISSUE_CONTEXT_QUERY` | per-repo | hasSponsorshipsEnabled, fundingLinks, issue{body, comments(15), timelineItems(last:50)} |
| Macro Search | `SEARCH_MACRO_REPOS_QUERY` | `REPOSITORY` | url, nameWithOwner, description, stars, fundingLinks, pullRequests{MERGED, CLOSED}, readme_md, readme_rst, funding_yml |

**Example Issue search query string:**
```
"/bounty $" is:issue is:open no:assignee language:Python stars:420..580 updated:2025-03-01..2025-04-15
```

**Example Macro search query string:**
```
"Grant Program" OR "Ecosystem Fund" OR "Paid Contributors" OR "Bounty" in:readme,description language:Rust stars:420..580 updated:2025-03-01..2025-04-15
```

---

## 8. Configuration Reference

### Required Environment Variables

| Variable | Description |
|----------|-------------|
| `GITHUB_TOKEN` | GitHub PAT with `public_repo` + `read:org` scope |
| `MINIMAX_API_KEY` | MiniMax API key (model: MiniMax-M2.7) |
| `TARGET_LANGUAGES` | Comma-separated, **ordered** list: `"Python,JavaScript,Rust,Go,Solidity"` |

### Optional Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `SCAN_OUTPUT_DIR` | `.` (cwd) | Output directory for all generated files |
| `TARGET_ISSUE_FILE` | `target_issue.json` | **Tier 1**: Paid issue sink filename |
| `TARGET_REPO_FILE` | `target_repo.json` | **Tier 2**: Paid ecosystem sink filename |
| `TARGET_FRIENDLY_FILE` | `target.json` | **Tier 3**: Training Ground sink filename |
| `MIN_FRIENDLY_SCORE` | `7.0` | Minimum AI friendliness score (1–10) for Tier 3 qualification |
| `STAR_RANGE_MIN` | `50` | Lower bound of the star bucket grid |
| `STAR_RANGE_MAX` | `5000` | Upper bound of the star bucket grid |
| `MIN_QUALIFIED_REPOS` | `10` | Stop after N targets across all sinks |
| `AI_BATCH_SIZE` | `10` | Issues per concurrent AI batch |
| `DAEMON_MODE` | `false` | `"true"` for continuous daemon |
| `DAEMON_SLEEP_MINUTES` | `15` | Minutes between daemon cycles |

---

## 9. Persistence & File I/O

### `target_issue.json` (Tier 1 — Paid Issues)
- **Format**: JSON array of `TargetEntry` dicts where `entry_type == "issue"`
- **Key field**: `issue_url`
- **Write**: Atomic `tempfile + os.replace`
- **Override**: `TARGET_ISSUE_FILE` env var or `--target-issue-file` CLI arg

### `target_repo.json` (Tier 2 — Paid Ecosystems)
- **Format**: JSON array of `TargetEntry` dicts where `entry_type == "repo"`
- **Key field**: `issue_url` (macro repos use `{repo_url}#ecosystem`)
- **Write**: Atomic `tempfile + os.replace`, independent of Tier 1
- **Override**: `TARGET_REPO_FILE` env var or `--target-repo-file` CLI arg

### `target.json` (Tier 3 — Training Ground)
- **Format**: JSON array of `TargetEntry` dicts where `entry_type == "friendly"`
- **Key field**: `issue_url`
- **Content**: Repos with `friendliness_score >= MIN_FRIENDLY_SCORE`, `bounty_amount == "unknown"`
- **USD**: Deliberately excluded from all financial telemetry
- **Override**: `TARGET_FRIENDLY_FILE` env var or `--target-friendly-file` CLI arg

### Legacy migration (`target.json` as paid sink)
- On first `Scanner.__init__()`, if a legacy-format `target.json` exists (from pre-triple-sink versions):
  - Issues → written to `target_issue.json` (if not already present)
  - Repos  → written to `target_repo.json` (if not already present)
  - `target.json` renamed to `target.json.bak`

### `.scan_state.json`
- **Format**: `{ "current_lang_index": N, "current_star_max": M, "current_star_min": K }`
- **Write**: Atomic `tempfile + os.replace` on every `commit_and_advance()` call

### `scanned_history.json`
- **Format (v3)**: `{ "url": { "amount": "$X", "updated_at": "ISO", "verified": bool, "sink": "issue|repo|friendly" } }`
- **Migration**: Old list format and v2 dict format auto-migrated on first load
- **Purpose**:
  1. **Amnesia cure** — skip re-analysis of unchanged targets
  2. **HOT TARGET** — if `updated_at` advances, re-analyze with `old_amount` for price comparison
  3. **Cancellation detection** — if amount drops, log WARNING
  4. **Sink priority guard** — `sink` field prevents paid entries from being downgraded to friendly on rescan
- **Priority**: `issue (3) > repo (2) > friendly (1)` — downgrades silently discarded

---

## 10. Error Handling Hierarchy

```
GitHubClient
├── GitHubClientError (base)
│     └── GitHubRateLimitError
├── HTTP 429/403 → parse Retry-After / X-RateLimit-Reset / rateLimit.resetAt → sleep → retry
├── HTTP 500/502/503 → exponential backoff (BASE=2s, MAX=180s) + jitter → retry ×7
├── httpx.TimeoutException → backoff → retry
└── httpx.ConnectError → backoff → retry

MiniMaxAnalyzer
├── MiniMaxAnalyzerError (base)
│     └── MiniMaxNullChoicesError (API returned null choices — safety filter)
├── _parse_batch_verdicts() outer try/except
│     ├── JSON parse failure → skip item, log error
│     ├── friendliness_score invalid → fallback 0 (below threshold → gatekept)
│     └── ValidationError (pydantic) → _safe_fallback_verdict()
└── analyze_batch() retry logic (binary-split on failure)

Scanner
├── ScannerError (base)
├── Phase 1 failure (iteration 1) → raise ScannerError → main.py exits 2
├── Phase 1 failure (later) → break → finally: _flush_ai_queue(force=True)
├── Context fetch failure → logger.error, skip target (no crash)
├── _flush_ai_queue() AI batch completely failed → logger.error, continue
├── _atomic_merge_sink() failure → logger.CRITICAL (only that sink affected)
└── Sink priority guard failure → logger.debug, record discarded silently

main.py Exit Codes
├── 0   → Success
├── 1   → Configuration validation failed (ValidationError / ValueError)
├── 2   → ScannerError on first iteration
├── 3   → Unhandled exception
└── 130 → KeyboardInterrupt
```
