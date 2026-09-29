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
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

from github_client import GitHubClient, GitHubClientError
from ai_orchestrator import AIOrchestrator
from discovery import (
    DiscoveryBatch,
    DiscoveryChannel,
    DiscoveryContext,
    DiscoveryCoverageState,
    CandidateUnion,
    MacroRepositoryDiscoveryChannel,
    PaidIssueDiscoveryChannel,
    FriendlyRepositoryDiscoveryChannel,
    SecurityBountyDiscoveryChannel,
    DeveloperGrantDiscoveryChannel,
    FRIENDLY_TRACK,
    PAID_TRACKS,
    _coerce_batch,
    diversify_by_repo,
    history_key,
    should_skip_candidate,
    prefilter_candidate,
)
from models import (
    Candidate,
    CandidateKind,
    ClaimabilityStatus,
    MacroTargetData,
    AIVerdict,
    ScanConfig,
    ScanResult,
    TargetEntry,
    TrackOutcome,
    TRACK_PAID_REPO,
    TRACK_PAID_ISSUE,
    TRACK_SECURITY,
    TRACK_GRANT,
    aggregate_track_outcomes,
    aggregate_money_metadata,
    candidate_repo_identity,
    is_qualifying_money_outcome,
    merge_track_outcome_maps,
    strongest_evidence_url,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
    finalize_verdict,
    target_entry_identity,
    target_entry_identity_keys,
)
from paid_issues import verify_paid_issue_candidate, age_bucket
from semantic_review import (
    SemanticReviewer,
    apply_semantic_review,
    should_run_semantic_review,
)
from friendly_repos import verify_friendly_repository
from security_bounties import verify_security_bounty
from grants import verify_developer_grant

logger = logging.getLogger("gitscan.scanner")


@dataclass
class TrackPlanItem:
    """Phase 3C.1: one track's execution decision for a candidate."""
    track: str
    channel: str
    is_due: bool
    prefilter_passed: bool
    reason: str = ""


def _merge_sink_records(old: dict, new: dict) -> dict:
    """Merge two sink records with the same identity (Phase 3C.1).

    Track outcomes are merged order-independently and the scalar aggregate is
    recomputed from them, so write order can never change the stored truth.
    Legacy records without track outcomes keep the previous union behaviour.
    """
    old_outcomes = _coerce_outcome_map(old.get("track_outcomes"))
    new_outcomes = _coerce_outcome_map(new.get("track_outcomes"))

    if old_outcomes or new_outcomes:
        merged_outcomes = merge_track_outcome_maps(old_outcomes, new_outcomes)
        merged = dict(new)
        merged["track_outcomes"] = {k: v.model_dump(mode="json") for k, v in merged_outcomes.items()}
        aggregate = aggregate_track_outcomes(merged_outcomes)
        aggregate["opportunity_types"] = [
            t.value if hasattr(t, "value") else t for t in aggregate.get("opportunity_types", [])
        ]
        aggregate["evidences"] = [
            e.model_dump(mode="json") if hasattr(e, "model_dump") else e
            for e in aggregate.get("evidences", [])
        ]
        merged.update(aggregate)
        return merged

    merged = dict(new)
    old_types = old.get("opportunity_types") or []
    new_types = new.get("opportunity_types") or []
    if old_types or new_types:
        merged["opportunity_types"] = list(dict.fromkeys(list(old_types) + list(new_types)))

    old_ev = old.get("evidences") or []
    new_ev = new.get("evidences") or []
    if old_ev:
        seen = {(e.get("evidence_type"), e.get("source_url"), e.get("extracted_claim")) for e in new_ev}
        merged["evidences"] = list(new_ev) + [
            e for e in old_ev
            if (e.get("evidence_type"), e.get("source_url"), e.get("extracted_claim")) not in seen
        ]

    if not merged.get("friendliness_score") and old.get("friendliness_score") and not merged.get("is_confirmed_paid"):
        merged["friendliness_score"] = old["friendliness_score"]
    return merged


def _coerce_outcome_map(raw: Any) -> Dict[str, TrackOutcome]:
    """Coerce a serialized track_outcomes mapping into TrackOutcome models."""
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, TrackOutcome] = {}
    for track, value in raw.items():
        try:
            out[track] = value if isinstance(value, TrackOutcome) else TrackOutcome.model_validate(value)
        except Exception:
            continue
    return out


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
        self._github: GitHubClient = GitHubClient(self._config)
        self.ai_orchestrator: AIOrchestrator = AIOrchestrator(self._config)

        # Phase 4: MONEY-ONLY production registry. `FriendlyRepositoryDiscoveryChannel`
        # is intentionally dormant (reputation goal) and must not execute by default.
        self.discovery_channels: List[DiscoveryChannel] = [
            MacroRepositoryDiscoveryChannel(self._github),
            PaidIssueDiscoveryChannel(self._github),
            SecurityBountyDiscoveryChannel(self._github),
            DeveloperGrantDiscoveryChannel(self._github),
        ]

        self._target_results: List[TargetEntry] = []
        self._suspected_review: List[TargetEntry] = []
        # Phase 3C.1: ONE canonical entry per identity; output lists are views of it.
        self._canonical_entries: Dict[str, TargetEntry] = {}
        self._qualified_entries: List[TargetEntry] = []
        # Phase 5: per-track discovery tally for yield metrics (diagnostic only).
        self._track_discovery: Dict[str, Dict[str, Any]] = {}

        # Scanned history dict — simplified for ecosystem-only:
        # { "repo_url": { "updated_at": "..." } }
        self._scanned_history: Dict[str, dict] = {}
        self._load_scanned_history()

        state_path = Path(self._config.output_dir) / ".scan_state.json"
        self.sharder = SearchSpaceSharder(self._config, state_path)

        # Phase 3A.1 Task 8: Discovery coverage persistence
        self._coverage_path = Path(self._config.output_dir) / ".discovery_coverage.json"
        self.coverage_state = DiscoveryCoverageState.load_from_file(self._coverage_path)

        # Phase 3B.1: channels that self-schedule (paid_issue) resume per-variant cursors
        for channel in self.discovery_channels:
            if hasattr(channel, "attach_coverage"):
                channel.attach_coverage(self.coverage_state)

        # Pending AI targets — macro ecosystems only
        self._ai_pending_queue: List[MacroTargetData] = []
        self._ai_pending_tokens: int = 0
        self._start_time: float = time.time()
        self._last_flush_time: float = time.time()

        # Phase 11 / Phase B: semantic review (JEV primary, one optional LLM escalation).
        # Constructed from config only; provider absence keeps it a no-op, so
        # disabling semantic review reproduces Phase 10 behaviour exactly.
        # Phase 04 / Phase B: activates if OpenRouter OR Command Code credentials exist.
        self._semantic_reviewer: Optional[SemanticReviewer] = None
        has_semantic_key = bool(self._config.openrouter_api_key or self._config.commandcode_api_key)
        if self._config.semantic_review_enabled and has_semantic_key:
            self._semantic_reviewer = SemanticReviewer(
                self._config,
                jev_call=self.ai_orchestrator.analyze_semantic_issue,
                llm_call=lambda text, max_tokens: self.ai_orchestrator.escalate_semantic_issue(
                    text, max_tokens),
            )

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
        canonical_id: str = "",
        track: str = "",
    ) -> None:
        """Record a target in scanned history.

        Phase 3B: keyed by canonical_id. Phase 3C: also keyed by evaluation track so
        money scans never suppress reputation (friendly) evaluation. The untracked
        alias is kept for backward compatibility with existing history readers.
        """
        identity = canonical_id or repo_url
        record = {
            "updated_at": updated_at,
            "repo_url": repo_url,
            "target_url": repo_url,
            "verification_status": verification_status,
            "requires_deep_review": requires_deep_review,
            "track": track or "untracked",
            "last_scanned_at": datetime.now(timezone.utc).isoformat(),
        }
        primary = history_key(identity, track)
        self._scanned_history[primary] = record
        # Backward-compatible untracked aliases exist only for the paid tracks:
        # legacy readers predate track awareness. The friendly track must NOT write
        # them, otherwise a reputation scan would suppress a later money scan.
        if not track or track in PAID_TRACKS:
            for alias in (identity, repo_url):
                if alias and alias != primary:
                    self._scanned_history[alias] = record
        self._save_scanned_history()

    # ── Main Pipeline ──────────────────────────────────────────────────────

    def run_scan(self) -> ScanResult:
        logger.info("=" * 72)
        logger.info("Ecosystem Due Diligence Radar v5.0")
        logger.info("Config: languages=%s, ai_max_tokens=%d", self._config.target_languages, self._config.ai_max_tokens)
        logger.info("=" * 72)

        qualified_entries: List[TargetEntry] = []
        stats = {"candidates": 0, "hard_filtered": 0, "analyzed": 0}

        # Phase 3C.1: the local list IS the canonical qualified view, so routes,
        # logs and the stop condition all see unique targets only.
        self._qualified_entries = qualified_entries
        self._canonical_entries = {}
        self._track_discovery = {}

        seen_urls: set[str] = set()
        max_iterations = (
            self._config.max_iterations
            if self._config.max_iterations is not None
            else (float("inf") if self._config.continuous_mode else 10)
        )
        iteration = 0

        try:
            if not getattr(self, "_github", None):
                self._github = GitHubClient(self._config)
            if not getattr(self, "ai_orchestrator", None):
                self.ai_orchestrator = AIOrchestrator(self._config)

            while (
                self._config.continuous_mode or len(qualified_entries) < self._config.min_qualified_repos
            ) and iteration < max_iterations:

                iteration += 1
                lang, star_min, star_max = self.sharder.get_current_shard()

                # Fixed 2-year window or frozen benchmark date window
                now = datetime.now(timezone.utc)
                date_end = now.strftime("%Y-%m-%d")
                date_start = self._config.search_date_start or (now - timedelta(days=730)).strftime("%Y-%m-%d")

                logger.info(
                    "--- Iter %d/%s (Targets: %d/%d, Lang: %s, Stars: %d..%d) ---",
                    iteration,
                    int(max_iterations) if max_iterations != float("inf") else "∞",
                    len(qualified_entries),
                    self._config.min_qualified_repos,
                    lang, star_min, star_max,
                )

                # ── Phase 1: Candidate-Native Multi-Channel Discovery (Phase 3A.1 Tasks 7, 8, 9) ───
                discovered_candidates: List[Candidate] = []
                macro_total_found = 0

                for channel in self.discovery_channels:
                    # Phase 3B.1: (re)attach shared coverage so resumed cursors and
                    # late-swapped channels always see the live state.
                    if hasattr(channel, "attach_coverage"):
                        channel.attach_coverage(self.coverage_state)
                    # Phase 3A.1 Task 7: Build distinct context per channel using its own name and query_family
                    context = DiscoveryContext(
                        channel_name=channel.name,
                        query_family=channel.query_family,
                        language=lang,
                        star_min=star_min,
                        star_max=star_max,
                        date_start=date_start,
                        date_end=date_end,
                    )
                    try:
                        batch: DiscoveryBatch = _coerce_batch(channel.discover(context))
                        cands = batch.candidates
                        discovered_candidates.extend(cands)
                        channel_found = len(cands)

                        # Phase 3A.1 Task 9: Track macro repository total separately
                        if channel.name == "macro_repository":
                            macro_total_found += channel_found

                        # Phase 3A.1 Task 8 + 3B.1: persist discovery coverage.
                        # Multi-query channels report per-variant progress; single-query
                        # (macro) channels keep the channel-level shard record.
                        if batch.query_progress:
                            for progress in batch.query_progress:
                                self.coverage_state.record_query_progress(
                                    channel.name, progress, date_end=date_end,
                                )
                        else:
                            self.coverage_state.record_progress(
                                context=context,
                                total_found=batch.total_found or channel_found,
                                end_cursor=batch.end_cursor,
                                has_next_page=batch.has_next_page,
                            )
                        self.coverage_state.save_to_file(self._coverage_path)

                    except GitHubClientError as exc:
                        logger.error("Discovery channel '%s' failed: %s", getattr(channel, "name", "unknown"), exc)
                        if iteration == 1:
                            raise ScannerError(f"Search failed: {exc}") from exc
                        else:
                            break

                # Phase 3A.1 Task 9: SearchSpaceSharder advances using ONLY macro repository count
                self.sharder.commit_and_advance(macro_total_found)

                # ── Deduplication + Provenance Merge (Task 3, 5 & 10) ──────────
                candidate_union = CandidateUnion()
                candidate_union.extend(discovered_candidates)

                candidates_to_process: List[tuple] = []

                for cand in candidate_union.values():
                    cid = cand.canonical_id
                    target_url = cand.target_url
                    if cid in seen_urls or target_url in seen_urls:
                        continue
                    seen_urls.add(cid)
                    seen_urls.add(target_url)

                    # Phase 3C.1: per-track plan. A track is executed only when it is
                    # due (its own history) AND passes its own prefilter; one track's
                    # freshness or rejection never gates another track.
                    plan = self._build_track_plan(cand)
                    for item in plan:
                        self._record_track_discovery(cand, item.track)
                    runnable = [p for p in plan if p.is_due and p.prefilter_passed]
                    if not runnable:
                        logger.info(
                            "Dropped: no runnable track [%s]: %s",
                            cid,
                            "; ".join(f"{p.track} due={p.is_due} prefilter={p.prefilter_passed}"
                                      for p in plan),
                        )
                        continue

                    candidates_to_process.append((cand, runnable))

                # Phase 5: diversity-aware ordering for the bounded processing window.
                # Nothing is dropped; a high-volume repo no longer monopolizes the
                # head of the queue (AI token budget / early loop exit).
                if len(candidates_to_process) > 1:
                    order = {id(c): i for i, c in enumerate(
                        diversify_by_repo([c for c, _ in candidates_to_process]))}
                    candidates_to_process.sort(key=lambda item: order[id(item[0])])

                stats["candidates"] += len(candidates_to_process)

                if not candidates_to_process:
                    logger.warning("No new/updated targets found in this iteration.")
                    continue

                stats["hard_filtered"] += len(candidates_to_process)

                # ── Phase 3: Per-track routing & canonical aggregation ─────────
                for cand, plan in candidates_to_process:
                    outcomes: Dict[str, TrackOutcome] = {}
                    for item in plan:
                        if item.track == TRACK_PAID_REPO:
                            # Async: AI queue produces the paid_repo outcome on flush.
                            self._route_repository_candidate(cand)
                        elif item.track == FRIENDLY_TRACK:
                            outcomes[FRIENDLY_TRACK] = self._route_friendly_repository_candidate(cand, stats=stats)
                        elif item.track == TRACK_SECURITY:
                            outcomes[TRACK_SECURITY] = self._route_security_candidate(cand, stats=stats)
                        elif item.track == TRACK_GRANT:
                            outcomes[TRACK_GRANT] = self._route_grant_candidate(cand, stats=stats)
                        elif item.track == TRACK_PAID_ISSUE:
                            outcomes[TRACK_PAID_ISSUE] = self._route_issue_candidate(cand, stats=stats)
                    if outcomes:
                        entry = self._apply_track_outcomes(cand, outcomes)
                        if entry is not None and not self._config.dry_run and entry.verification_status == VERIFICATION_VERIFIED:
                            self._safe_write_sink()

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

        track_metrics = self._build_track_metrics()
        for track, m in sorted(track_metrics.items()):
            logger.info(
                "[YIELD] %s: discovered=%d unique_targets=%d unique_repos=%d "
                "verified=%d suspected=%d none=%d qualified=%d (verified/unique=%.3f qualified/unique=%.3f)",
                track, m["discovered"], m["unique_targets"], m["unique_repositories"],
                m["verified"], m["suspected"], m["none"], m["qualified"],
                m["verified_ratio"], m["qualified_ratio"],
            )
            if track == TRACK_PAID_ISSUE:
                logger.info(
                    "[DIVERSITY] paid_issue (ordering only; candidate volume unchanged): "
                    "discovered=%d discovered_unique_repos=%d "
                    "discovered_dominant_repo_share=%.3f",
                    m["discovered"], m["unique_issue_repositories"],
                    m["discovered_dominant_repo_share"],
                )
                logger.info(
                    "[CLAIMABILITY] paid_issue funnel: payment_verified=%d claimable=%d "
                    "unavailable=%d conflicted=%d unknown=%d qualified=%d "
                    "(claimable/payment_verified=%.3f qualified/payment_verified=%.3f)",
                    m["payment_verified"], m["claimable"], m["unavailable"],
                    m["conflicted"], m["unknown"], m["qualified"],
                    m["claimable_per_payment_verified"], m["qualified_per_payment_verified"],
                )
                logger.info(
                    "[PAYMENT] paid_issue sources: title=%d body=%d comment=%d trusted_bot=%d "
                    "conflicted=%d negative=%d claimable_all=%d claimable_and_payment_verified=%d",
                    m["payment_from_title"], m["payment_from_body"], m["payment_from_comment"],
                    m["payment_from_trusted_bot"], m["payment_conflicted"], m["payment_negative"],
                    m["claimable_all"], m["claimable_and_payment_verified"],
                )
                logger.info(
                    "[INTERSECTION] paid_issue: payment_and_claimable=%d qualified=%d "
                    "actionable_paid[discovered=%d payment_verified=%d claimable=%d qualified=%d]",
                    m["payment_and_claimable"], m["qualified"],
                    m["discovered_actionable_paid"], m["payment_verified_actionable_paid"],
                    m["claimable_actionable_paid"], m["qualified_actionable_paid"],
                )
                logger.info(
                    "[FRESHNESS] paid_issue: fresh=%d revived=%d stale=%d "
                    "fresh_payment_and_claimable=%d qualified=%d buckets=%s",
                    m["fresh"], m["revived"], m["stale"],
                    m["fresh_payment_and_claimable"], m["qualified"],
                    m["freshness_age_buckets"],
                )
                logger.info(
                    "[SEMANTIC] paid_issue: reviewed=%d promoted=%d revived=%d suppressed=%d | "
                    "jev_calls=%d jev_resolved=%d jev_failures=%d jev_grounded=%d jev_ungrounded=%d "
                    "jev_reconciled=%d llm_escalations=%d llm_successes=%d llm_failures=%d "
                    "llm_grounded=%d llm_ungrounded=%d "
                    "cache_hits=%d cache_misses=%d unresolved=%d escalation_rate=%.3f",
                    m["semantic_reviewed"], m["semantic_promoted_claimability"],
                    m["semantic_revived"], m["semantic_suppressed_false_payment_context"],
                    m.get("jev_calls", 0), m.get("jev_resolved", 0), m.get("jev_failures", 0),
                    m.get("jev_grounded", 0), m.get("jev_ungrounded", 0),
                    m.get("jev_reconciled", 0),
                    m.get("llm_escalations", 0), m.get("llm_successes", 0),
                    m.get("llm_failures", 0),
                    m.get("llm_grounded", 0), m.get("llm_ungrounded", 0),
                    m.get("semantic_cache_hits", 0),
                    m.get("semantic_cache_misses", 0), m.get("semantic_unresolved", 0),
                    m.get("llm_escalation_rate", 0.0),
                )
                logger.info(
                    "[CONCENTRATION] paid_issue: verified=%d verified_unique_repos=%d "
                    "max_verified_from_single_repo=%d verified_dominant_repo_share=%.3f "
                    "qualified=%d qualified_unique_repos=%d",
                    m["verified"], m["verified_unique_repositories"],
                    m["max_verified_from_single_repo"], m["verified_dominant_repo_share"],
                    m["qualified"], m["qualified_unique_repositories"],
                )

        handoffs = [
            h for e in qualified_entries
            if (h := e.to_downstream_handoff()) is not None
        ]
        return ScanResult(
            qualified=qualified_entries,
            total_candidates=stats["candidates"],
            survived_hard_filters=stats["hard_filtered"],
            analyzed_by_ai=stats["analyzed"],
            qualified_count=len(qualified_entries),
            gatekept_count=0,
            suspected_review=self._suspected_review,
            track_metrics=track_metrics,
            handoff_targets=handoffs,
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
                macro, _candidate = self._ai_pending_queue[idx]
                tokens = macro.estimate_tokens()
                if current_batch and current_tokens + tokens > max_tokens:
                    break
                current_batch.append(self._ai_pending_queue[idx])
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
                for i, (macro, _cand) in enumerate(current_batch):
                    macro.ref_id = f"REF_{i+1:03d}"

                try:
                    verdicts_list = self.ai_orchestrator.analyze_batch([m for m, _ in current_batch])
                except Exception as exc:
                    logger.error("AI batch completely failed: %s", exc)
                    continue

                verdicts = {v.ref_id: v for v in verdicts_list if v.ref_id}

                # ── Single-Sink Write: target_repo.json ───────────────
                for macro, source_candidate in current_batch:
                    url = macro.repo_url
                    verdict = verdicts.get(macro.ref_id)
                    if not verdict:
                        logger.error("No verdict returned for %s", url)
                        continue

                    # Phase 2.6 Task 2 & 8: Zero-Trust Canonical Deterministic Gate
                    verdict = finalize_verdict(macro, verdict)

                    updated = macro.updated_at or ""
                    canonical_id = self._canonical_repo_id(macro)
                    self._record_scanned_target(
                        url,
                        updated,
                        verdict.verification_status,
                        verdict.requires_deep_review,
                        canonical_id=canonical_id,
                        track="paid_repo",
                    )

                    # Verified Gold Mine Gate keeps paid-track behaviour unchanged.
                    is_gold_mine = (
                        verdict.is_confirmed_paid
                        and verdict.legitimacy_score >= 6
                    )

                    # Phase 3D pre-flight 1: EVERY evaluated track produces a
                    # TrackOutcome (including NONE). Qualification is decided later
                    # by the canonical aggregation, not by dropping the outcome.
                    outcome = TrackOutcome(
                        track=TRACK_PAID_REPO,
                        verification_status=verdict.verification_status,
                        opportunity_types=verdict.opportunity_types,
                        is_confirmed_paid=bool(getattr(verdict, "is_confirmed_paid", False)),
                        friendliness_score=0,
                        legitimacy_score=verdict.legitimacy_score,
                        requires_deep_review=verdict.requires_deep_review,
                        reasoning=verdict.reasoning or verdict.roi_summary,
                        evidences=verdict.evidences,
                        evaluated_at=datetime.now(timezone.utc).isoformat(),
                        payout_platform=verdict.payout_platform,
                        amount=verdict.funding_scale,
                        evidence_url=verdict.evidence_url or strongest_evidence_url(verdict.evidences),
                        suggested_rule=verdict.suggested_rule or "contributor-bounty",
                        roi_summary=verdict.roi_summary,
                    )
                    self._apply_track_outcomes(source_candidate, {TRACK_PAID_REPO: outcome})

                    if is_gold_mine:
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
                        logger.info(
                            "🔍 [REQUIRES REVIEW PRESERVED]: %s (%s) | Status: %s | Reason: %s",
                            url,
                            macro.ref_id,
                            verdict.verification_status,
                            verdict.reasoning or verdict.roi_summary,
                        )
                    else:
                        logger.info(
                            "🗑️ [PAID TRACK NOT QUALIFYING]: %s | Status: %s | Legit: %d | Reason: %s",
                            url, verdict.verification_status, verdict.legitimacy_score,
                            verdict.reasoning or verdict.roi_summary,
                        )

                if not self._config.dry_run:
                    self._safe_write_sink()

    def _candidate_channels(self, candidate: Candidate) -> set:
        """Discovery channels that produced this (possibly merged) candidate."""
        return {p.channel for p in candidate.discovery_provenance}

    def _candidate_tracks(self, candidate: Candidate) -> List[str]:
        """Evaluation tracks this candidate is subject to (money vs reputation)."""
        return [item.track for item in self._build_track_plan(candidate)]

    def _build_track_plan(self, candidate: Candidate) -> List["TrackPlanItem"]:
        """Phase 3C.1: per-track execution plan (history + prefilter are per track).

        A track's freshness never gates a different track, and each track is
        prefilted with its own channel's rules (so a friendly pass can never let
        the paid macro route bypass the macro thresholds).
        """
        channels = self._candidate_channels(candidate)
        review_ttl = getattr(self._config, "review_retry_ttl_seconds", 3600)

        specs: List[tuple] = []
        if MacroRepositoryDiscoveryChannel.name in channels:
            specs.append((TRACK_PAID_REPO, MacroRepositoryDiscoveryChannel.name))
        if FriendlyRepositoryDiscoveryChannel.name in channels:
            specs.append((FRIENDLY_TRACK, FriendlyRepositoryDiscoveryChannel.name))
        if SecurityBountyDiscoveryChannel.name in channels:
            specs.append((TRACK_SECURITY, SecurityBountyDiscoveryChannel.name))
        if DeveloperGrantDiscoveryChannel.name in channels:
            specs.append((TRACK_GRANT, DeveloperGrantDiscoveryChannel.name))
        if candidate.candidate_kind == CandidateKind.ISSUE:
            specs.append((TRACK_PAID_ISSUE, PaidIssueDiscoveryChannel.name))

        plan: List[TrackPlanItem] = []
        for track, channel in specs:
            is_due = not should_skip_candidate(
                candidate, self._scanned_history,
                review_retry_ttl_seconds=review_ttl, track=track,
            )
            passed, reason = prefilter_candidate(candidate, channel=channel)
            plan.append(TrackPlanItem(
                track=track, channel=channel, is_due=is_due,
                prefilter_passed=passed, reason=reason,
            ))
        return plan

    # ── Canonical aggregation layer (Phase 3C.1) ───────────────────────────

    def _entry_identity(self, candidate: Candidate) -> str:
        try:
            return candidate.canonical_id
        except ValueError:
            return candidate.target_url or candidate.repo_url

    # ── Phase 5: per-track yield metrics (diagnostic only) ─────────────────

    def _record_track_discovery(self, candidate: Candidate, track: str) -> None:
        data = self._track_discovery.setdefault(
            track, {"targets": set(), "repos": Counter()})
        data["targets"].add(self._entry_identity(candidate))
        data["repos"][candidate_repo_identity(candidate)] += 1

    def _build_track_metrics(self) -> Dict[str, Dict[str, Any]]:
        """Deterministic per-track discovery/yield counters."""
        metrics: Dict[str, Dict[str, Any]] = {}
        for track, data in self._track_discovery.items():
            targets = data["targets"]
            repos = data["repos"]
            statuses: Counter = Counter()
            qualified = 0
            for cid in targets:
                entry = self._canonical_entries.get(cid)
                if entry is None:
                    continue
                outcome = entry.track_outcomes.get(track)
                if outcome is None:
                    continue
                statuses[outcome.verification_status] += 1
                if is_qualifying_money_outcome(outcome):
                    qualified += 1
            unique_targets = len(targets)
            discovered = sum(repos.values())
            entry_metrics: Dict[str, Any] = {
                "discovered": discovered,
                "unique_targets": unique_targets,
                "unique_repositories": len(repos),
                "verified": statuses.get(VERIFICATION_VERIFIED, 0),
                "suspected": statuses.get(VERIFICATION_SUSPECTED, 0),
                "none": statuses.get(VERIFICATION_NONE, 0),
                "qualified": qualified,
                "verified_ratio": round(statuses.get(VERIFICATION_VERIFIED, 0) / unique_targets, 3) if unique_targets else 0.0,
                "qualified_ratio": round(qualified / unique_targets, 3) if unique_targets else 0.0,
            }
            if track == TRACK_PAID_ISSUE:
                top = repos.most_common(1)
                entry_metrics["unique_issue_repositories"] = len(repos)
                entry_metrics["max_candidates_from_single_repo"] = top[0][1] if top else 0
                entry_metrics["dominant_repo"] = top[0][0] if top else ""
                # Phase 5/6: discovered concentration (ordering changes WHO fills a
                # bounded window, not the volume processed).
                share = round(top[0][1] / discovered, 3) if top and discovered else 0.0
                entry_metrics["discovered_dominant_repo_share"] = share
                entry_metrics["dominant_repo_share"] = share  # backward-compatible alias

                # Phase 6: VERIFIED/qualified concentration (diagnostic only).
                verified_repos: Counter = Counter()
                qualified_repos: Counter = Counter()
                for cid in targets:
                    entry = self._canonical_entries.get(cid)
                    if entry is None:
                        continue
                    outcome = entry.track_outcomes.get(track)
                    if outcome is None:
                        continue
                    repo_id = entry.repo_url or entry.canonical_id
                    if outcome.verification_status == VERIFICATION_VERIFIED:
                        verified_repos[repo_id] += 1
                        if is_qualifying_money_outcome(outcome):
                            qualified_repos[repo_id] += 1
                vtop = verified_repos.most_common(1)
                v_total = sum(verified_repos.values())
                qtop = qualified_repos.most_common(1)
                entry_metrics["verified_unique_repositories"] = len(verified_repos)
                entry_metrics["max_verified_from_single_repo"] = vtop[0][1] if vtop else 0
                entry_metrics["verified_dominant_repo"] = vtop[0][0] if vtop else ""
                entry_metrics["verified_dominant_repo_share"] = (
                    round(vtop[0][1] / v_total, 3) if vtop and v_total else 0.0)
                entry_metrics["qualified_unique_repositories"] = len(qualified_repos)
                entry_metrics["qualified_dominant_repo_share"] = (
                    round(qtop[0][1] / sum(qualified_repos.values()), 3)
                    if qtop and sum(qualified_repos.values()) else 0.0)

                # Phase 7: claimability funnel over unique targets.
                funnel = Counter()
                for cid in targets:
                    entry = self._canonical_entries.get(cid)
                    if entry is None:
                        continue
                    outcome = entry.track_outcomes.get(track)
                    if outcome is None:
                        continue
                    if outcome.payment_verified:
                        funnel["payment_verified"] += 1
                    else:
                        continue
                    claim = outcome.claimability_status
                    claim_value = claim.value if hasattr(claim, "value") else str(claim)
                    if claim_value in ("claimable", "unavailable", "conflicted", "unknown"):
                        funnel[claim_value] += 1
                    if is_qualifying_money_outcome(outcome):
                        funnel["qualified"] += 1
                pay = funnel["payment_verified"]
                for key in ("payment_verified", "claimable", "unavailable", "conflicted",
                            "unknown", "qualified"):
                    entry_metrics[key] = funnel[key]
                # Phase 8: current payment state + deterministic primary source.
                # Negative/conflicted states are counted over ALL targets (they
                # are by definition not payment-verified); source breakdown is
                # scoped to payment-verified targets. One target counted once.
                pay_state = Counter()
                pay_source = Counter()
                for cid in targets:
                    entry = self._canonical_entries.get(cid)
                    outcome = entry.track_outcomes.get(track) if entry else None
                    if outcome is None:
                        continue
                    if outcome.payment_state in ("negative", "conflicted"):
                        pay_state[outcome.payment_state] += 1
                    if not outcome.payment_verified:
                        continue
                    pay_source[outcome.payment_source or "unknown"] += 1
                entry_metrics["payment_from_title"] = pay_source["issue_title"]
                entry_metrics["payment_from_body"] = pay_source["issue_body"]
                entry_metrics["payment_from_comment"] = pay_source["issue_comment"]
                entry_metrics["payment_from_trusted_bot"] = pay_source["trusted_bot"]
                entry_metrics["payment_conflicted"] = pay_state["conflicted"]
                entry_metrics["payment_negative"] = pay_state["negative"]
                entry_metrics["claimable_all"] = sum(
                    1 for cid in targets
                    if (self._canonical_entries.get(cid) is not None)
                    and self._canonical_entries[cid].track_outcomes.get(track) is not None
                    and self._canonical_entries[cid].track_outcomes[track].claimability_status
                    == ClaimabilityStatus.CLAIMABLE)
                entry_metrics["claimable_and_payment_verified"] = funnel["claimable"]
                # Phase 9: payment ∩ claimable (before the money gate) and the
                # actionable_paid discovery family's yield. Unique targets only.
                intersect = 0
                act = Counter()
                for cid in targets:
                    entry = self._canonical_entries.get(cid)
                    outcome = entry.track_outcomes.get(track) if entry else None
                    if outcome is None:
                        continue
                    if (outcome.payment_verified
                            and outcome.claimability_status == ClaimabilityStatus.CLAIMABLE):
                        intersect += 1
                    if not outcome.from_actionable_paid:
                        continue
                    act["discovered"] += 1
                    if outcome.payment_verified:
                        act["payment_verified"] += 1
                    if outcome.claimability_status == ClaimabilityStatus.CLAIMABLE:
                        act["claimable"] += 1
                    if is_qualifying_money_outcome(outcome):
                        act["qualified"] += 1
                entry_metrics["payment_and_claimable"] = intersect
                # Phase 10: freshness funnel + age distribution (unique targets).
                fresh_n = revived_n = stale_n = fresh_intersect = 0
                buckets = Counter()
                for cid in targets:
                    entry = self._canonical_entries.get(cid)
                    outcome = entry.track_outcomes.get(track) if entry else None
                    if outcome is None:
                        continue
                    fstat = outcome.freshness_status
                    fvalue = fstat.value if hasattr(fstat, "value") else str(fstat)
                    if fvalue == "fresh":
                        fresh_n += 1
                    elif fvalue == "revived":
                        revived_n += 1
                    elif fvalue == "stale":
                        stale_n += 1
                    if (fvalue in ("fresh", "revived") and outcome.payment_verified
                            and outcome.claimability_status == ClaimabilityStatus.CLAIMABLE):
                        fresh_intersect += 1
                    buckets[age_bucket(outcome.freshness_age_days)] += 1
                entry_metrics["fresh"] = fresh_n
                entry_metrics["revived"] = revived_n
                entry_metrics["stale"] = stale_n
                entry_metrics["fresh_payment_and_claimable"] = fresh_intersect
                for label in ("0-30d", "31-90d", "91-180d", "181-365d", ">365d", "unknown"):
                    entry_metrics[f"age_{label.replace('>', 'gt_').replace('-', '_')}"] = buckets[label]
                entry_metrics["freshness_age_buckets"] = dict(sorted(buckets.items()))
                # Phase 11: semantic review outcome counters (unique targets).
                sem = Counter()
                for cid in targets:
                    entry = self._canonical_entries.get(cid)
                    outcome = entry.track_outcomes.get(track) if entry else None
                    if outcome is None:
                        continue
                    if outcome.semantic_reviewed:
                        sem["semantic_reviewed"] += 1
                    if outcome.semantic_reconciliation:
                        sem[outcome.semantic_reconciliation] += 1
                entry_metrics["semantic_reviewed"] = sem["semantic_reviewed"]
                entry_metrics["semantic_promoted_claimability"] = sem["promoted_claimability"]
                entry_metrics["semantic_revived"] = sem["revived"]
                entry_metrics["semantic_suppressed_false_payment_context"] = sem["suppressed_payment"]
                if self._semantic_reviewer is not None:
                    for key, value in self._semantic_reviewer.metrics.items():
                        entry_metrics[key] = value
                entry_metrics["semantic_cache_hits"] = entry_metrics.get("semantic_cache_hits", 0)
                entry_metrics["semantic_cache_misses"] = entry_metrics.get("semantic_cache_misses", 0)
                calls = entry_metrics.get("jev_calls", 0)
                entry_metrics["llm_escalation_rate"] = (
                    entry_metrics.get("llm_escalations", 0) / calls if calls else 0.0)
                entry_metrics["llm_grounded"] = entry_metrics.get("llm_grounded", 0)
                entry_metrics["llm_ungrounded"] = entry_metrics.get("llm_ungrounded", 0)
                entry_metrics["discovered_actionable_paid"] = act["discovered"]
                entry_metrics["payment_verified_actionable_paid"] = act["payment_verified"]
                entry_metrics["claimable_actionable_paid"] = act["claimable"]
                entry_metrics["qualified_actionable_paid"] = act["qualified"]
                undiscovered = entry_metrics.get("discovered", 0)
                for name, value in (("payment_verified", funnel["payment_verified"]),
                                    ("claimable_all", entry_metrics["claimable_all"]),
                                    ("payment_and_claimable", intersect),
                                    ("fresh_payment_and_claimable", fresh_intersect),
                                    ("fresh", fresh_n),
                                    ("revived", revived_n),
                                    ("stale", stale_n),
                                    ("qualified", funnel["qualified"])):
                    entry_metrics[f"{name}_per_discovered"] = (
                        round(value / undiscovered, 3) if undiscovered else 0.0)
                # Counts/ratios below are scoped to the payment-verified population.
                entry_metrics["claimable_per_payment_verified"] = (
                    round(funnel["claimable"] / pay, 3) if pay else 0.0)
                entry_metrics["qualified_per_payment_verified"] = (
                    round(funnel["qualified"] / pay, 3) if pay else 0.0)
            metrics[track] = entry_metrics
        return metrics

    def _base_entry(self, candidate: Candidate) -> TargetEntry:
        if candidate.candidate_kind == CandidateKind.ISSUE:
            return self._create_issue_target_entry(candidate)
        return self._create_repo_target_entry(candidate)

    def _apply_track_outcomes(
        self, candidate: Candidate, outcomes: Dict[str, TrackOutcome],
    ) -> Optional[TargetEntry]:
        """Merge track outcomes into the ONE canonical entry for this target.

        This is the only place that turns track outcomes into target truth, so
        route execution order can never change the result.
        """
        if not outcomes:
            return None
        key = self._entry_identity(candidate)
        existing = self._canonical_entries.get(key)
        base = existing if existing is not None else self._base_entry(candidate)
        merged_outcomes = merge_track_outcome_maps(base.track_outcomes, outcomes)
        aggregate = aggregate_track_outcomes(merged_outcomes)
        # Phase 5: money output truth comes from the qualifying outcomes only.
        aggregate.update(aggregate_money_metadata(merged_outcomes))
        entry = base.model_copy(update={**aggregate, "track_outcomes": merged_outcomes})
        self._canonical_entries[key] = entry
        self._refresh_output_lists()
        return entry

    def _refresh_output_lists(self) -> None:
        """Rebuild qualified/suspected/sink lists from canonical entries.

        Phase 4: `qualified` = UNIQUE canonical targets holding at least one
        qualifying MONEY track outcome (aggregate status alone is never enough).
        A friendly-only target can therefore never be qualified, and money
        confirmation requires the centralized authority gate.
        """
        entries = list(self._canonical_entries.values())
        qualified = [
            e for e in entries
            if any(is_qualifying_money_outcome(o) for o in e.track_outcomes.values())
        ]
        qualified_ids = {id(e) for e in qualified}
        suspected = [
            e for e in entries
            if id(e) not in qualified_ids
            and (e.verification_status == VERIFICATION_SUSPECTED or e.requires_deep_review)
        ]
        self._qualified_entries[:] = qualified
        self._target_results[:] = qualified
        self._suspected_review[:] = suspected

    def _log_track_outcome(self, label: str, identifier: str, outcome: TrackOutcome) -> None:
        emoji = {"VERIFIED": "✅", "SUSPECTED": "🔍"}.get(outcome.verification_status, "🗑️")
        logger.info(
            "%s [%s]: %s | Status: %s | Reason: %s",
            emoji, label.upper(), identifier, outcome.verification_status, outcome.reasoning,
        )

    def _route_friendly_repository_candidate(
        self,
        candidate: Candidate,
        qualified_entries: Optional[List[TargetEntry]] = None,
        stats: Optional[dict] = None,
    ) -> TrackOutcome:
        """Phase 3C/3C.1: BUILD-REPUTATION route -> TrackOutcome.

        Qualifies a welcoming repository WITHOUT monetary evidence and WITHOUT the
        paid gold-mine gate (`is_confirmed_paid` stays False).
        """
        if candidate.candidate_kind != CandidateKind.REPO:
            raise ValueError(f"Expected CandidateKind.REPO, got {candidate.candidate_kind}")

        if stats is not None:
            stats["analyzed"] = stats.get("analyzed", 0) + 1

        result = verify_friendly_repository(candidate)
        canonical = self._entry_identity(candidate)
        self._record_scanned_target(
            candidate.repo_url,
            candidate.activity.updated_at or "",
            verification_status=result.verification_status,
            requires_deep_review=result.requires_deep_review,
            canonical_id=canonical,
            track=FRIENDLY_TRACK,
        )

        outcome = TrackOutcome(
            track=FRIENDLY_TRACK,
            verification_status=result.verification_status,
            opportunity_types=result.opportunity_types,
            is_confirmed_paid=False,
            friendliness_score=result.friendliness_score,
            legitimacy_score=0,
            requires_deep_review=result.requires_deep_review,
            reasoning=result.reasoning,
            evidences=result.evidences,
            evaluated_at=datetime.now(timezone.utc).isoformat(),
            suggested_rule=result.suggested_rule,
            roi_summary=result.roi_summary,
        )
        self._log_track_outcome("friendly repo", canonical, outcome)

        if qualified_entries is not None:
            self._apply_track_outcomes(candidate, {FRIENDLY_TRACK: outcome})
        return outcome

    def _route_security_candidate(
        self,
        candidate: Candidate,
        qualified_entries: Optional[List[TargetEntry]] = None,
        stats: Optional[dict] = None,
    ) -> TrackOutcome:
        """Phase 3D: security-bounty (MONEY) route -> TrackOutcome."""
        if candidate.candidate_kind != CandidateKind.REPO:
            raise ValueError(f"Expected CandidateKind.REPO, got {candidate.candidate_kind}")

        if stats is not None:
            stats["analyzed"] = stats.get("analyzed", 0) + 1

        result = verify_security_bounty(candidate)
        canonical = self._entry_identity(candidate)
        self._record_scanned_target(
            candidate.repo_url,
            candidate.activity.updated_at or "",
            verification_status=result.verification_status,
            requires_deep_review=result.requires_deep_review,
            canonical_id=canonical,
            track=TRACK_SECURITY,
        )
        outcome = TrackOutcome(
            track=TRACK_SECURITY,
            verification_status=result.verification_status,
            opportunity_types=result.opportunity_types,
            is_confirmed_paid=result.is_confirmed_paid,
            friendliness_score=0,
            legitimacy_score=result.legitimacy_score,
            requires_deep_review=result.requires_deep_review,
            reasoning=result.reasoning,
            evidences=result.evidences,
            evaluated_at=datetime.now(timezone.utc).isoformat(),
            payout_platform=result.payout_platform,
            amount="unknown",   # deterministic extraction only; never invented
            evidence_url=strongest_evidence_url(result.evidences) or candidate.repo_url or "",
            suggested_rule="security-bounty",
            roi_summary=result.roi_summary,
        )
        self._log_track_outcome("security", canonical, outcome)
        if qualified_entries is not None:
            self._apply_track_outcomes(candidate, {TRACK_SECURITY: outcome})
        return outcome

    def _route_grant_candidate(
        self,
        candidate: Candidate,
        qualified_entries: Optional[List[TargetEntry]] = None,
        stats: Optional[dict] = None,
    ) -> TrackOutcome:
        """Phase 3D: developer-grant (MONEY) route -> TrackOutcome."""
        if candidate.candidate_kind != CandidateKind.REPO:
            raise ValueError(f"Expected CandidateKind.REPO, got {candidate.candidate_kind}")

        if stats is not None:
            stats["analyzed"] = stats.get("analyzed", 0) + 1

        result = verify_developer_grant(candidate)
        canonical = self._entry_identity(candidate)
        self._record_scanned_target(
            candidate.repo_url,
            candidate.activity.updated_at or "",
            verification_status=result.verification_status,
            requires_deep_review=result.requires_deep_review,
            canonical_id=canonical,
            track=TRACK_GRANT,
        )
        outcome = TrackOutcome(
            track=TRACK_GRANT,
            verification_status=result.verification_status,
            opportunity_types=result.opportunity_types,
            is_confirmed_paid=result.is_confirmed_paid,
            friendliness_score=0,
            legitimacy_score=result.legitimacy_score,
            requires_deep_review=result.requires_deep_review,
            reasoning=result.reasoning,
            evidences=result.evidences,
            evaluated_at=datetime.now(timezone.utc).isoformat(),
            payout_platform=result.payout_platform,
            amount="unknown",   # deterministic extraction only; never invented
            evidence_url=strongest_evidence_url(result.evidences) or candidate.repo_url or "",
            suggested_rule="developer-grant",
            roi_summary=result.roi_summary,
        )
        self._log_track_outcome("grant", canonical, outcome)
        if qualified_entries is not None:
            self._apply_track_outcomes(candidate, {TRACK_GRANT: outcome})
        return outcome

    def _create_repo_target_entry(self, candidate: Candidate) -> TargetEntry:
        """Repo-only NEUTRAL base TargetEntry.

        Money metadata (rule/amount/platform/evidence/reasoning) is supplied by the
        qualifying TrackOutcome aggregate, never assumed here.
        """
        return TargetEntry(
            entry_type="repo",
            repo_url=candidate.repo_url or "",
            target=candidate.repo_url or "",
            canonical_id=self._entry_identity(candidate),
            language=candidate.language or "unknown",
            issue_info={},
            rule="",
            status="PENDING",
            stars=candidate.activity.stars,
            bounty_amount="unknown",
            payout_platform="unknown",
            evidence_url="",
            repo_fund_status="unknown",
            friendliness_score=0,
            ai_policy="Neutral",
            diamond_target=False,
            scanned_at=datetime.now(timezone.utc).isoformat(),
            opportunity_types=[],
            evidences=candidate.evidences,
            requires_deep_review=False,
            is_confirmed_paid=False,
            legitimacy_score=0,
            reasoning="",
        )

    def _route_repository_candidate(self, candidate: Candidate) -> None:
        """
        Phase 3A.1 Task 4: Transitional adapter routing repository Candidate to
        MacroTargetData for legacy token-aware batching and AIOrchestrator pipeline.
        This is the ONLY allowed Candidate -> MacroTargetData compatibility path.
        """
        macro = candidate.to_macro_target()
        tokens = macro.estimate_tokens()
        # Phase 3C.1: keep the source candidate so the flush can aggregate its
        # paid_repo outcome into the same canonical target.
        self._ai_pending_queue.append((macro, candidate))
        self._ai_pending_tokens += tokens

    def _create_issue_target_entry(
        self,
        candidate: Candidate,
        verdict: Optional[AIVerdict] = None,
    ) -> TargetEntry:
        """Helper to create TargetEntry for issue-native candidates (real issue fields, no dummies)."""
        issue_info = {
            "number": candidate.issue_number if candidate.issue_number is not None else 0,
            "title": candidate.issue_title or "",
            "body": (candidate.body_content or "")[:1000],
            "state": candidate.issue_state or "OPEN",
        }
        status = verdict.verification_status if verdict else VERIFICATION_SUSPECTED
        review = verdict.requires_deep_review if verdict else True
        paid = verdict.is_confirmed_paid if verdict else False
        payout = candidate.signals.payout_platform or (verdict.payout_platform if verdict else "unknown")
        bounty = candidate.signals.bounty_amount or (verdict.funding_scale if verdict else "unknown")
        try:
            canonical = candidate.canonical_id
        except ValueError:
            canonical = candidate.target_url

        return TargetEntry(
            entry_type="issue",
            repo_url=candidate.repo_url or "",
            target=candidate.target_url,
            canonical_id=canonical,
            language=candidate.language or "unknown",
            issue_info=issue_info,
            rule=verdict.suggested_rule if verdict else "issue-bounty",
            verification_status=status,
            status="PENDING",
            stars=candidate.activity.stars,
            bounty_amount=bounty,
            payout_platform=payout,
            evidence_url=candidate.issue_url or (verdict.evidence_url if verdict else ""),
            # Phase 3B.2: a paid issue does NOT prove repository-level funding.
            repo_fund_status=candidate.funding_data.repo_fund_status if candidate.funding_data else "unknown",
            priority_score=verdict.priority_score if verdict else "Review Required",
            roi_summary=verdict.roi_summary if verdict else f"Candidate issue #{candidate.issue_number}: requires deep review",
            friendliness_score=verdict.friendliness_score if verdict else 0,
            ai_policy=candidate.signals.ai_policy or "Neutral",
            diamond_target=verdict.diamond_target if verdict else False,
            scanned_at=datetime.now(timezone.utc).isoformat(),
            opportunity_types=candidate.opportunity_types,
            evidences=candidate.evidences,
            requires_deep_review=review,
            is_confirmed_paid=paid,
            legitimacy_score=verdict.legitimacy_score if verdict else 5,
            reasoning=verdict.reasoning if verdict else "Candidate-native issue evaluation: routed to suspected review",
        )

    def _route_issue_candidate(
        self,
        candidate: Candidate,
        qualified_entries: Optional[List[TargetEntry]] = None,
        stats: Optional[dict] = None,
    ) -> TrackOutcome:
        """
        Phase 3B/3C.1: paid-issue route -> TrackOutcome.
        verify -> record history (canonical_id, paid_issue track) -> outcome.
        Never converts CandidateKind.ISSUE to MacroTargetData.
        """
        if candidate.candidate_kind != CandidateKind.ISSUE:
            raise ValueError(f"Expected CandidateKind.ISSUE, got {candidate.candidate_kind}")

        if stats is not None:
            stats["analyzed"] = stats.get("analyzed", 0) + 1

        result = verify_paid_issue_candidate(
            candidate,
            fresh_days=self._config.paid_issue_fresh_days,
            stale_days=self._config.paid_issue_stale_days,
        )
        # Phase 11: semantic review only where deterministic facts are ambiguous.
        # AI never sets VERIFIED; it may only promote/revive/suppress through the
        # centralized reconciliation, and the money gate still decides at the end.
        if self._semantic_reviewer is not None and self._semantic_reviewer.enabled:
            try:
                if should_run_semantic_review(candidate, result):
                    decision, packet = self._semantic_reviewer.review(candidate, result)
                    result = apply_semantic_review(
                        candidate, result, decision, packet, self._config)
            except Exception as exc:
                logger.warning("Semantic review skipped for %s: %s", candidate.target_url, exc)
        canonical = self._entry_identity(candidate)
        self._record_scanned_target(
            candidate.target_url,
            candidate.activity.updated_at or "",
            verification_status=result.verification_status,
            requires_deep_review=result.requires_deep_review,
            canonical_id=canonical,
            track="paid_issue",
        )

        actionable = any(
            (p.query_family or "") == "actionable_paid" for p in candidate.discovery_provenance)
        outcome = TrackOutcome(
            track=TRACK_PAID_ISSUE,
            verification_status=result.verification_status,
            opportunity_types=result.opportunity_types,
            is_confirmed_paid=result.is_confirmed_paid,
            friendliness_score=0,
            legitimacy_score=result.legitimacy_score,
            requires_deep_review=result.requires_deep_review,
            reasoning=result.reasoning,
            evidences=result.evidences,
            evaluated_at=datetime.now(timezone.utc).isoformat(),
            payout_platform=result.payout_platform,
            # Phase 9: amount/url come from the canonical winning payment evidence.
            amount=result.funding_scale,
            evidence_url=(result.payment_source_url or candidate.issue_url
                          or strongest_evidence_url(result.evidences) or ""),
            suggested_rule="issue-bounty",
            roi_summary=result.roi_summary,
            claimability_status=result.claimability_status,
            claimability_reason=result.claimability_reason,
            payment_verified=result.payment_verified,
            payment_state=result.payment_state,
            payment_source=result.payment_source,
            payment_evidence_type=result.payment_evidence_type,
            payment_actor=result.payment_actor,
            payment_timestamp=result.payment_timestamp,
            payment_claim=result.payment_claim,
            from_actionable_paid=actionable,
            freshness_status=result.freshness_status,
            freshness_reason=result.freshness_reason,
            last_relevant_activity_at=result.last_relevant_activity_at,
            freshness_age_days=result.freshness_age_days,
            semantic_reviewed=result.semantic_reviewed,
            semantic_source=result.semantic_source,
            semantic_reconciliation=result.semantic_reconciliation,
            semantic_reason=result.semantic_reason,
            semantic_valid_spans=result.semantic_valid_spans,
            semantic_rejected_spans=result.semantic_rejected_spans,
        )
        self._log_track_outcome("paid issue", canonical, outcome)

        if qualified_entries is not None:
            self._apply_track_outcomes(candidate, {"paid_issue": outcome})
        return outcome

    def _canonical_repo_id(self, macro) -> str:
        """Stable repo identity for history/sink, consistent with _create_target_entry."""
        if getattr(macro, "repo_node_id", None):
            return f"github:repo:{macro.repo_node_id}"
        return f"repo:{getattr(macro, 'repo_name_with_owner', '') or macro.repo_url}"

    def _create_target_entry(self, macro, verdict) -> TargetEntry:
        return TargetEntry(
            repo_url=macro.repo_url,
            canonical_id=self._canonical_repo_id(macro),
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
        """Atomically merge and write results to target_repo.json and downstream handoff manifest."""
        # SAFETY CATCH #2: Pydantic V2 Alias Serialization
        # Use by_alias=True so 'target' field (alias of repo_url) is included
        entries_to_write = [t.model_dump(by_alias=True) for t in self._target_results]

        sink_path = Path(self._config.resolved_repo_path)
        self._atomic_write_sink(sink_path, entries_to_write)

        # Phase G (§40) & §22: Clean downstream handoff manifest for agent execution
        handoff_items = [
            h.model_dump()
            for t in self._target_results
            if (h := t.to_downstream_handoff()) is not None
        ]
        disqualified_keys: Set[str] = set()
        for t in self._target_results:
            if t.to_downstream_handoff() is None:
                disqualified_keys.update(target_entry_identity_keys(t))

        handoff_path = sink_path.parent / (self._config.handoff_file or "handoff_manifest.json")
        self._atomic_update_handoff_manifest(handoff_path, handoff_items, disqualified_keys)

    def _atomic_update_handoff_manifest(
        self, path: Path, qualified_items: List[dict], disqualified_keys: Set[str]
    ) -> None:
        """Phase G: Safely manage handoff manifest across multiple cycles and rescans.

        - Evicts targets that lost qualified condition (e.g. closed/claimed issues).
        - Upserts newly qualified or updated opportunities.
        - Writes honest empty list [] if all previous items were disqualified.
        """
        if not qualified_items and not path.exists():
            return

        existing: List[dict] = []
        if path.exists():
            try:
                existing = json.loads(path.read_bytes())
                if not isinstance(existing, list):
                    existing = []
            except Exception:
                existing = []

        # 1. Prune any items in existing that match disqualified keys
        surviving: List[dict] = []
        for item in existing:
            item_keys = target_entry_identity_keys(item)
            if not any(k in disqualified_keys for k in item_keys):
                surviving.append(item)

        # 2. Upsert new qualified items
        merged_list: List[dict] = []
        key_index: Dict[str, int] = {}

        def upsert(item: dict) -> None:
            keys = target_entry_identity_keys(item)
            if not keys:
                return
            for k in keys:
                if k in key_index:
                    pos = key_index[k]
                    merged_list[pos] = item  # replace with latest qualified state
                    for k2 in keys:
                        key_index.setdefault(k2, pos)
                    return
            pos = len(merged_list)
            merged_list.append(item)
            for k in keys:
                key_index.setdefault(k, pos)

        for item in surviving:
            upsert(item)
        for item in qualified_items:
            upsert(item)

        final_list = merged_list
        if not final_list and not path.exists():
            return

        # Atomically write final_list
        temp_name = None
        max_retries = 3
        for attempt in range(max_retries):
            try:
                with tempfile.NamedTemporaryFile("w+", delete=False, dir=path.parent, prefix=".gitscan-handoff-tmp-", encoding="utf-8") as tf:
                    json.dump(final_list, tf, indent=2)
                    tf.flush()
                    os.fsync(tf.fileno())
                    temp_name = tf.name
                os.replace(temp_name, path)
                temp_name = None
                logger.info("💾 HANDOFF MANIFEST UPDATED: %s (%d items)", path.name, len(final_list))
                return
            except Exception as exc:
                logger.warning("[HANDOFF] Attempt %d/%d failed to write %s: %s", attempt + 1, max_retries, path.name, exc)
                if temp_name and os.path.exists(temp_name):
                    try:
                        os.remove(temp_name)
                    except Exception:
                        pass
                if attempt == max_retries - 1:
                    try:
                        path.write_text(json.dumps(final_list, indent=2), encoding="utf-8")
                    except Exception as final_exc:
                        logger.critical("CRITICAL: Failed to write handoff %s: %s", path.name, final_exc)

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

        # Phase 3B.2: upsert by identity keys so multiple issues of one repo never
        # collide, and a rescan replaces only the record it identifies.
        merged_list: List[dict] = []
        key_index: Dict[str, int] = {}

        def upsert(item: dict) -> None:
            keys = target_entry_identity_keys(item)
            if not keys:
                return
            for k in keys:
                if k in key_index:
                    pos = key_index[k]
                    merged_list[pos] = _merge_sink_records(merged_list[pos], item)
                    for k2 in keys:
                        key_index.setdefault(k2, pos)
                    return
            pos = len(merged_list)
            merged_list.append(item)
            for k in keys:
                key_index.setdefault(k, pos)

        for item in existing:
            upsert(item)
        for item in new_data:
            upsert(item)

        final_list = merged_list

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
