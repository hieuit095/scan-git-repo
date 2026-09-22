"""
Bounty Hunter Radar — Ecosystem Due Diligence Pipeline

Orchestrates continuous or one-shot discovery of legitimate ecosystem funds,
grants, and structured contributor payout programs.

Pipeline:
  Phase 1 — Search (GitHub GraphQL): macro ecosystem search only
  Phase 2 — Structural Hard Filters (repo_value_score >= 2 AND merge_rate >= 0.15)
  Phase 3 — AI Due Diligence (MiniMax): batch analysis for legitimacy and ROI
  Phase 4 — Single Sink Write: target_repo.json
"""

import concurrent.futures
import json
import logging
import os
import tempfile
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import List, Dict, Any

from github_client import GitHubClient, GitHubClientError
from ai_orchestrator import AIOrchestrator
from models import (
    MacroTargetData,
    AIVerdict,
    ScanConfig,
    ScanResult,
    TargetEntry,
    VERIFICATION_VERIFIED,
    VERIFICATION_UNVERIFIED,
    VERIFICATION_SUSPECTED,
    finalize_verdict,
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
      >= 2000 stars  → 25-star steps  (moderate density)
      >= 1000 stars  → 15-star steps  (higher density)
         < 500 stars → 10-star steps  (very dense low-star zone)

    Guarantees: No 0-width shards ever. Star range always descends (top-down).
    """
    MIN_STEP = 10  # Absolute minimum step size to prevent 0-width shards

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

                    # Recompute star_min from star_max if it's missing
                    if "current_star_max" in data and "current_star_min" not in data:
                        loaded_max = data["current_star_max"]
                        step = max(self.MIN_STEP, self._step_for_tier(loaded_max))
                        data["current_star_min"] = max(
                            self.config.star_range_min,
                            loaded_max - step + 1
                        )
                        if data["current_star_min"] > loaded_max:
                            data["current_star_min"] = loaded_max

                    self.state.update(data)
            except Exception as e:
                logger.warning("Failed to load sharder state: %s — starting fresh", e)
                self._initialize_state()

    def _save_state(self) -> None:
        """Atomic state save via rename."""
        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile("w+", delete=False, dir=self.state_path.parent, prefix=".gitscan-tmp-", encoding="utf-8") as tf:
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
        """
        saved_star_min = self.state.get("current_star_min", self.config.star_range_min)
        saved_star_max = self.state.get("current_star_max", self.config.star_range_max)
        config_star_min = self.config.star_range_min
        config_star_max = self.config.star_range_max

        if saved_star_max < config_star_min or saved_star_min > config_star_max:
            logger.warning(
                "⚠️ Config change detected. Saved range ★%d..%d is completely outside "
                "new config range ★%d..%d. Re-initializing from scratch.",
                saved_star_min, saved_star_max, config_star_min, config_star_max
            )
            self._initialize_state()
            return

        if saved_star_max > config_star_max:
            saved_star_max = config_star_max

        if saved_star_min < config_star_min:
            saved_star_min = config_star_min

        star_min = saved_star_min
        star_max = saved_star_max

        if star_min >= star_max:
            star_max = star_min + self.MIN_STEP
            if star_max > config_star_max:
                star_max = config_star_max
            star_min = max(config_star_min, star_max - self.MIN_STEP + 1)
            self.state["current_star_max"] = star_max
            self.state["current_star_min"] = star_min

        if star_max > config_star_max:
            star_max = config_star_max
            self.state["current_star_max"] = star_max

        if star_min < config_star_min:
            star_min = config_star_min
            self.state["current_star_min"] = star_min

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
            # Drop to the tier immediately below the current shard.
            # current_star_max = current_star_min - 1 ensures the new shard
            # is exactly adjacent (no overlap) and no zero-width ranges.
            nxt_star_max = cur_min - 1

            if nxt_star_max < self.config.star_range_min:
                logger.info("All star tiers exhausted. Full scan complete.")
                self.state["current_star_max"] = self.config.star_range_min
                self.state["current_star_min"] = self.config.star_range_min
                self.state["current_lang_index"] = nxt_lang_idx
                self._save_state()
                return

            # Determine step from the new star_max (the ceiling of the tier we
            # are descending into), then compute the floor of that tier.
            step_size = max(self.MIN_STEP, self._step_for_tier(nxt_star_max))
            nxt_star_min = max(self.config.star_range_min, nxt_star_max - step_size + 1)

            if nxt_star_min > nxt_star_max: # Critical safety
                nxt_star_min = nxt_star_max

            self.state["current_star_max"] = nxt_star_max
            self.state["current_star_min"] = nxt_star_min

        self.state["current_lang_index"] = nxt_lang_idx
        self._save_state()


class Scanner:
    """
    Ecosystem Due Diligence Engine.
    Only macro-targets (ecosystem funds/grants) that pass structural filters
    AND AI verification are written to target_repo.json.
    """

    def __init__(self, config: ScanConfig) -> None:
        self._config = config
        self._github: GitHubClient
        self._minimax: MiniMaxAnalyzer

        self._target_results: List[TargetEntry] = []
        self._suspected_review: List[TargetEntry] = []

        # Scanned history dict — simplified for ecosystem-only:
        # { "repo_url": { "updated_at": "..." } }
        self._scanned_history: Dict[str, dict] = {}
        self._load_scanned_history()

        state_path = Path(self._config.output_dir) / ".scan_state.json"
        self.sharder = SearchSpaceSharder(self._config, state_path)

        # Pending AI targets — macro ecosystems only
        self._ai_pending_queue: List[MacroTargetData] = []
        self._ai_pending_tokens: int = 0
        self._start_time: float = time.time()
        self._last_flush_time: float = time.time()

        # Verify sink write access
        sink_path = Path(self._config.resolved_repo_path)
        if not sink_path.exists():
            logger.info("Initializing empty sink: %s", sink_path.name)
            try:
                sink_path.parent.mkdir(parents=True, exist_ok=True)
                sink_path.write_text("[\n]")
            except Exception as e:
                logger.critical("CRITICAL: Cannot initialize sink %s: %s", sink_path.name, e)

    def _load_scanned_history(self) -> None:
        """Load history to prevent duplicate AI burns."""
        history_path = Path(self._config.output_dir) / "scanned_history.json"
        if not history_path.exists():
            return
        try:
            raw = json.loads(history_path.read_bytes())
            if isinstance(raw, dict):
                self._scanned_history = raw
            elif isinstance(raw, list):
                # Migrate old list format → simplified dict
                self._scanned_history = {
                    url: {"updated_at": ""}
                    for url in raw
                    if isinstance(url, str)
                }
        except Exception as exc:
            logger.warning("Failed to load scanned_history.json: %s", exc)

    def _save_scanned_history(self) -> None:
        history_path = Path(self._config.output_dir) / "scanned_history.json"
        temp_name = None
        try:
            with tempfile.NamedTemporaryFile("w+", delete=False, dir=history_path.parent, prefix=".gitscan-tmp-", encoding="utf-8") as tf:
                json.dump(self._scanned_history, tf, indent=2)
                temp_name = tf.name
            os.replace(temp_name, history_path)
            temp_name = None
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
        repo_url: str,
        updated_at: str = "",
        verification_status: str = "NONE",
        requires_deep_review: bool = False,
    ) -> None:
        """Record a repo URL in scanned history with classification outcome (Task 1)."""
        self._scanned_history[repo_url] = {
            "updated_at": updated_at,
            "repo_url": repo_url,
            "verification_status": verification_status,
            "requires_deep_review": requires_deep_review,
            "last_scanned_at": datetime.now(timezone.utc).isoformat(),
        }
        self._save_scanned_history()

    # ── Main Pipeline ──────────────────────────────────────────────────────

    def run_scan(self) -> ScanResult:
        logger.info("=" * 72)
        logger.info("Ecosystem Due Diligence Radar v5.0")
        logger.info("Config: languages=%s, ai_max_tokens=%d", self._config.target_languages, self._config.ai_max_tokens)
        logger.info("=" * 72)

        qualified_entries: List[TargetEntry] = []
        stats = {"candidates": 0, "hard_filtered": 0, "analyzed": 0}

        seen_urls: set[str] = set()
        max_iterations = float("inf") if self._config.continuous_mode else 10
        iteration = 0

        try:
            self._github = GitHubClient(self._config)
            self.ai_orchestrator = AIOrchestrator(self._config)

            while (
                self._config.continuous_mode or len(qualified_entries) < self._config.min_qualified_repos
            ) and iteration < max_iterations:

                iteration += 1
                lang, star_min, star_max = self.sharder.get_current_shard()

                # Fixed 2-year window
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

                # ── Phase 1: Macro Ecosystem Search Only ─────────────────────
                try:
                    macros = self._github.search_macro_ecosystems(
                        lang, star_min, star_max, date_start, date_end
                    )
                    total_found = len(macros)
                except GitHubClientError as exc:
                    logger.error("Search failed: %s", exc)
                    if iteration == 1:
                        raise ScannerError(f"Search failed: {exc}") from exc
                    else:
                        break

                # Commit progress
                self.sharder.commit_and_advance(total_found)

                # ── Deduplication + Re-process logic ─────────────────────────
                targets_to_process: List[MacroTargetData] = []

                for item in macros:
                    url = item.repo_url
                    if url in seen_urls:
                        continue
                    seen_urls.add(url)

                    if url in self._scanned_history:
                        hist_entry = self._scanned_history[url]
                        h_status = hist_entry.get("verification_status", "")
                        h_review = hist_entry.get("requires_deep_review", False)

                        # Phase 2.6 Task 1: SUSPECTED or requires_deep_review targets must NOT receive long 30-day skip!
                        if h_status == VERIFICATION_SUSPECTED or h_review:
                            last_scanned = hist_entry.get("last_scanned_at", "")
                            review_ttl = getattr(self._config, "review_retry_ttl_seconds", 3600)
                            if last_scanned and review_ttl > 0:
                                try:
                                    s_dt = datetime.fromisoformat(last_scanned.replace("Z", "+00:00"))
                                    now_dt = datetime.now(timezone.utc)
                                    if (now_dt - s_dt).total_seconds() < review_ttl:
                                        continue
                                except ValueError:
                                    pass
                            # Beyond review_ttl (or if review_ttl == 0), do NOT skip! Eligible for review/re-scan.
                        else:
                            history_updated = hist_entry.get("updated_at", "")
                            item_updated = item.updated_at or ""
                            
                            if item_updated and history_updated:
                                try:
                                    h_dt = datetime.fromisoformat(history_updated.replace("Z", "+00:00"))
                                    i_dt = datetime.fromisoformat(item_updated.replace("Z", "+00:00"))
                                    if (i_dt - h_dt).total_seconds() < 30 * 86400:
                                        continue
                                except ValueError:
                                    if item_updated <= history_updated:
                                        continue
                            elif item_updated <= history_updated:
                                continue
                    targets_to_process.append(item)

                stats["candidates"] += len(targets_to_process)

                if not targets_to_process:
                    logger.warning("No new/updated targets found in this iteration.")
                    continue

                # ── Phase 2: Structural Hard Filters ─────────────────────────
                filtered_targets: List[MacroTargetData] = []
                for t in targets_to_process:
                    # Dynamic PR thresholding:
                    # Default: 100 merged PRs required.
                    # Lower to 15 if contributor bounty or security signals are present.
                    pr_threshold = 100
                    lower_readme = t.readme.lower()
                    lower_security = t.security_policy.lower()
                    lower_bounty = t.bounty_policy.lower()
                    combined_text = f"{lower_readme} {lower_security} {lower_bounty}"

                    has_bounty_signals = (
                        t.has_bounty_md
                        or t.has_security_md
                        or t.has_funding_yml
                        or "algora" in combined_text
                        or "polar.sh" in combined_text
                        or "gitcoin" in combined_text
                        or "opencollective" in combined_text
                        or "bountysource" in combined_text
                        or "opire" in combined_text
                        or "paid contributor" in combined_text
                        or "contributor bounty" in combined_text
                        or "developer grant" in combined_text
                        or "bug bounty" in combined_text
                        or "immunefi" in combined_text
                        or "hackerone" in combined_text
                        or "huntr" in combined_text
                        or "bugcrowd" in combined_text
                    )
                    if has_bounty_signals:
                        pr_threshold = 15

                    if t.merged_prs <= pr_threshold:
                        logger.info(f"| [FILTERED] {t.repo_url} | Merged PRs: {t.merged_prs} (Threshold: >{pr_threshold}) | Reason: Low community activity")
                        continue

                    passed, reason = t.passes_hard_filters()
                    if passed:
                        pushed_date = t.updated_at[:10] if t.updated_at else "Unknown"
                        logger.info(f"[PROCEEDING] Repo: {t.repo_name_with_owner} | Stars: {t.stars} | Merged PRs: {t.merged_prs} | Pushed: {pushed_date}")
                        filtered_targets.append(t)
                    else:
                        logger.info(
                            "Dropped: Hard filter rejected [%s]: %s",
                            t.repo_name_with_owner,
                            reason,
                        )

                stats["hard_filtered"] += len(filtered_targets)

                if not filtered_targets:
                    logger.info("All candidates rejected by hard filters. Next iteration.")
                    continue

                # ── Phase 3: Token-Aware Batching & AI Due Diligence ─────────
                for t in filtered_targets:
                    tokens = t.estimate_tokens()
                    self._ai_pending_queue.append(t)
                    self._ai_pending_tokens += tokens

                # SAFETY CATCH #3: Prevent AI Queue Stagnation
                # With fewer targets (macro-only), ensure periodic flush is aggressive enough.
                # - Token threshold: flush when batch is large enough
                # - Warm-up (30min): flush immediately on first targets
                # - Periodic: 120s timeout — ensures small batches don't sit forever
                is_warmup = (time.time() - self._start_time) < 1800
                should_flush_early = (is_warmup and len(self._ai_pending_queue) >= 5) or \
                                     (len(self._ai_pending_queue) >= self._config.ai_batch_size)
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
            "Scan complete. Qualified: %d | Hard Filtered: %d | Analyzed: %d",
            len(qualified_entries),
            stats["hard_filtered"],
            stats["analyzed"],
        )

        return ScanResult(
            qualified=qualified_entries,
            total_candidates=stats["candidates"],
            survived_hard_filters=stats["hard_filtered"],
            analyzed_by_ai=stats["analyzed"],
            qualified_count=len(qualified_entries),
            gatekept_count=0,
            suspected_review=self._suspected_review,
        )

    def _flush_ai_queue(self, qualified_entries: List[TargetEntry], stats: dict, force: bool = False) -> None:
        """Process pending macro targets in token-aware batches."""
        self._has_flushed = True
        max_tokens = self._config.ai_max_tokens
        while self._ai_pending_queue and (force or self._ai_pending_tokens >= max_tokens):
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
                logger.info("Processing Ecosystem Batch: %d Targets (%d Tokens)", len(current_batch), current_tokens)
                stats["analyzed"] += len(current_batch)

                # Inject ref_id for AI mapping
                for i, macro in enumerate(current_batch):
                    macro.ref_id = f"REF_{i+1:03d}"

                try:
                    verdicts_list = self.ai_orchestrator.analyze_batch(current_batch)
                except Exception as exc:
                    logger.error("AI batch completely failed: %s", exc)
                    continue

                verdicts = {v.ref_id: v for v in verdicts_list if v.ref_id}

                # ── Single-Sink Write: target_repo.json ───────────────
                for macro in current_batch:
                    url = macro.repo_url
                    verdict = verdicts.get(macro.ref_id)
                    if not verdict:
                        logger.error("No verdict returned for %s", url)
                        continue

                    # Phase 2.6 Task 2 & 8: Zero-Trust Canonical Deterministic Gate
                    verdict = finalize_verdict(macro, verdict)

                    updated = macro.updated_at or ""
                    self._record_scanned_target(
                        url,
                        updated,
                        verdict.verification_status,
                        verdict.requires_deep_review,
                    )

                    entry = self._create_target_entry(macro, verdict)

                    # Verified Gold Mine Gate vs Suspected Review Queue (Task 8 & 10)
                    is_gold_mine = (
                        verdict.is_confirmed_paid
                        and verdict.legitimacy_score >= 6
                    )

                    if is_gold_mine:
                        qualified_entries.append(entry)
                        self._target_results.append(entry)
                        logger.info(
                            "✅ [GOLD MINE FOUND]: %s (%s) | Platform: %s | Legitimacy: %d | Funding: %s | Proof: %s",
                            url,
                            macro.ref_id,
                            verdict.payout_platform,
                            verdict.legitimacy_score,
                            verdict.funding_scale,
                            verdict.evidence_url or "N/A",
                        )
                    elif verdict.verification_status == VERIFICATION_SUSPECTED or verdict.requires_deep_review:
                        self._suspected_review.append(entry)
                        logger.info(
                            "🔍 [REQUIRES REVIEW PRESERVED]: %s (%s) | Status: %s | Reason: %s",
                            url,
                            macro.ref_id,
                            verdict.verification_status,
                            verdict.reasoning or verdict.roi_summary,
                        )
                    else:
                        logger.warning(
                            "🗑️ [DISCARDED]: %s | Status: %s | Legit: %d | Platform: %s | Reason: %s",
                            url,
                            verdict.verification_status,
                            verdict.legitimacy_score,
                            verdict.payout_platform,
                            verdict.reasoning or verdict.roi_summary,
                        )

                if not self._config.dry_run:
                    self._safe_write_sink()

    def _create_target_entry(self, macro, verdict) -> TargetEntry:
        return TargetEntry(
            repo_url=macro.repo_url,
            language=macro.language or verdict.language or "unknown",
            issue_info={
                "number": 0,
                "title": "Deep Recon",
                "body": verdict.repo_summary # Real AI-generated summary
            },
            rule=verdict.suggested_rule, # AI-evaluated rule
            verification_status=verdict.verification_status,
            status="PENDING",
            stars=macro.stars,
            bounty_amount=verdict.funding_scale if verdict.funding_scale else "unknown",
            payout_platform=verdict.payout_platform if verdict.payout_platform else "unknown",
            evidence_url=verdict.evidence_url if verdict.evidence_url else "",
            repo_fund_status=macro.repo_funding.repo_fund_status if getattr(macro, 'repo_funding', None) else "Not Funded",
            priority_score=verdict.priority_score,
            roi_summary=verdict.roi_summary,
            friendliness_score=verdict.friendliness_score,
            ai_policy=verdict.ai_policy,
            diamond_target=verdict.diamond_target,
            legitimacy_score=verdict.legitimacy_score,
            reasoning=verdict.reasoning,
            opportunity_types=verdict.opportunity_types,
            evidences=verdict.evidences,
            requires_deep_review=verdict.requires_deep_review,
            is_confirmed_paid=getattr(verdict, "is_confirmed_paid", False),
            scanned_at=datetime.now(timezone.utc).isoformat()
        )

    def _safe_write_sink(self) -> None:
        """Atomically merge and write results to target_repo.json."""
        # SAFETY CATCH #2: Pydantic V2 Alias Serialization
        # Use by_alias=True so 'target' field (alias of repo_url) is included
        entries_to_write = [t.model_dump(by_alias=True) for t in self._target_results]

        sink_path = Path(self._config.resolved_repo_path)
        self._atomic_write_sink(sink_path, entries_to_write)

    def _atomic_write_sink(self, path: Path, new_data: List[dict]) -> None:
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
            key = item.get("repo_url") or item.get("target")
            if key:
                merged_dict[key] = item
        for item in new_data:
            key = item.get("repo_url") or item.get("target")
            if key:
                merged_dict[key] = item

        final_list = list(merged_dict.values())

        logger.info("💾 ATTEMPTING WRITE: %s with %d items", path.name, len(final_list))

        temp_name = None
        max_retries = 3
        for attempt in range(max_retries):
            try:
                with tempfile.NamedTemporaryFile("w+", delete=False, dir=path.parent, prefix=".gitscan-tmp-", encoding="utf-8") as tf:
                    json.dump(final_list, tf, indent=2)
                    tf.flush()
                    os.fsync(tf.fileno())
                    temp_name = tf.name
                os.replace(temp_name, path)
                temp_name = None
                logger.info("✅ WRITE SUCCESS: %s", path.name)
                return
            except Exception as exc:
                logger.warning("[SINK] Attempt %d/%d failed to write %s: %s", attempt + 1, max_retries, path.name, exc)
                if temp_name and os.path.exists(temp_name):
                    try:
                        os.remove(temp_name)
                    except Exception:
                        pass
                if attempt == max_retries - 1:
                    try:
                        import shutil
                        backup_path = path.parent / f"{path.stem}-backup{path.suffix}"
                        try:
                            shutil.copyfile(path, backup_path)
                        except Exception:
                            pass
                        path.write_text(json.dumps(final_list, indent=2), encoding='utf-8')
                        logger.warning("[SINK] -> %s written directly (non-atomic fallback)", path.name)
                    except Exception as final_exc:
                        logger.critical("CRITICAL: All write attempts failed for %s: %s", path.name, final_exc)
                else:
                    time.sleep(0.5)
