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
from typing import List, Dict, Union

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
    """
    def __init__(self, config: ScanConfig, state_path: Path):
        self.config = config
        self.state_path = state_path
        initial_step = self._step_for_tier(config.star_range_max)
        self.state = {
            "current_lang_index": 0,
            "current_star_max": config.star_range_max,
            "current_star_min": max(config.star_range_min, config.star_range_max - initial_step + 1)
        }
        self._load_state()

    @staticmethod
    def _step_for_tier(star_max: int) -> int:
        """Return the appropriate bucket width for a given star ceiling."""
        if star_max >= 5000:
            return 50
        if star_max >= 1000:
            return 25
        if star_max >= 500:
            return 15
        return 10

    def _load_state(self) -> None:
        if self.state_path.exists():
            try:
                data = json.loads(self.state_path.read_text())
                if isinstance(data, dict):
                    if "current_lang_idx" in data:
                        data["current_lang_index"] = data.pop("current_lang_idx")
                    if "current_star_high" in data:
                        data["current_star_max"] = data.pop("current_star_high")
                        loaded_star_max = data["current_star_max"]
                        data.pop("current_step", None)
                        step = self._step_for_tier(loaded_star_max)
                        data["current_star_min"] = max(self.config.star_range_min, loaded_star_max - step + 1)
                    self.state.update(data)
            except Exception as e:
                logger.warning("Failed to load sharder state: %s", e)

    def _save_state(self) -> None:
        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile("w+", delete=False, dir=self.state_path.parent, prefix=".gitscan-tmp-") as tf:
                json.dump(self.state, tf, indent=2)
                tmp_name = tf.name
            os.replace(tmp_name, self.state_path)
            tmp_name = None
        except Exception as e:
            logger.error("Failed to save sharder state: %s", e)
        finally:
            if tmp_name and os.path.exists(tmp_name):
                try: os.remove(tmp_name)
                except Exception: pass

    def get_current_shard(self) -> tuple[str, int, int]:
        """Returns the current shard parameters without advancing."""
        idx = self.state.get("current_lang_index", 0) % len(self.config.target_languages)
        lang = self.config.target_languages[idx]
        
        sub_shards = self.state.get("sub_shards", [])
        if sub_shards:
            return lang, sub_shards[0][0], sub_shards[0][1]

        star_min = self.state.get("current_star_min", self.config.star_range_min)
        star_max = self.state.get("current_star_max", self.config.star_range_max)
        return lang, star_min, star_max

    def commit_and_advance(self, total_found: int) -> None:
        """Advances the round-robin language cursor, dropping star tier only when completing all languages.
        The step size for the NEXT tier is determined adaptively based on that tier's star_max.
        If the current bucket returned >= 1000 nodes, it engages Sub-Shard mode to divide the bucket.
        """
        sub_shards = self.state.get("sub_shards", [])
        if sub_shards:
            sub_shards.pop(0)
            self.state["sub_shards"] = sub_shards
            if sub_shards:
                self._save_state()
                return  # Stay in sub-shard mode
            else:
                self.state.pop("sub_shards", None)
                # Sub-shards exhausted; proceed to advance language
        else:
            cur_min = self.state.get("current_star_min", self.config.star_range_min)
            cur_max = self.state.get("current_star_max", self.config.star_range_max)
            if total_found >= 1000 and (cur_max - cur_min) > 9:
                logger.info("Search blind spot detected! (1000+ nodes in %s ★%d..%d). Engaging Sub-Shard mode.", 
                            self.config.target_languages[self.state.get("current_lang_index", 0) % len(self.config.target_languages)], cur_min, cur_max)
                new_sub_shards = []
                temp_max = cur_max
                while temp_max >= cur_min:
                    temp_min = max(cur_min, temp_max - 9)
                    new_sub_shards.append([temp_min, temp_max])
                    temp_max = temp_min - 1
                self.state["sub_shards"] = new_sub_shards
                self._save_state()
                return  # Start processing sub-shards on next iter

        if total_found > 100:
            logger.info("Density high (%d issues in %s).", total_found, self.get_current_shard()[0])

        nxt_lang_idx = (self.state.get("current_lang_index", 0) + 1)

        if nxt_lang_idx >= len(self.config.target_languages):
            nxt_lang_idx = 0
            # Compute next tier boundary
            nxt_star_max = self.state["current_star_min"] - 1

            if nxt_star_max < self.config.star_range_min:
                # Full grid exhausted — wrap back to the top
                nxt_star_max = self.config.star_range_max

            # Adaptive step: computed for the tier we are ENTERING
            step_size = self._step_for_tier(nxt_star_max)
            nxt_star_min = max(self.config.star_range_min, nxt_star_max - step_size + 1)

            self.state["current_star_max"] = nxt_star_max
            self.state["current_star_min"] = nxt_star_min

            logger.debug(
                "Star tier advance: ★%d..%d (step=%d)",
                nxt_star_min, nxt_star_max, step_size,
            )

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
        
        self._migrate_legacy_target_json()

    # ── State Management ───────────────────────────────────────────────────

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
        logger.info("Bounty Hunter Radar v2.0 — Zero-Trust Dual-Target Discovery")
        logger.info("Config: languages=%s, ai_batch_size=%d", self._config.target_languages, self._config.ai_batch_size)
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

                # ── Phase 1: Dual Search ──────────────────────────────────────
                try:
                    candidates, total_found = self._github.search_issues(
                        lang, star_min, star_max, date_start, date_end
                    )
                    macros = self._github.search_macro_ecosystems(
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

                for item in candidates + macros:
                    url = (
                        item.issue_url
                        if isinstance(item, IssueData)
                        else item.repo_url + "#ecosystem"
                    )
                    if url in seen_urls:
                        continue
                    seen_urls.add(url)

                    if url in self._scanned_history:
                        history_updated = self._scanned_history[url].get("updated_at", "")
                        item_updated = item.updated_at or ""
                        if not item_updated or item_updated <= history_updated:
                            continue  # Already processed, no new activity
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
                        logger.debug(
                            "Pre-context rejected [%s]: %s",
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
                            logger.debug("Post-context rejected %s: %s", ctx.issue.issue_url, reason)
                            continue

                        # Phase 1: Authority Gate
                        auth_passed, auth_reason = ctx.issue.passes_authority_filters()
                        if not auth_passed:
                            stats["authority_rejected"] += 1
                            logger.info("Authority gate rejected %s: %s (Flagging unpaid, passing to AI for friendliness)", ctx.issue.issue_url, auth_reason)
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
                should_flush_early = is_warmup and len(self._ai_pending_queue) >= 5

                if self._ai_pending_tokens >= 45000:
                    logger.info("Language-agnostic token pool reached %d. Flushing batch...", self._ai_pending_tokens)
                    self._flush_ai_queue(qualified_entries, stats, force=False)
                elif should_flush_early:
                    logger.info("Warm-up phase: flushing AI queue early (%d targets).", len(self._ai_pending_queue))
                    self._flush_ai_queue(qualified_entries, stats, force=True)
                
                # End of shard persistent forcing
                if self._ai_pending_queue:
                    logger.info("End of shard. Force flushing %d tokens.", self._ai_pending_tokens)
                    self._flush_ai_queue(qualified_entries, stats, force=True)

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
        while self._ai_pending_queue and (force or self._ai_pending_tokens >= 45000):
            # Form one batch of up to 45000 tokens
            current_batch = []
            current_tokens = 0
            
            idx = 0
            while idx < len(self._ai_pending_queue):
                ctx = self._ai_pending_queue[idx]
                tokens = ctx.estimate_tokens()
                if current_batch and current_tokens + tokens > 45000:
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

                for item in current_batch:
                    url = item.issue.issue_url if isinstance(item, IssueContext) else item.repo_url + "#ecosystem"
                    updated = item.issue.updated_at if isinstance(item, IssueContext) else item.updated_at
                    hist_amount = self._scanned_history.get(url, {}).get("amount", "unknown")
                    self._record_scanned_target(url, hist_amount, updated or "")

                stats["analyzed"] += len(current_batch)

                try:
                    verdicts_list = self._minimax.analyze_batch(current_batch)
                except Exception as exc:
                    logger.error("AI batch completely failed a retry logic: %s", exc)
                    continue

                verdicts = {v.target_url: v for v in verdicts_list}

                # ── Phase 5: Tiered Gatekeeper + Atomic Write ──────────────
                for ctx in current_batch:
                    url = ctx.issue.issue_url if isinstance(ctx, IssueContext) else ctx.repo_url + "#ecosystem"
                    verdict = verdicts.get(url)

                    if not verdict:
                        logger.error("No verdict returned for %s", url)
                        continue

                    updated = ctx.issue.updated_at if isinstance(ctx, IssueContext) else ctx.updated_at
                    is_issue_ctx = isinstance(ctx, IssueContext)
                    
                    if is_issue_ctx and getattr(ctx.issue, "_force_unpaid", False):
                        verdict.is_paid_bounty = False

                    # ── TIER 1: Paid Issue Bounty ─────────────────────────────
                    # If money is confirmed → route to target_issue.json. Friendliness irrelevant.
                    if verdict.is_paid_bounty and is_issue_ctx:
                        verification_status = ctx.issue.determine_verification_status()
                        is_verified = ctx.issue.bot_confirmed
                        self._record_scanned_target(
                            url, verdict.bounty_amount, updated or "",
                            verified=is_verified, sink="issue"
                        )
                        entry = self._create_target_entry(ctx, verdict, verification_status)
                        entry.entry_type = "issue"
                        if entry.repo_url in known_repos:
                            entry.diamond_target = True
                        qualified_entries.append(entry)
                        self._target_results.append(entry)
                        diamond_icon = "💎 " if getattr(entry, "diamond_target", False) else ""
                        logger.info(
                            "✅ %s[TIER-1 BOUNTY] [%s]: %s → %s (%s)",
                            diamond_icon, verification_status, url, verdict.bounty_amount, verdict.priority_score,
                        )

                    # ── TIER 2: Paid Ecosystem / Grant ───────────────────────
                    # If the fund exists → route to target_repo.json. Friendliness irrelevant.
                    elif verdict.is_paid_bounty and not is_issue_ctx:
                        is_verified = False
                        verification_status = (
                            VERIFICATION_VERIFIED
                            if (ctx.has_funding_yml and ctx.repo_funding.is_funded)
                            else VERIFICATION_UNVERIFIED
                        )
                        self._record_scanned_target(
                            url, verdict.bounty_amount, updated or "",
                            verified=is_verified, sink="repo"
                        )
                        entry = self._create_target_entry(ctx, verdict, verification_status)
                        entry.entry_type = "repo"
                        qualified_entries.append(entry)
                        self._target_results.append(entry)
                        logger.info(
                            "✅ [TIER-2 ECOSYSTEM]: %s → %s (%s)",
                            url, verdict.bounty_amount, verdict.priority_score,
                        )

                    # ── TIER 3: Friendly Training Ground ─────────────────────
                    # No money → STRICT filter. Only high-quality welcoming repos pass.
                    elif not verdict.is_paid_bounty:
                        # ── PRIORITY GUARD ──
                        # If a URL has already been written to target_issue.json or target_repo.json
                        # it will never be moved to target_friendly.json in subsequent scans.
                        prev_sink = self._scanned_history.get(url, {}).get("sink", "friendly")
                        if prev_sink in ("issue", "repo"):
                            logger.info(
                                "🛡️ [PRIORITY GUARD] Preventing downgrade of %s to friendly (was %s).",
                                url, prev_sink
                            )
                            continue

                        min_score = self._config.min_friendly_score
                        if verdict.friendliness_score >= min_score:
                            self._record_scanned_target(
                                url, "unknown", updated or "",
                                verified=False, sink="friendly"
                            )
                            entry = self._create_target_entry(ctx, verdict, "FRIENDLY")
                            entry.entry_type = "friendly"
                            qualified_entries.append(entry)
                            self._target_results.append(entry)
                            logger.info(
                                "🤝 [TIER-3 FRIENDLY] score=%.1f/%.1f: %s (%s)",
                                verdict.friendliness_score, min_score, url, verdict.ai_policy,
                            )
                        else:
                            stats["gatekept"] += 1
                            logger.debug(
                                "Gatekept (no bounty, low friendliness %.1f/%.1f): %s",
                                verdict.friendliness_score, min_score, url,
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
        if isinstance(ctx, IssueContext):
            return TargetEntry(
                entry_type="issue",
                issue_url=ctx.issue.issue_url,
                repo_url=ctx.issue.repo_url,
                language=ctx.issue.language or "unknown",
                stars=ctx.issue.stars,
                bounty_amount=verdict.bounty_amount,
                repo_fund_status=ctx.issue.repo_funding.repo_fund_status,
                priority_score=verdict.priority_score,
                roi_summary=verdict.roi_summary,
                issue_difficulty=verdict.issue_difficulty,
                issue_info=verdict.issue_info,
                friendliness_score=verdict.friendliness_score,
                ai_policy=verdict.ai_policy,
                verification_status=verification_status,
            )
        else:
            return TargetEntry(
                entry_type="repo",
                issue_url=ctx.repo_url + "#ecosystem",
                repo_url=ctx.repo_url,
                language=ctx.language or "unknown",
                stars=ctx.stars,
                bounty_amount=verdict.bounty_amount,
                repo_fund_status=ctx.repo_funding.repo_fund_status,
                priority_score=verdict.priority_score,
                roi_summary=verdict.roi_summary,
                issue_difficulty=1,
                issue_info=verdict.issue_info,
                friendliness_score=verdict.friendliness_score,
                ai_policy=verdict.ai_policy,
                verification_status=verification_status,
            )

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

        merged_dict: Dict[str, dict] = {item["issue_url"]: item for item in existing}
        for item in new_data:
            merged_dict[item["issue_url"]] = item

        final_list = list(merged_dict.values())

        temp_name = None
        try:
            with tempfile.NamedTemporaryFile("w+", delete=False, dir=path.parent, prefix=".gitscan-tmp-") as tf:
                json.dump(final_list, tf, indent=2)
                temp_name = tf.name
            os.replace(temp_name, path)
            temp_name = None
            logger.debug("[SINK] -> %s atomically updated with %d entries.", path.name, len(final_list))
        except Exception as exc:
            logger.critical("CRITICAL: Failed to write %s: %s", path.name, exc)
        finally:
            if temp_name and os.path.exists(temp_name):
                try:
                    os.remove(temp_name)
                except Exception:
                    pass
