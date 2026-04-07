"""
Bounty Hunter Radar — Discovery Pipeline (Zero-Trust Edition)

Orchestrates the continuous or one-shot discovery of bounty issues and macro-ecosystems.
Five-phase pipeline with Zero-Trust verification at every layer:

  Phase 1 — Search (GitHub GraphQL)
  Phase 2 — Structural Hard Filters (pre-context)
  Phase 3 — Context Fetch + Authority Gate (post-context)
  Phase 4 — AI Verification (MiniMax dual-persona)
  Phase 5 — Absolute Gatekeeping + Atomic Write
"""

import concurrent.futures
import json
import logging
import os
import tempfile
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import List, Dict, Union, Any

from github_client import GitHubClient, GitHubClientError
from minimax_analyzer import MiniMaxAnalyzer, MiniMaxAnalyzerError
from models import (
    IssueContext,
    IssueData,
    MacroTargetData,
    MiniMaxVerdict,
    ScanConfig,
    ScanResult,
    TargetEntry,
    VERIFICATION_VERIFIED,
    VERIFICATION_UNVERIFIED,
    VERIFICATION_SUSPECTED,
)

logger = logging.getLogger("gitscan.scanner")


class ScannerError(Exception):
    """Base exception for scanner orchestration failures."""
    pass


class SearchSpaceSharder:
    """
    Stateful iterator that systematically shards the dimensions (Language x Star Range)
    to guarantee full coverage over time without being biased towards top-ranked repos.

    Star-bucket width adapts automatically to repo density:
      >= 5000 stars  → 50-star steps  (sparse high-star zone)
      >= 1000 stars  → 25-star steps  (moderate density)
       >= 500 stars  → 15-star steps  (higher density)
         < 500 stars → 10-star steps  (very dense low-star zone)

    Guarantees: No 0-width shards ever. Star range always descends (top-down).
    """
    MIN_STEP = 50  # Absolute minimum step size to prevent 0-width shards

    def __init__(self, config: ScanConfig, state_path: Path):
        self.config = config
        self.state_path = state_path
        self._initialize_state()
        self._load_state()
        self._validate_and_fix_state()

    def _initialize_state(self) -> None:
        """Set up fresh initial state for a new scan."""
        top_star = self.config.star_range_max
        step = max(self.MIN_STEP, self._step_for_tier(top_star))
        self.state = {
            "current_lang_index": 0,
            "current_star_max": top_star,
            "current_star_min": max(self.config.star_range_min, top_star - step + 1),
        }

    @staticmethod
    def _step_for_tier(star_max: int) -> int:
        """Return the appropriate bucket width for a given star ceiling."""
        if star_max >= 5000:
            return 50
        if star_max >= 2000:
            return 25
        if star_max >= 1000:
            return 15
        return 10

    def _load_state(self) -> None:
        """Load persisted state, migrating legacy field names."""
        if self.state_path.exists():
            try:
                data = json.loads(self.state_path.read_text())
                if isinstance(data, dict):
                    # Legacy field migrations
                    if "current_lang_idx" in data:
                        data["current_lang_index"] = data.pop("current_lang_idx")
                    if "current_star_high" in data:
                        data["current_star_max"] = data.pop("current_star_high")
                        data.pop("current_step", None)

                    # Recompute star_min from star_max if both present
                    if "current_star_max" in data and "current_star_min" in data:
                        loaded_max = data["current_star_max"]
                        step = max(self.MIN_STEP, self._step_for_tier(loaded_max))
                        data["current_star_min"] = max(
                            self.config.star_range_min,
                            loaded_max - step + 1
                        )

                    self.state.update(data)
            except Exception as e:
                logger.warning("Failed to load sharder state: %s — starting fresh", e)
                self._initialize_state()

    def _save_state(self) -> None:
        """Atomic state save via rename."""
        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile("w+", delete=False, dir=self.state_path.parent, prefix=".gitscan-tmp-") as tf:
                json.dump(self.state, tf, indent=2)
                tmp_name = tf.name
            os.replace(tmp_name, self.state_path)
        except Exception as e:
            logger.error("Failed to save sharder state: %s", e)
        finally:
            if tmp_name and os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except Exception:
                    pass

    def _validate_and_fix_state(self) -> None:
        """
        Bulletproof validation: ensures no 0-width shards and valid ranges.
        Called after init and state load. Fixes any corruption and detects
        config changes to automatically realign the cursor.

        Smart reset: If the entire saved range is completely outside the new
        config boundaries, discard the old state and re-initialize from scratch.
        """
        saved_star_min = self.state.get("current_star_min", self.config.star_range_min)
        saved_star_max = self.state.get("current_star_max", self.config.star_range_max)
        config_star_min = self.config.star_range_min
        config_star_max = self.config.star_range_max

        # ── Smart Reset Detection ─────────────────────────────────────────────
        # If the ENTIRE saved range is completely outside the new config boundaries,
        # discard the old state and re-initialize from scratch.
        # This handles the case when user changes config from e.g. 500-1000 to 5000-10000.
        if saved_star_max < config_star_min or saved_star_min > config_star_max:
            logger.warning(
                "⚠️ Config change detected. Saved range ★%d..%d is completely outside "
                "new config range ★%d..%d. Re-initializing from scratch.",
                saved_star_min, saved_star_max, config_star_min, config_star_max
            )
            self._initialize_state()
            return

        # ── Config Change Detection & Realignment ─────────────────────────────
        # If saved star_max is GREATER than new config.star_range_max,
        # force-reset cursor to the top of the new range.
        if saved_star_max > config_star_max:
            logger.warning(
                "⚠️ Config change detected. Re-aligning sharder star_max from %d to %d",
                saved_star_max, config_star_max
            )
            saved_star_max = config_star_max

        # If saved star_min is LESS than new config.star_range_min,
        # force-reset cursor to start from the top of the new range.
        if saved_star_min < config_star_min:
            logger.warning(
                "⚠️ Config change detected. Re-aligning sharder star_min from %d to %d",
                saved_star_min, config_star_min
            )
            saved_star_min = config_star_min

        # ── Apply aligned values ─────────────────────────────────────────────
        star_min = saved_star_min
        star_max = saved_star_max

        # Fix: if star_min >= star_max → 0-width shard → expand to minimum step
        if star_min >= star_max:
            logger.warning(
                "Corrupted shard detected (%d..%d). Fixing to minimum valid range.",
                star_min, star_max
            )
            star_max = star_min + self.MIN_STEP
            if star_max > config_star_max:
                star_max = config_star_max
            star_min = max(config_star_min, star_max - self.MIN_STEP + 1)
            self.state["current_star_max"] = star_max
            self.state["current_star_min"] = star_min

        # Fix: clamp star_max to config bounds
        if star_max > config_star_max:
            star_max = config_star_max
            self.state["current_star_max"] = star_max

        # Fix: ensure star_min is within config bounds
        if star_min < config_star_min:
            star_min = config_star_min
            self.state["current_star_min"] = star_min

        # Final 0-width check after all fixes
        if self.state["current_star_min"] >= self.state["current_star_max"]:
            self.state["current_star_min"] = max(
                config_star_min,
                self.state["current_star_max"] - self.MIN_STEP
            )

        logger.debug(
            "Shard validated: ★%d..%d (lang_idx=%d)",
            self.state["current_star_min"],
            self.state["current_star_max"],
            self.state.get("current_lang_index", 0)
        )

    def get_current_shard(self) -> tuple[str, int, int]:
        """Returns the current shard parameters without advancing."""
        idx = self.state.get("current_lang_index", 0) % len(self.config.target_languages)
        lang = self.config.target_languages[idx]

        sub_shards = self.state.get("sub_shards", [])
        if sub_shards and len(sub_shards[0]) == 2:
            return lang, sub_shards[0][0], sub_shards[0][1]

        return lang, self.state["current_star_min"], self.state["current_star_max"]

    def commit_and_advance(self, total_found: int) -> None:
        """
        Advances round-robin across languages, dropping star tier only after
        completing all languages. Sub-shards when density >= 1000 nodes.
        """
        # Handle sub-shards first
        sub_shards = self.state.get("sub_shards", [])
        if sub_shards and len(sub_shards) > 0:
            sub_shards.pop(0)
            if sub_shards:
                self.state["sub_shards"] = sub_shards
                self._save_state()
                return
            else:
                self.state.pop("sub_shards", None)

        # Sub-shard trigger: high density in current bucket
        cur_min = self.state["current_star_min"]
        cur_max = self.state["current_star_max"]
        if total_found >= 1000 and (cur_max - cur_min) >= 10:
            logger.info(
                "Search blind spot: %d+ nodes in ★%d..%d (%s). Sub-sharding...",
                total_found, cur_min, cur_max,
                self.config.target_languages[self.state.get("current_lang_index", 0) % len(self.config.target_languages)]
            )
            new_sub_shards = []
            temp_max = cur_max
            while temp_max >= cur_min:
                step = min(10, temp_max - cur_min + 1)
                temp_min = temp_max - step + 1
                if temp_min < cur_min:
                    temp_min = cur_min
                if temp_min <= temp_max and temp_min >= cur_min:
                    new_sub_shards.append([temp_min, temp_max])
                temp_max = temp_min - 1

            if new_sub_shards:
                self.state["sub_shards"] = new_sub_shards
                self._save_state()
                return

        # Advance language cursor
        nxt_lang_idx = self.state.get("current_lang_index", 0) + 1
        if nxt_lang_idx >= len(self.config.target_languages):
            nxt_lang_idx = 0
            # Compute next star tier (descending top-down)
            nxt_star_max = cur_min - 1

            if nxt_star_max < self.config.star_range_min:
                # Full scan complete — stop at bottom (no wrap-around)
                logger.info("All star tiers exhausted. Full scan complete.")
                self.state["current_star_max"] = self.config.star_range_min
                self.state["current_star_min"] = self.config.star_range_min
                self.state["current_lang_index"] = nxt_lang_idx
                self._save_state()
                return

            # Compute step for the tier we're entering
            step_size = max(self.MIN_STEP, self._step_for_tier(nxt_star_max))
            nxt_star_min = max(
                self.config.star_range_min,
                nxt_star_max - step_size + 1
            )

            # Final safeguard: prevent 0-width shards
            if nxt_star_min >= nxt_star_max:
                nxt_star_min = max(
                    self.config.star_range_min,
                    nxt_star_max - self.MIN_STEP
                )

            self.state["current_star_max"] = nxt_star_max
            self.state["current_star_min"] = nxt_star_min

        self.state["current_lang_index"] = nxt_lang_idx
        self._save_state()


class Scanner:
    """
    Main orchestration engine with Zero-Trust verification layer.
    Only targets that pass structural filters, authority gates, AND AI verification
    are written to target.json.
    """

    def __init__(self, config: ScanConfig) -> None:
        self._config = config
        self._github: GitHubClient
        self._minimax: MiniMaxAnalyzer

        self._target_results: List[TargetEntry] = []

        # Scanned history dict:
        # { "url": { "amount": "...", "updated_at": "...", "verified": bool } }
        self._scanned_history: Dict[str, dict] = {}
        self._load_scanned_history()

        state_path = Path(self._config.output_dir) / ".scan_state.json"
        self.sharder = SearchSpaceSharder(self._config, state_path)

        # Pending AI targets (Language-agnostic multi-batching)
        self._ai_pending_queue: List[Union[IssueContext, MacroTargetData]] = []
        self._ai_pending_tokens: int = 0
        self._start_time: float = time.time()
        self._last_flush_time: float = time.time()
        
        self._migrate_legacy_target_json()
        
        # Verify Sink Write Access
        for path in [self._config.resolved_issue_path, self._config.resolved_repo_path, self._config.resolved_friendly_path]:
            p = Path(path)
            if not p.exists():
                logger.info("Initializing empty sink: %s", p.name)
                try:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text("[\n]")
                except Exception as e:
                    logger.critical("CRITICAL: Cannot initialize sink %s: %s", p.name, e)

    def _migrate_legacy_target_json(self) -> None:
        """One-time migration from single target.json to dual sinks."""
        legacy_path = Path(self._config.output_dir) / "target.json"
        
        if not legacy_path.exists():
            return
            
        logger.info("Legacy target.json found. Migrating to dual sinks...")
        
        try:
            data = json.loads(legacy_path.read_bytes())
            if not isinstance(data, list):
                return
                
            issues = []
            repos = []
            
            # Legacy items usually lacked entry_type, or were strictly issue/repo.
            # If the file is all "friendly", it's the new sink, so do not migrate.
            has_legacy_items = False
            for item in data:
                e_type = item.get("entry_type")
                if e_type == "issue" or e_type is None:
                    issues.append(item)
                    has_legacy_items = True
                elif e_type == "repo":
                    repos.append(item)
                    has_legacy_items = True
                    
            if not has_legacy_items:
                logger.debug("target.json appears to be a pure Tier 3 sink or empty. Skipping migration.")
                return
                    
            if issues:
                issue_out = Path(self._config.resolved_issue_path)
                if not issue_out.exists():
                    issue_out.write_text(json.dumps(issues, indent=2))
                    
            if repos:
                repo_out = Path(self._config.resolved_repo_path)
                if not repo_out.exists():
                    repo_out.write_text(json.dumps(repos, indent=2))
                    
            backup_path = legacy_path.with_name(legacy_path.name + ".bak")
            legacy_path.rename(backup_path)
            logger.info("Legacy target.json successfully migrated and backed up to %s", backup_path.name)
        except Exception as exc:
            logger.error("Failed to migrate legacy target.json: %s", exc)

    def _load_scanned_history(self) -> None:
        """Load history to prevent duplicate AI burns and track HOT TARGET state."""
        history_path = Path(self._config.output_dir) / "scanned_history.json"
        if not history_path.exists():
            return
        try:
            raw = json.loads(history_path.read_bytes())
            if isinstance(raw, dict):
                self._scanned_history = raw
            elif isinstance(raw, list):
                # Migrate old list format → enriched dict format
                self._scanned_history = {
                    url: {"amount": "unknown", "updated_at": "", "verified": False}
                    for url in raw
                    if isinstance(url, str)
                }
        except Exception as exc:
            logger.warning("Failed to load scanned_history.json: %s", exc)

    def _save_scanned_history(self) -> None:
        history_path = Path(self._config.output_dir) / "scanned_history.json"
        temp_name = None
        try:
            with tempfile.NamedTemporaryFile("w+", delete=False, dir=history_path.parent, prefix=".gitscan-tmp-") as tf:
                json.dump(self._scanned_history, tf, indent=2)
                temp_name = tf.name
            os.replace(temp_name, history_path)
            temp_name = None  # Cleared on success so finally block ignores it
        except Exception as exc:
            logger.error("Failed to write scanned_history.json: %s", exc)
        finally:
            if temp_name and os.path.exists(temp_name):
                try:
                    os.remove(temp_name)
                except Exception:
                    pass

    def _record_scanned_target(
        self,
        url: str,
        amount: str = "unknown",
        updated_at: str = "",
        verified: bool = False,
        sink: str = "friendly",
    ) -> None:
        """
        Upsert a URL in the scanned history with sink priority enforcement.
        Priority: issue > repo > friendly — a URL that has been stored in a higher-priority
        sink must never be downgraded to a lower-priority sink on subsequent scans.

        Preserves the old amount for HOT TARGET comparison.
        If amount drops to 'unknown' or '0', this may indicate a bounty cancellation —
        log a WARNING so the operator can re-inspect the entry.
        """
        prev = self._scanned_history.get(url, {})
        prev_amount = prev.get("amount", "unknown")
        prev_sink = prev.get("sink", "friendly")

        # Sink priority guard: Issue > Repo > Friendly
        SINK_PRIORITY = {"issue": 3, "repo": 2, "friendly": 1}
        if SINK_PRIORITY.get(sink, 0) < SINK_PRIORITY.get(prev_sink, 0):
            logger.debug(
                "Amnesia guard: skipping sink downgrade for %s (%s → %s)",
                url, prev_sink, sink,
            )
            self._scanned_history[url]["updated_at"] = updated_at
            self._save_scanned_history()
            return

        # Bounty cancellation detection
        if prev_amount not in ("unknown", "0", "") and amount in ("unknown", "0", ""):
            logger.warning(
                "⚠️ BOUNTY CANCELLATION SUSPECTED: %s bounty dropped from %s → %s. "
                "Consider removing it from target files.",
                url,
                prev_amount,
                amount,
            )

        self._scanned_history[url] = {
            "amount": amount,
            "updated_at": updated_at,
            "verified": verified,
            "sink": sink,
        }
        self._save_scanned_history()

    # ── Main Pipeline ──────────────────────────────────────────────────────

    def run_scan(self) -> ScanResult:
        logger.info("=" * 72)
        logger.info("Bounty Hunter Radar v4.2 — The Autonomous Predator")
        logger.info("Config: languages=%s, ai_max_tokens=%d", self._config.target_languages, self._config.ai_max_tokens)
        logger.info("=" * 72)

        qualified_entries: List[TargetEntry] = []
        stats = {"candidates": 0, "hard_filtered": 0, "authority_rejected": 0, "analyzed": 0, "gatekept": 0}

        seen_urls: set[str] = set()
        max_iterations = float("inf") if self._config.continuous_mode else 10
        iteration = 0

        try:
            self._github = GitHubClient(self._config)
            self._minimax = MiniMaxAnalyzer(self._config)

            while (
                self._config.continuous_mode or len(qualified_entries) < self._config.min_qualified_repos
            ) and iteration < max_iterations:

                iteration += 1
                lang, star_min, star_max = self.sharder.get_current_shard()
                
                # Fixed 2-year window to ensure full scanning across small star bands
                now = datetime.now(timezone.utc)
                date_end = now.strftime("%Y-%m-%d")
                date_start = (now - timedelta(days=730)).strftime("%Y-%m-%d")

                logger.info(
                    "--- Iter %d/%s (Targets: %d/%d, Lang: %s, Stars: %d..%d) ---",
                    iteration,
                    int(max_iterations) if max_iterations != float("inf") else "∞",
                    len(qualified_entries),
                    self._config.min_qualified_repos,
                    lang, star_min, star_max,
                )

                # ── Phase 1: Search ──────────────────────────────────────
                try:
                    candidates, total_found = self._github.search_issues(
                        lang, star_min, star_max, date_start, date_end
                    )
                    macros = self._github.search_macro_ecosystems(
                        lang, star_min, star_max, date_start, date_end
                    )
                    friendly = self._github.search_friendly_repos(
                        lang, star_min, star_max, date_start, date_end
                    )
                except GitHubClientError as exc:
                    logger.error("Search failed: %s", exc)
                    if iteration == 1:
                        raise ScannerError(f"Search failed: {exc}") from exc
                    else:
                        break

                # Commit progress and selectively shrink/expand bucket
                self.sharder.commit_and_advance(total_found)

                # ── Deduplication + Amnesia Cure with HOT TARGET bypass ───────
                targets_to_process: List[Union[IssueData, MacroTargetData]] = []

                for item in candidates + macros + friendly:
                    url = (
                        item.issue_url
                        if isinstance(item, IssueData)
                        else item.repo_url + "#ecosystem"
                    )
                    if url in seen_urls:
                        continue
                    seen_urls.add(url)

                    if url in self._scanned_history:
                        hist_entry = self._scanned_history[url]
                        # Bug fix: entries missing 'sink' were recorded but never
                        # made it through AI analysis — always re-process them.
                        if "sink" in hist_entry:
                            history_updated = hist_entry.get("updated_at", "")
                            item_updated = item.updated_at or ""
                            if not item_updated or item_updated <= history_updated:
                                continue  # Already processed, no new activity
                        else:
                            logger.info(
                                "Re-processing %s (recorded in history but never analyzed — no sink field)",
                                url,
                            )
                    targets_to_process.append(item)

                stats["candidates"] += len(targets_to_process)

                if not targets_to_process:
                    logger.warning("No new/updated targets found in this iteration.")
                    continue

                # ── Phase 2: Structural Hard Filters (pre-context, no API) ────
                filtered_targets = []
                for t in targets_to_process:
                    passed, reason = t.passes_hard_filters()
                    if passed:
                        filtered_targets.append(t)
                    else:
                        logger.info(
                            "Dropped: Pre-context rejected [%s]: %s",
                            t.repo_name_with_owner if isinstance(t, MacroTargetData) else getattr(t, "issue_url", "?"),
                            reason,
                        )

                stats["hard_filtered"] += len(filtered_targets)

                if not filtered_targets:
                    logger.info("All candidates rejected by hard filters. Next iteration.")
                    continue

                # ── Phase 3: Context Fetch + Authority Gate ───────────────
                mixed_contexts: List[Union[IssueContext, MacroTargetData]] = []

                with concurrent.futures.ThreadPoolExecutor(max_workers=min(20, max(1, len(filtered_targets)))) as executor:
                    future_to_target = {}
                    for t in filtered_targets:
                        if isinstance(t, MacroTargetData):
                            mixed_contexts.append(t)
                        else:
                            future_to_target[executor.submit(self._github.fetch_issue_context, t)] = t

                    for future in concurrent.futures.as_completed(future_to_target):
                        try:
                            ctx = future.result()
                        except Exception as exc:
                            logger.error("Context fetch failed: %s", exc)
                            continue

                        # Post-context structural re-check
                        passed, reason = ctx.issue.passes_hard_filters()
                        if not passed:
                            logger.info("Dropped: Post-context rejected %s: %s", ctx.issue.issue_url, reason)
                            continue

                        # ── Authority Gate with Money-First Override ──────────────────────
                        # If issue body/title natively contains "bounty" or "reward" keywords,
                        # flag it for AI evaluation instead of relying on strict regex.
                        # AI is smarter than Regex — let it decide if it's real money.
                        force_paid_signal = (
                            "bounty" in (ctx.issue.body or "").lower() or
                            "reward" in (ctx.issue.body or "").lower() or
                            "bounty" in (ctx.issue.title or "").lower() or
                            "reward" in (ctx.issue.title or "").lower()
                        )
                        ctx.issue._force_paid_eval = force_paid_signal

                        auth_passed, auth_reason = ctx.issue.passes_authority_filters()
                        
                        # If authority gate fails BUT we have bounty/reward keywords,
                        # pass to AI for contextual evaluation instead of hard reject
                        if not auth_passed and force_paid_signal:
                            logger.info("Authority gate failed %s: %s — Force-paid-eval flagged (bounty/reward keywords found). Passing to AI.", ctx.issue.issue_url, auth_reason)
                            ctx.issue._force_unpaid = False  # Don't force unpaid, let AI decide
                        elif not auth_passed:
                            stats["authority_rejected"] += 1
                            logger.info("Dropped: Authority gate rejected %s: %s (Flagging unpaid, passing to AI for friendliness)", ctx.issue.issue_url, auth_reason)
                            ctx.issue._force_unpaid = True
                        else:
                            ctx.issue._force_unpaid = False

                        mixed_contexts.append(ctx)

                if not mixed_contexts:
                    continue

                # ── Phase 4: Token-Aware Batching & AI Verification ───────────
                for ctx in mixed_contexts:
                    tokens = ctx.estimate_tokens()
                    self._ai_pending_queue.append(ctx)
                    self._ai_pending_tokens += tokens
                    
                # Process if we've accumulated enough mixed-language targets
                is_warmup = (time.time() - self._start_time) < 1800
                # Warm-up: flush immediately when ANY target is found (was >= 5, never reached)
                should_flush_early = is_warmup and len(self._ai_pending_queue) >= 1
                # Time-based fallback: flush if 120+ seconds since last flush and queue has items
                time_since_flush = time.time() - self._last_flush_time
                should_flush_periodic = len(self._ai_pending_queue) >= 1 and time_since_flush >= 120

                if self._ai_pending_tokens >= self._config.ai_max_tokens:
                    logger.info("🔄 [BATCH] Token pool reached %d. Flushing batch...", self._ai_pending_tokens)
                    self._flush_ai_queue(qualified_entries, stats, force=False)
                    self._last_flush_time = time.time()
                elif should_flush_early:
                    logger.info("🚀 [WARM-UP] Flushing AI queue immediately (%d targets / %d tokens).",
                                len(self._ai_pending_queue), self._ai_pending_tokens)
                    self._flush_ai_queue(qualified_entries, stats, force=True)
                    self._last_flush_time = time.time()
                elif should_flush_periodic:
                    logger.info("⏰ [PERIODIC] Flushing AI queue (%.0fs since last flush, %d targets).",
                                time_since_flush, len(self._ai_pending_queue))
                    self._flush_ai_queue(qualified_entries, stats, force=True)
                    self._last_flush_time = time.time()

        finally:
            self._flush_ai_queue(qualified_entries, stats, force=True)

        logger.info(
            "Scan complete. Qualified: %d | Authority Rejected: %d | AI Gatekept: %d",
            len(qualified_entries),
            stats["authority_rejected"],
            stats["gatekept"],
        )

        return ScanResult(
            qualified=qualified_entries,
            total_candidates=stats["candidates"],
            survived_hard_filters=stats["hard_filtered"],
            analyzed_by_ai=stats["analyzed"],
            qualified_count=len(qualified_entries),
            gatekept_count=stats["gatekept"],
        )

    def _flush_ai_queue(self, qualified_entries: List[TargetEntry], stats: dict, force: bool = False) -> None:
        """Processes pending items in token-aware batches across language shards."""
        max_tokens = self._config.ai_max_tokens
        while self._ai_pending_queue and (force or self._ai_pending_tokens >= max_tokens):
            # Form one batch of up to ai_max_tokens tokens
            current_batch = []
            current_tokens = 0
            
            idx = 0
            while idx < len(self._ai_pending_queue):
                ctx = self._ai_pending_queue[idx]
                tokens = ctx.estimate_tokens()
                if current_batch and current_tokens + tokens > max_tokens:
                    break
                current_batch.append(ctx)
                current_tokens += tokens
                idx += 1
                
            self._ai_pending_queue = self._ai_pending_queue[idx:]
            self._ai_pending_tokens -= current_tokens
            if not self._ai_pending_queue:
                self._ai_pending_tokens = 0

            if current_batch:
                logger.info("Processing Mixed-Language Batch: %d Targets (%d Tokens)", len(current_batch), current_tokens)

                # Load repo URLs from target_repo.json for diamond target detection
                known_repos = set()
                try:
                    repo_path = Path(self._config.resolved_repo_path)
                    if repo_path.exists():
                        import json
                        repo_data = json.loads(repo_path.read_text())
                        for item in repo_data:
                            if "repo_url" in item:
                                known_repos.add(item["repo_url"])
                except Exception as e:
                    logger.warning("Could not read target_repo.json for diamond check: %s", e)

                stats["analyzed"] += len(current_batch)

                try:
                    verdicts_list = self._minimax.analyze_batch(current_batch)
                except Exception as exc:
                    logger.error("AI batch completely failed a retry logic: %s", exc)
                    continue

                verdicts = {v.target_url: v for v in verdicts_list}

                # ── Phase 5: Entry-Type-Based Sink Routing ──────────────
                for ctx in current_batch:
                    url = ctx.issue.issue_url if isinstance(ctx, IssueContext) else ctx.repo_url + "#ecosystem"
                    verdict = verdicts.get(url)

                    if not verdict:
                        logger.error("No verdict returned for %s", url)
                        continue

                    updated = ctx.issue.updated_at if isinstance(ctx, IssueContext) else ctx.updated_at
                    entry_type = verdict.entry_type or ("issue" if isinstance(ctx, IssueContext) else "repo")

                    # ── ENTRY_TYPE == "issue" → target_issue.json ────────────
                    if entry_type == "issue":
                        verification_status = verdict.verification_status or (
                            ctx.issue.determine_verification_status() if isinstance(ctx, IssueContext) else "UNVERIFIED"
                        )
                        is_verified = ctx.issue.bot_confirmed if isinstance(ctx, IssueContext) else False
                        self._record_scanned_target(
                            url, verdict.bounty_amount, updated or "",
                            verified=is_verified, sink="issue"
                        )
                        entry = self._create_target_entry(ctx, verdict, verification_status)
                        if entry.repo_url in known_repos:
                            entry.diamond_target = True
                        qualified_entries.append(entry)
                        self._target_results.append(entry)
                        diamond_icon = "💎 " if entry.diamond_target else ""
                        logger.info(
                            "✅ %s[ISSUE] [%s]: %s → %s",
                            diamond_icon, verification_status, url, verdict.bounty_amount,
                        )

                    # ── ENTRY_TYPE == "repo" → target_repo.json ──────────────
                    elif entry_type == "repo":
                        is_verified = False
                        macro_verification = (
                            VERIFICATION_VERIFIED
                            if (ctx.has_funding_yml and ctx.repo_funding.is_funded)
                            else VERIFICATION_UNVERIFIED
                        ) if isinstance(ctx, MacroTargetData) else verdict.verification_status or "UNVERIFIED"
                        self._record_scanned_target(
                            url, verdict.bounty_amount, updated or "",
                            verified=is_verified, sink="repo"
                        )
                        entry = self._create_target_entry(ctx, verdict, macro_verification)
                        qualified_entries.append(entry)
                        self._target_results.append(entry)
                        logger.info(
                            "✅ [REPO] [%s]: %s → %s",
                            macro_verification, url, verdict.bounty_amount,
                        )

                    # ── entry_type == "friendly" or SUSPECTED → target_friendly.json ──
                    else:
                        # PRIORITY GUARD: never downgrade URLs already in issue/repo sinks
                        prev_sink = self._scanned_history.get(url, {}).get("sink", "friendly")
                        if prev_sink in ("issue", "repo"):
                            logger.info(
                                "🛡️ [PRIORITY GUARD] Preventing downgrade of %s to friendly (was %s).",
                                url, prev_sink
                            )
                            hist_amount = self._scanned_history.get(url, {}).get("amount", "unknown")
                            self._record_scanned_target(
                                url, hist_amount, updated or "",
                                verified=False, sink=prev_sink
                            )
                            continue

                        # Gate: SUSPECTED with no bounty = gatekeep unless friendly threshold met
                        is_suspected = verdict.verification_status == "SUSPECTED"
                        has_bounty = verdict.bounty_amount and verdict.bounty_amount.lower() != "unknown"
                        min_score = self._config.min_friendly_score
                        # Default friendliness_score derived from verification_status if not present
                        derived_friendly = 8 if verdict.verification_status == "VERIFIED" else (
                            6 if verdict.verification_status == "UNVERIFIED" else 3
                        )
                        friendliness_score = derived_friendly

                        if (is_suspected and not has_bounty) or entry_type == "friendly":
                            if friendliness_score >= min_score:
                                self._record_scanned_target(
                                    url, "unknown", updated or "",
                                    verified=False, sink="friendly"
                                )
                                entry = self._create_target_entry(ctx, verdict, "FRIENDLY")
                                entry.entry_type = "friendly"
                                qualified_entries.append(entry)
                                self._target_results.append(entry)
                                logger.info(
                                    "🤝 [FRIENDLY] score=%d/%d: %s",
                                    friendliness_score, min_score, url,
                                )
                            else:
                                stats["gatekept"] += 1
                                logger.debug(
                                    "Gatekept (suspicious/unpaid, friendliness %d/%.1f): %s",
                                    friendliness_score, min_score, url,
                                )
                                self._record_scanned_target(
                                    url, "unknown", updated or "", verified=False, sink="friendly"
                                )
                                continue

                    if not self._config.dry_run:
                        self._safe_write_triple_sinks()

    def _create_target_entry(
        self,
        ctx: Union[IssueContext, MacroTargetData],
        verdict: MiniMaxVerdict,
        verification_status: str,
    ) -> TargetEntry:
        # Use language from verdict (AI-assessed, lowercase) with ctx fallback
        raw_language = verdict.language or (
            ctx.issue.language if isinstance(ctx, IssueContext) else ctx.language
        ) or "unknown"
        language_lower = raw_language.lower()

        # Parse issue_info JSON string into structured dict
        issue_info: Dict[str, Any] | None = None
        if verdict.issue_info and verdict.issue_info.strip():
            try:
                issue_info = json.loads(verdict.issue_info)
            except json.JSONDecodeError:
                issue_info = None

        if isinstance(ctx, IssueContext):
            entry = TargetEntry(
                entry_type=verdict.entry_type or "issue",
                issue_url=ctx.issue.issue_url,
                repo_url=ctx.issue.repo_url,
                language=language_lower,
                bounty_amount=verdict.bounty_amount,
                repo_fund_status=ctx.issue.repo_funding.repo_fund_status,
                issue_info=issue_info,
                verification_status=verdict.verification_status or verification_status,
            )
        else:
            entry = TargetEntry(
                entry_type=verdict.entry_type or "repo",
                issue_url=ctx.repo_url + "#ecosystem",
                repo_url=ctx.repo_url,
                language=language_lower,
                bounty_amount=verdict.bounty_amount,
                repo_fund_status=ctx.repo_funding.repo_fund_status,
                issue_info=None,   # repos have no per-issue info
                verification_status=verdict.verification_status or verification_status,
            )
        # V4.2: Sync target alias with repo_url for backward compatibility
        entry.target = entry.repo_url
        return entry

    def _safe_write_triple_sinks(self) -> None:
        """Atomically merge new results into their respective triple sinks, deduplicated by issue_url."""
        issues_to_merge = [t.model_dump() for t in self._target_results if t.entry_type == "issue"]
        repos_to_merge = [t.model_dump() for t in self._target_results if t.entry_type == "repo"]
        friendly_to_merge = [t.model_dump() for t in self._target_results if t.entry_type == "friendly"]

        self._atomic_merge_sink(Path(self._config.resolved_issue_path), issues_to_merge)
        self._atomic_merge_sink(Path(self._config.resolved_repo_path), repos_to_merge)
        self._atomic_merge_sink(Path(self._config.resolved_friendly_path), friendly_to_merge)

    def _atomic_merge_sink(self, path: Path, new_data: List[dict]) -> None:
        if not new_data:
            return

        existing: List[dict] = []
        if path.exists():
            try:
                existing = json.loads(path.read_bytes())
                if not isinstance(existing, list):
                    existing = []
            except Exception:
                pass

        merged_dict: Dict[str, dict] = {}
        for item in existing:
            key = item.get("issue_url") or item.get("repo_url") or item.get("target")
            if key:
                merged_dict[key] = item
        for item in new_data:
            key = item.get("issue_url") or item.get("repo_url") or item.get("target")
            if key:
                merged_dict[key] = item

        final_list = list(merged_dict.values())

        logger.info(f"💾 ATTEMPTING WRITE: {path.name} with {len(final_list)} items")

        # V4.2: Windows-safe atomic write with retry logic
        temp_name = None
        max_retries = 3
        for attempt in range(max_retries):
            try:
                with tempfile.NamedTemporaryFile("w+", delete=False, dir=path.parent, prefix=".gitscan-tmp-") as tf:
                    try:
                        json.dump(final_list, tf, indent=2)
                    except PermissionError as pe:
                        logger.error("[SINK] PermissionError during json.dump: %s", pe)
                        raise
                    tf.flush()
                    os.fsync(tf.fileno())  # Ensure data is written to disk
                    temp_name = tf.name
                # On Windows, try to remove target first to avoid file lock issues
                if os.name == 'nt' and path.exists():
                    try:
                        os.remove(path)
                    except PermissionError:
                        # File might be locked, wait and retry
                        time.sleep(0.5)
                        try:
                            os.remove(path)
                        except PermissionError:
                            pass  # Will try os.replace anyway
                os.replace(temp_name, path)
                temp_name = None
                logger.info(f"✅ WRITE SUCCESS: {path.name}")
                return  # Success
            except Exception as exc:
                logger.warning("[SINK] Attempt %d/%d failed to write %s: %s", attempt + 1, max_retries, path.name, exc)
                if temp_name and os.path.exists(temp_name):
                    try:
                        os.remove(temp_name)
                    except Exception:
                        pass
                if attempt == max_retries - 1:
                    # Final fallback: try shutil.copyfile to backup then overwrite
                    try:
                        import shutil
                        backup_path = path.parent / f"{path.stem}-backup{path.suffix}"
                        try:
                            shutil.copyfile(path, backup_path)
                            logger.warning("[SINK] Backup created at %s", backup_path)
                        except Exception:
                            pass
                        path.write_text(json.dumps(final_list, indent=2), encoding='utf-8')
                        logger.warning("[SINK] -> %s written directly (non-atomic fallback) with %d entries.", path.name, len(final_list))
                    except Exception as final_exc:
                        logger.critical("CRITICAL: All write attempts failed for %s: %s", path.name, final_exc)
                else:
                    time.sleep(0.5)  # Wait before retry
