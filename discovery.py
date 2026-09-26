"""
Discovery Foundation Module (Phase 3A + Phase 3B)

Architectural foundation for multi-channel discovery.
Provides:
  - DiscoveryChannel (Protocol)
  - DiscoveryContext
  - DiscoveryBatch (Phase 3B typed result with cursor metadata)
  - DiscoveryCoverageState
  - CandidateUnion (deterministic deduplication, evidence/provenance merge)
  - MacroRepositoryDiscoveryChannel (transitional adapter wrapping legacy macro search)
  - NullIssueDiscoveryChannel (fixture/test issue channel)
  - PaidIssueDiscoveryChannel (Phase 3B real GitHub issue search -> CandidateKind.ISSUE)
  - HistoryPolicy / should_skip_candidate
  - Candidate prefiltering (isolating repo hard filters from issue candidates)
"""

import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Protocol, Tuple, Union, runtime_checkable

from pydantic import BaseModel, Field

from models import (
    Candidate,
    CandidateKind,
    DiscoveryProvenance,
    Evidence,
    EvidenceScope,
    EvidenceStrength,
    EvidenceType,
    EVIDENCE_AUTHORITY_RANK,
    IssueComment,
    MacroTargetData,
    OpportunityType,
    OpportunitySignals,
    ActivityMetrics,
    VERIFICATION_SUSPECTED,
    candidate_repo_identity,
)
from github_client import GitHubClient
from paid_issues import (
    ISSUE_SPECIFIC_PAID_TYPES,
    detect_bounty_amount,
    detect_platform,
    extract_issue_evidence,
    has_explicit_negative_issue_evidence,
    is_authorized_issue_evidence,
)
from friendly_repos import (
    FRIENDLY_STALE_DAYS,
    extract_friendly_evidence,
    friendly_score as friendly_repo_score,
)
from security_bounties import (
    SECURITY_QUERY_FAMILIES,
    build_security_repo_queries,
    extract_security_evidence,
)
from grants import (
    GRANT_QUERY_FAMILIES,
    build_grant_repo_queries,
    extract_grant_evidence,
)

logger = logging.getLogger("gitscan.discovery")


# ── Task 2: Discovery Context Model ───────────────────────────────────────────

class DiscoveryContext(BaseModel):
    """
    Compact typed representation of one discovery scan slice or slice parameters.
    """
    channel_name: str = Field(..., description="Target channel name, e.g. 'macro_repository'")
    query_family: str = Field(default="ecosystem_shards", description="Query family or category")
    language: Optional[str] = Field(default=None, description="Target programming language")
    star_min: Optional[int] = Field(default=None, description="Lower star bound")
    star_max: Optional[int] = Field(default=None, description="Upper star bound")
    date_start: Optional[str] = Field(default=None, description="Pushed after date (YYYY-MM-DD)")
    date_end: Optional[str] = Field(default=None, description="Pushed before date (YYYY-MM-DD)")
    cursor: Optional[str] = Field(default=None, description="Pagination cursor")
    page: int = Field(default=1, description="Page number")


# ── Timestamp Comparison Helper (Phase 3A.1 Task 12) ───────────────────────────

def select_newest_iso_timestamp(ts1: Optional[str], ts2: Optional[str]) -> Optional[str]:
    """
    Select the most recent valid ISO timestamp between two timestamp strings (Task 12).
    Safely handles None, empty strings, timezone offsets, and malformed strings.
    If one is valid and the other invalid/missing, the valid one wins.
    If both are invalid, returns the first non-empty string or None.
    """
    def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
        if not ts or not isinstance(ts, str) or not ts.strip():
            return None
        clean = ts.strip()
        try:
            return datetime.fromisoformat(clean.replace("Z", "+00:00"))
        except ValueError:
            try:
                dt = datetime.strptime(clean, "%Y-%m-%d")
                return dt.replace(tzinfo=timezone.utc)
            except ValueError:
                return None

    dt1 = _parse_iso(ts1)
    dt2 = _parse_iso(ts2)

    if dt1 is not None and dt2 is not None:
        if dt1.tzinfo is None and dt2.tzinfo is not None:
            dt1 = dt1.replace(tzinfo=timezone.utc)
        elif dt2.tzinfo is None and dt1.tzinfo is not None:
            dt2 = dt2.replace(tzinfo=timezone.utc)
        return ts1 if dt1 >= dt2 else ts2
    elif dt1 is not None:
        return ts1
    elif dt2 is not None:
        return ts2
    else:
        return ts1 or ts2 or None


def select_oldest_iso_timestamp(ts1: Optional[str], ts2: Optional[str]) -> Optional[str]:
    """Phase 10: the earlier of two valid ISO timestamps (issue creation never
    moves forward, so the oldest observation is the true creation time)."""
    newer = select_newest_iso_timestamp(ts1, ts2)
    if newer is None:
        return None
    return ts2 if newer == ts1 else ts1


# ── Task 1: Discovery Channel Contract ────────────────────────────────────────

class DiscoveryQueryProgress(BaseModel):
    """Phase 3B.1: per-query-variant pagination progress (independent GitHub cursor).

    `language`/`date_start`/`date_end` are the dimensions ACTUALLY applied to the
    query (None = not applied), so coverage never claims dimensions it didn't use.
    """
    query_family: str
    query_variant: str
    query: str
    end_cursor: Optional[str] = None
    has_next_page: bool = False
    total_found: int = 0
    language: Optional[str] = None
    date_start: Optional[str] = None
    date_end: Optional[str] = None


class DiscoveryBatch(BaseModel):
    """Phase 3B/3B.1: typed discovery result carrying candidates plus cursor metadata.

    `query_progress` is authoritative for channels running many queries (paid_issue).
    Legacy top-level `end_cursor`/`has_next_page` remain for single-query channels.
    """
    candidates: List[Candidate] = Field(default_factory=list)
    end_cursor: Optional[str] = None
    has_next_page: bool = False
    total_found: int = 0
    query_progress: List[DiscoveryQueryProgress] = Field(default_factory=list)


def _coerce_batch(result: Any) -> DiscoveryBatch:
    """Backward-compatible coercion: List[Candidate] -> DiscoveryBatch."""
    if isinstance(result, DiscoveryBatch):
        return result
    cands = list(result) if isinstance(result, (list, tuple)) else []
    return DiscoveryBatch(candidates=cands, total_found=len(cands))


@runtime_checkable
class DiscoveryChannel(Protocol):
    """
    Standard contract for all candidate discovery sources.
    Every channel produces Candidate objects, never legacy MacroTargetData.
    Phase 3B: discover() returns DiscoveryBatch (candidates + cursor metadata).
    Legacy List[Candidate] returns are coerced via _coerce_batch.
    """
    name: str
    query_family: str

    def discover(self, context: DiscoveryContext) -> DiscoveryBatch:
        ...


# ── Task 11: Discovery Coverage State Model ───────────────────────────────────

_UPPER_BOUND_RE = re.compile(r"updated:(?:<=|<|\d{4}-\d{2}-\d{2}\.\.)")


def _query_has_upper_bound(query: str) -> bool:
    """True only if the query text applies an upper date bound (Phase 3C pre-flight 1)."""
    return bool(_UPPER_BOUND_RE.search(query or ""))


class DiscoveryCoverageState(BaseModel):
    """
    Structured coverage tracking across channels, query families, languages, and slices.
    Complements and wraps SearchSpaceSharder for multi-channel scalability.
    """
    coverage_shards: Dict[str, Dict[str, Any]] = Field(default_factory=dict)

    @staticmethod
    def make_shard_key(context: DiscoveryContext) -> str:
        s_min = context.star_min if context.star_min is not None else "*"
        s_max = context.star_max if context.star_max is not None else "*"
        d_start = context.date_start or "*"
        d_end = context.date_end or "*"
        lang = context.language or "all"
        return f"{context.channel_name}|{context.query_family}|{lang}|{s_min}-{s_max}|{d_start}..{d_end}"

    @staticmethod
    def make_variant_key(
        channel_name: str,
        query_family: str,
        query_variant: str,
        language: Optional[str] = None,
        date_start: Optional[str] = None,
        date_end: Optional[str] = None,
    ) -> str:
        """Phase 3B.1/3C: query-variant key (no star range — not star-sharded).

        `date_end` appears ONLY when the query actually applies an upper bound
        (Phase 3C pre-flight 1): a `updated:>=X` query must not claim a date_end
        dimension it never used.
        """
        base = (
            f"{channel_name}|{query_family}|{query_variant}|"
            f"{language or 'all'}|{date_start or '*'}"
        )
        return f"{base}_{date_end}" if date_end else base

    def get_query_progress(
        self,
        channel_name: str,
        query_family: str,
        query_variant: str,
        language: Optional[str] = None,
        date_start: Optional[str] = None,
        date_end: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Centralized per-variant cursor lookup used for resume decisions.

        Tries the canonical (applied-dimensions) key first, then the pre-3C
        legacy key that always carried a date_end suffix.
        """
        key = self.make_variant_key(channel_name, query_family, query_variant, language, date_start)
        if key in self.coverage_shards:
            return self.coverage_shards[key]
        if date_end:
            legacy = f"{key}_{date_end}"
            if legacy in self.coverage_shards:
                return self.coverage_shards[legacy]
        return None

    def record_query_progress(
        self,
        channel_name: str,
        progress: "DiscoveryQueryProgress",
        date_end: Optional[str] = None,
    ) -> str:
        """Persist one query variant's cursor under its own variant key.

        Phase 3C pre-flight 1: `date_end` is only part of the identity when the
        query itself applies an upper bound, so coverage always matches the query.
        """
        applied_date_end = (
            progress.date_end if progress.date_end is not None
            else (date_end if _query_has_upper_bound(progress.query) else None)
        )
        key = self.make_variant_key(
            channel_name, progress.query_family, progress.query_variant,
            progress.language, progress.date_start, applied_date_end,
        )
        self.coverage_shards[key] = {
            "channel": channel_name,
            "channel_name": channel_name,
            "query_family": progress.query_family,
            "query_variant": progress.query_variant,
            "query": progress.query,
            "language": progress.language,
            "date_start": progress.date_start,
            "date_end": applied_date_end,
            "total_found": progress.total_found,
            "end_cursor": progress.end_cursor,
            "has_next_page": progress.has_next_page,
            "last_scanned_at": datetime.now(timezone.utc).isoformat(),
        }
        return key

    def record_progress(
        self,
        context: DiscoveryContext,
        total_found: int,
        end_cursor: Optional[str] = None,
        has_next_page: bool = False,
        query_variant: Optional[str] = None,
    ) -> None:
        key = self.make_shard_key(context)
        self.coverage_shards[key] = {
            "channel": context.channel_name,
            "channel_name": context.channel_name,
            "query_family": context.query_family,
            "query_variant": query_variant or context.query_family,
            "language": context.language,
            "star_min": context.star_min,
            "star_max": context.star_max,
            "date_start": context.date_start,
            "date_end": context.date_end,
            "total_found": total_found,
            "end_cursor": end_cursor,
            "has_next_page": has_next_page,
            "last_scanned_at": datetime.now(timezone.utc).isoformat(),
        }

    def is_covered(self, context: DiscoveryContext) -> bool:
        key = self.make_shard_key(context)
        return key in self.coverage_shards

    def save_to_file(self, file_path: Union[Path, str]) -> None:
        """Atomically persist coverage state via tempfile rename (Phase 3A.1 Task 8)."""
        p = Path(file_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        temp_file = p.with_suffix(f".tmp.{os.getpid()}")
        payload = self.model_dump_json(indent=2)
        with open(temp_file, "w", encoding="utf-8") as f:
            f.write(payload)
        temp_file.replace(p)

    @classmethod
    def load_from_file(cls, file_path: Union[Path, str]) -> DiscoveryCoverageState:
        """Load coverage state from disk (Phase 3A.1 Task 8)."""
        p = Path(file_path)
        if not p.exists():
            return cls()
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            return cls.model_validate(data)
        except Exception as e:
            logger.warning("Failed to load discovery coverage from %s (%s); starting fresh", p, e)
            return cls()


# ── Task 5: Candidate Union & Deterministic Merge Logic ────────────────────────

class CandidateUnion:
    """
    Deterministic candidate collector and deduplicator.
    Merges candidates based on canonical_id (Task 3 & 5) while preserving:
      - Discovery provenance union (all unique sources)
      - Evidence preservation (stronger confidence/authority on collision, both on conflict)
      - Opportunity type union
      - Best-known metadata and activity metrics
    """
    def __init__(self) -> None:
        self._candidates: Dict[str, Candidate] = {}

    def add(self, candidate: Candidate) -> None:
        cid = candidate.canonical_id
        if cid not in self._candidates:
            self._candidates[cid] = candidate
            return

        existing = self._candidates[cid]
        merged = self._merge_candidates(existing, candidate)
        self._candidates[cid] = merged

    def extend(self, candidates: Iterable[Candidate]) -> None:
        for c in candidates:
            self.add(c)

    def values(self) -> List[Candidate]:
        return list(self._candidates.values())

    def __len__(self) -> int:
        return len(self._candidates)

    def __getitem__(self, key: str) -> Candidate:
        return self._candidates[key]

    def __contains__(self, key: str) -> bool:
        return key in self._candidates

    @classmethod
    def _merge_candidates(cls, c1: Candidate, c2: Candidate) -> Candidate:
        """
        Merge two Candidate objects representing the same entity into one.
        Ensures no loss of evidence, provenance, or opportunity hints.
        """
        # 1. Merge Provenance: unique by (channel, query_family, query, source_ref)
        provenance_map: Dict[Tuple[str, str, Optional[str], Optional[str]], DiscoveryProvenance] = {}
        for p in c1.discovery_provenance + c2.discovery_provenance:
            pkey = (p.channel, p.query_family, p.query, p.source_ref)
            if pkey not in provenance_map:
                provenance_map[pkey] = p

        merged_provenance = list(provenance_map.values())

        # 2. Merge Evidences: unique by (evidence_type, source_kind, source_url, extracted_claim)
        # Phase 3A.1 Task 13: Deterministic authority rank ordering:
        # 1. Stronger authority (PLATFORM_CONFIRMED=4, AUTHORIZED=3, FIRST_PARTY=2, WEAK=1, NONE=0)
        # 2. supports_paid_claim flag
        # 3. Confidence score
        # Prevents WEAK / 0.99 from replacing AUTHORIZED / 0.90 on collision.
        evidence_map: Dict[Tuple[str, str, Optional[str], str, str], Evidence] = {}
        for e in c1.evidences + c2.evidences:
            ekey = (e.evidence_type, e.source_kind, e.source_url, e.extracted_claim, str(e.scope))
            if ekey not in evidence_map:
                evidence_map[ekey] = e
            else:
                existing_e = evidence_map[ekey]
                e_rank = EVIDENCE_AUTHORITY_RANK.get(
                    e.evidence_strength.value if hasattr(e.evidence_strength, "value") else str(e.evidence_strength), 0
                )
                ex_rank = EVIDENCE_AUTHORITY_RANK.get(
                    existing_e.evidence_strength.value if hasattr(existing_e.evidence_strength, "value") else str(existing_e.evidence_strength), 0
                )
                # Phase 8: on an otherwise equal collision prefer the NEWER
                # timestamp so current payment state is never replaced by a
                # stale duplicate from another query variant (ISO-8601 sorts).
                e_score = (e_rank, 1 if e.supports_paid_claim else 0, e.confidence,
                           e.timestamp or "")
                ex_score = (ex_rank, 1 if existing_e.supports_paid_claim else 0, existing_e.confidence,
                            existing_e.timestamp or "")
                if e_score > ex_score:
                    evidence_map[ekey] = e

        merged_evidences = list(evidence_map.values())

        # 3. Merge Opportunity Types: set union
        merged_opp_types = list(dict.fromkeys(c1.opportunity_types + c2.opportunity_types))

        # 4. Merge Opportunity Signals: logical OR / richest values
        s1 = c1.signals
        s2 = c2.signals
        merged_signals = OpportunitySignals(
            has_contributor_reward=s1.has_contributor_reward or s2.has_contributor_reward,
            has_project_funding_only=s1.has_project_funding_only or s2.has_project_funding_only,
            has_security_bounty=s1.has_security_bounty or s2.has_security_bounty,
            has_active_issue_bounty=s1.has_active_issue_bounty or s2.has_active_issue_bounty,
            has_developer_grant=s1.has_developer_grant or s2.has_developer_grant,
            is_friendly_only=s1.is_friendly_only or s2.is_friendly_only,
            # Phase 3A.1 Task 11: Negative signals must use OR semantics so that an
            # observed negative state discovered in any channel is never erased by a
            # default False from another channel.
            is_discontinued=s1.is_discontinued or s2.is_discontinued,
            is_closed_prs=s1.is_closed_prs or s2.is_closed_prs,
            payout_platform=s1.payout_platform or s2.payout_platform,
            bounty_amount=s1.bounty_amount or s2.bounty_amount,
            ai_policy=s1.ai_policy if s1.ai_policy != "Neutral" else s2.ai_policy,
        )

        # 5. Merge Activity Metrics: highest counts, most recent updated_at (Phase 3A.1 Task 12)
        a1 = c1.activity
        a2 = c2.activity
        merged_activity = ActivityMetrics(
            stars=max(a1.stars, a2.stars),
            forks=max(a1.forks, a2.forks),
            merged_prs=max(a1.merged_prs, a2.merged_prs),
            closed_prs=max(a1.closed_prs, a2.closed_prs),
            open_issues=max(a1.open_issues, a2.open_issues),
            closed_issues=max(a1.closed_issues, a2.closed_issues),
            comments_count=max(a1.comments_count, a2.comments_count),
            updated_at=select_newest_iso_timestamp(a1.updated_at, a2.updated_at),
            # Phase 3C: negative repository state must never be erased by a peer
            # channel that didn't observe it (same OR semantics as is_discontinued).
            is_archived=a1.is_archived or a2.is_archived,
            is_disabled=a1.is_disabled or a2.is_disabled,
        )

        # 6. Preserve Node IDs and Metadata
        repo_node_id = c1.repo_node_id or c2.repo_node_id
        issue_node_id = c1.issue_node_id or c2.issue_node_id
        issue_state = c1.issue_state or c2.issue_state
        issue_num = c1.issue_number if c1.issue_number is not None else c2.issue_number
        issue_title = c1.issue_title or c2.issue_title
        issue_url = c1.issue_url or c2.issue_url
        description = c1.description if len(c1.description) >= len(c2.description) else c2.description
        body_content = c1.body_content if len(c1.body_content) >= len(c2.body_content) else c2.body_content
        language = c1.language or c2.language
        funding_data = c1.funding_data or c2.funding_data

        # Phase 6/7: issue verification inputs (claimability + authority) must
        # survive the merge — production sees one issue via many query variants.
        # Phase 8: body text and its effective timestamp stay paired — identical
        # bodies take the newest timestamp, different bodies keep their own.
        if c1.issue_body_full == c2.issue_body_full:
            issue_body_full = c1.issue_body_full
            issue_body_effective_at = select_newest_iso_timestamp(
                c1.issue_body_effective_at, c2.issue_body_effective_at)
        elif len(c1.issue_body_full) >= len(c2.issue_body_full):
            issue_body_full, issue_body_effective_at = (
                c1.issue_body_full, c1.issue_body_effective_at)
        else:
            issue_body_full, issue_body_effective_at = (
                c2.issue_body_full, c2.issue_body_effective_at)
        issue_comments = list(c1.issue_comments)
        known_comments = {(cm.url or cm.body[:80]) for cm in issue_comments}
        for cm in c2.issue_comments:
            key = cm.url or cm.body[:80]
            if key not in known_comments:
                known_comments.add(key)
                issue_comments.append(cm)
        issue_assignees = list(dict.fromkeys(c1.issue_assignees + c2.issue_assignees))
        issue_labels = list(dict.fromkeys(c1.issue_labels + c2.issue_labels))

        return Candidate(
            candidate_id=c1.candidate_id or c2.candidate_id,
            candidate_kind=c1.candidate_kind,
            repo_name_with_owner=c1.repo_name_with_owner or c2.repo_name_with_owner,
            repo_url=c1.repo_url or c2.repo_url,
            repo_node_id=repo_node_id,
            issue_node_id=issue_node_id,
            issue_number=issue_num,
            issue_state=issue_state,
            issue_updated_at=select_newest_iso_timestamp(c1.issue_updated_at, c2.issue_updated_at),
            issue_created_at=select_oldest_iso_timestamp(c1.issue_created_at, c2.issue_created_at),
            issue_body_full=issue_body_full,
            issue_body_effective_at=issue_body_effective_at,
            issue_author_association=c1.issue_author_association or c2.issue_author_association,
            issue_assignees=issue_assignees,
            issue_labels=issue_labels,
            issue_comments=issue_comments,
            issue_title=issue_title,
            issue_url=issue_url,
            language=language,
            description=description,
            body_content=body_content,
            activity=merged_activity,
            evidences=merged_evidences,
            opportunity_types=merged_opp_types,
            signals=merged_signals,
            funding_data=funding_data,
            discovery_provenance=merged_provenance,
        )


# ── Task 6: Macro Repository Discovery Channel ────────────────────────────────

class MacroRepositoryDiscoveryChannel:
    """
    Transitional discovery channel wrapping legacy GitHubClient.search_macro_ecosystems.
    Converts MacroTargetData into canonical Candidate domain objects with provenance.
    """
    name: str = "macro_repository"
    query_family: str = "ecosystem_shards"

    def __init__(self, github_client: GitHubClient) -> None:
        self.github_client = github_client

    def discover(self, context: DiscoveryContext) -> DiscoveryBatch:
        lang = context.language or ""
        star_min = context.star_min if context.star_min is not None else 0
        star_max = context.star_max if context.star_max is not None else 5000
        date_start = context.date_start or ""
        date_end = context.date_end or ""

        # Phase 3A.1 Task 1: Call real GitHubClient signature
        macro_targets = self.github_client.search_macro_ecosystems(
            language=lang,
            star_min=star_min,
            star_max=star_max,
            date_start=date_start,
            date_end=date_end,
        )

        now_str = datetime.now(timezone.utc).isoformat()
        candidates: List[Candidate] = []
        for mt in macro_targets:
            cand = Candidate.from_macro_target(mt)
            cand.discovery_provenance.append(
                DiscoveryProvenance(
                    channel=self.name,
                    query_family=context.query_family,
                    query=f"lang:{lang} stars:{star_min}..{star_max}",
                    discovered_at=now_str,
                    source_ref=mt.ref_id or None,
                )
            )
            candidates.append(cand)

        return DiscoveryBatch(candidates=candidates, total_found=len(candidates))


# ── Task 7: Test / Fixture Issue Channel ──────────────────────────────────────

class NullIssueDiscoveryChannel:
    """
    Fixture / test discovery channel demonstrating issue-native discovery.
    Returns CandidateKind.ISSUE objects that flow directly through CandidateUnion
    and evaluation without ever passing through MacroTargetData.
    """
    name: str = "test_issue_channel"
    query_family: str = "test_issues"

    def __init__(self, sample_candidates: Optional[List[Candidate]] = None) -> None:
        self.sample_candidates = sample_candidates or []

    def discover(self, context: DiscoveryContext) -> DiscoveryBatch:
        now_str = datetime.now(timezone.utc).isoformat()
        results: List[Candidate] = []
        for cand in self.sample_candidates:
            c_copy = cand.model_copy(deep=True)
            c_copy.discovery_provenance.append(
                DiscoveryProvenance(
                    channel=self.name,
                    query_family=context.query_family,
                    query="test_issue_query",
                    discovered_at=now_str,
                    source_ref=cand.issue_node_id or f"ISSUE_{cand.issue_number}",
                )
            )
            results.append(c_copy)
        return DiscoveryBatch(candidates=results, total_found=len(results))


# ── Phase 5: diversity-aware candidate ordering ───────────────────────────────

def diversify_by_repo(candidates: List[Candidate]) -> List[Candidate]:
    """Round-robin candidates by repository identity (fair bounded windows).

    Deterministic: repositories keep first-seen order; within a repository the
    discovered order is preserved. NOTHING is dropped — the same candidates come
    out, reordered so one high-volume repo cannot monopolize the head of a
    bounded processing window.

    [A1 A2 A3 A4 B1 C1 C2] -> [A1 B1 C1 A2 C2 A3 A4]
    """
    buckets: Dict[str, List[Candidate]] = {}
    for cand in candidates:
        try:
            key = candidate_repo_identity(cand)
        except ValueError:
            key = cand.repo_url or cand.canonical_id
        buckets.setdefault(key, []).append(cand)

    ordered: List[Candidate] = []
    round_index = 0
    while True:
        added = False
        for bucket in buckets.values():
            if round_index < len(bucket):
                ordered.append(bucket[round_index])
                added = True
        if not added:
            return ordered
        round_index += 1


# ── Task 10: Extracted History Skip Decision Helper ───────────────────────────

# Phase 3B & Phase D: bounded issue-search query families (high recall; verification stays strict).
PAID_ISSUE_QUERY_FAMILIES: Dict[str, List[str]] = {
    "bounty_keywords": ['"bounty"', '"bounties"', '"reward"', '"paid"', '"paid issue"', '"cash reward"', '"sponsored issue"'],
    "monetary_signals": ['"USD"', '"USDC"', '"USDT"', "reward USD"],
    "platform_terms": ["algora", "polar", "opire"],
    "bounty_labels": ["label:bounty", "label:reward", "label:paid"],
    "bot_command_signals": ['"/bounty"', '"bounty added"', '"reward added"', '"bounty:"', '"bounty allocated"'],
    # Phase 9 & Phase D: target intersection of paid hint and actionability/onboarding hints
    "actionable_paid": [
        '"bounty" "help wanted"',
        '"reward" "help wanted"',
        '"bounty" "good first issue"',
        '"bounty" "up for grabs"',
        '"bounty" "available to work on"',
        '"reward" "open for contributors"',
        '"bounty" "looking for contributors"',
        '"bounty attached"',
        '"funded issue"',
        'label:bounty label:"help wanted"',
        'label:bounty label:"good first issue"',
        'label:reward label:"help wanted"',
    ],
}


def build_paid_issue_queries(date_start: str = "") -> List[tuple]:
    """Return bounded (family, variant, query) triples; one query per variant.

    Phase 3B.1: adds a bounded `updated:>=YYYY-MM-DD` qualifier from the current
    date context. GitHub ISSUE search is NOT language-qualified here — repository
    language is not applied, so coverage records language=None (global) rather
    than pretending the query is language-specific.
    """
    out: List[tuple] = []
    suffix = " type:issue state:open"
    if date_start:
        suffix += f" updated:>={date_start}"
    for family, variants in PAID_ISSUE_QUERY_FAMILIES.items():
        for variant in variants:
            out.append((family, variant, f"{variant}{suffix}"))
    return out


def candidate_from_issue_node(
    node: Dict[str, Any],
    query_family: str,
    query: str,
    github_client: Optional[Any] = None,
) -> Candidate:
    """Convert one GraphQL Issue node into a CandidateKind.ISSUE candidate.

    A search hit starts as a discovery signal only. Only structured extraction
    (EXPLICIT_REWARD / BOUNTY_COMMAND / PLATFORM_BOT_CONFIRMATION) may set
    supports_paid_claim=True.
    """
    repo = node.get("repository") or {}
    repo_name = repo.get("nameWithOwner") or "unknown"
    repo_url = repo.get("url") or ""
    repo_id = repo.get("id")
    lang_obj = repo.get("primaryLanguage") or {}
    issue_id = node.get("id")
    number = node.get("number")
    title = node.get("title") or ""
    url = node.get("url") or ""
    body = node.get("body") or ""
    state = (node.get("state") or "OPEN").upper()
    author = (node.get("author") or {}).get("login")
    assoc = node.get("authorAssociation")
    created = node.get("createdAt")
    updated = node.get("updatedAt")
    # Phase 8: body edit time (updatedAt is scan freshness only).
    body_effective = node.get("lastEditedAt") or created

    evidences: List[Evidence] = []
    # Phase 8: the title is first-party issue text — same strict money rules apply.
    evidences.extend(extract_issue_evidence(
        title, source_kind="issue_title", source_url=url or None,
        actor=author, actor_association=assoc, timestamp=body_effective,
    ))
    evidences.extend(extract_issue_evidence(
        body, source_kind="issue_body", source_url=url or None,
        actor=author, actor_association=assoc, timestamp=body_effective,
    ))

    # Phase 7: bounded dual window (earliest + latest), deduped by url/body.
    # Payment proof may live in an early comment; claimability needs the latest.
    comment_nodes: List[Dict[str, Any]] = []
    seen_comments = set()
    for key in ("firstComments", "latestComments", "comments"):
        for c in ((node.get(key) or {}).get("nodes") or []):
            if not isinstance(c, dict):
                continue
            ckey = c.get("url") or (c.get("createdAt"), (c.get("body") or "")[:80])
            if ckey in seen_comments:
                continue
            seen_comments.add(ckey)
            comment_nodes.append(c)

    title_hit = bool(title and ("bounty" in title.lower() or "reward" in title.lower()))
    label_names = [ (n or {}).get("name", "") for n in ((node.get("labels") or {}).get("nodes") or []) if isinstance(n, dict) ]
    bounty_label = any("bounty" in (lb or "").lower() or "reward" in (lb or "").lower() for lb in label_names)

    issue_comments = []
    for c in comment_nodes:
        cbody = c.get("body") or ""
        if not cbody.strip():
            continue
        evidences.extend(extract_issue_evidence(
            cbody, source_kind="issue_comment", source_url=c.get("url") or url or None,
            actor=(c.get("author") or {}).get("login"),
            actor_association=c.get("authorAssociation"),
            timestamp=c.get("createdAt"),
        ))
        issue_comments.append(IssueComment(
            body=cbody,
            author=(c.get("author") or {}).get("login"),
            author_association=c.get("authorAssociation"),
            url=c.get("url"),
            created_at=c.get("createdAt"),
            effective_at=c.get("lastEditedAt") or c.get("createdAt"),
        ))

    # Phase D: on-demand intermediate comments retrieval for long threads (>30 comments)
    # when the issue has paid hints but no authorized winning payment evidence yet.
    total_comments_count = (node.get("commentsCount") or {}).get("totalCount", 0) or len(comment_nodes)
    if github_client is not None and hasattr(github_client, "fetch_issue_comments") and issue_id:
        has_payment_hint = (
            title_hit or bounty_label
            or any(w in (title + " " + body).lower() for w in ("bounty", "reward", "$", "usd", "algora", "polar", "opire"))
        )
        has_authorized_evidence = any(
            e.evidence_type in ISSUE_SPECIFIC_PAID_TYPES
            and e.supports_paid_claim
            and e.confidence >= 0.70
            and is_authorized_issue_evidence(e)
            for e in evidences
        )
        if total_comments_count > 30 and has_payment_hint and not has_authorized_evidence:
            first_info = (node.get("firstComments") or {}).get("pageInfo") or {}
            after_cursor = first_info.get("endCursor")
            if after_cursor:
                try:
                    more = github_client.fetch_issue_comments(issue_id, first=30, after_cursor=after_cursor)
                    for c in more.get("nodes", []):
                        if not isinstance(c, dict):
                            continue
                        ckey = c.get("url") or (c.get("createdAt"), (c.get("body") or "")[:80])
                        if ckey in seen_comments:
                            continue
                        seen_comments.add(ckey)
                        comment_nodes.append(c)
                        cbody = c.get("body") or ""
                        if not cbody.strip():
                            continue
                        evidences.extend(extract_issue_evidence(
                            cbody, source_kind="issue_comment", source_url=c.get("url") or url or None,
                            actor=(c.get("author") or {}).get("login"),
                            actor_association=c.get("authorAssociation"),
                            timestamp=c.get("createdAt"),
                        ))
                        issue_comments.append(IssueComment(
                            body=cbody,
                            author=(c.get("author") or {}).get("login"),
                            author_association=c.get("authorAssociation"),
                            url=c.get("url"),
                            created_at=c.get("createdAt"),
                            effective_at=c.get("lastEditedAt") or c.get("createdAt"),
                        ))
                except Exception as exc:
                    logger.debug("Failed on-demand intermediate comments fetch for %s: %s", url, exc)
    assignees = [
        (a or {}).get("login") for a in ((node.get("assignees") or {}).get("nodes") or [])
        if isinstance(a, dict) and (a or {}).get("login")
    ]
    now_str = datetime.now(timezone.utc).isoformat()
    cand = Candidate(
        candidate_id=f"ISSUE_{number}" if number else f"ISSUE_{issue_id or 'unknown'}",
        candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner=repo_name,
        repo_url=repo_url,
        repo_node_id=repo_id,
        issue_node_id=issue_id,
        issue_number=number,
        issue_state=state,
        issue_updated_at=updated,
        issue_created_at=created,
        issue_body_effective_at=body_effective,
        issue_body_full=body,
        issue_author_association=assoc,
        issue_assignees=assignees,
        issue_labels=label_names,
        issue_comments=issue_comments,
        issue_title=title,
        issue_url=url,
        language=lang_obj.get("name") if lang_obj else None,
        description=title,
        body_content=(body or "")[:4000],
        activity=ActivityMetrics(
            stars=repo.get("stargazerCount", 0) or 0,
            comments_count=total_comments_count,
            updated_at=updated,
        ),
        evidences=evidences,
        signals=OpportunitySignals(
            has_active_issue_bounty=False,
            is_discontinued=has_explicit_negative_issue_evidence(
                Candidate(
                    candidate_id="tmp", candidate_kind=CandidateKind.ISSUE,
                    repo_name_with_owner=repo_name, repo_url=repo_url,
                    evidences=evidences,
                )
            ),
            payout_platform=detect_platform([body, title]),
            bounty_amount=detect_bounty_amount([body, title]),
        ),
        discovery_provenance=[
            DiscoveryProvenance(
                channel="paid_issue",
                query_family=query_family,
                query=query,
                discovered_at=now_str,
                source_ref=issue_id or url,
            )
        ],
    )
    # Phase 3B.2: an "active bounty" signal requires issue-specific, authorized
    # evidence — a random user claiming a reward must not raise this flag.
    cand.signals.has_active_issue_bounty = any(
        e.evidence_type in ISSUE_SPECIFIC_PAID_TYPES
        and e.supports_paid_claim
        and e.confidence >= 0.70
        and is_authorized_issue_evidence(e)
        for e in evidences
    )
    if title_hit or bounty_label:
        prov = cand.discovery_provenance[0]
        prov.query = (prov.query or "") + (" [title-hit]" if title_hit else " [label-hit]")
    return cand


# ── Phase 3C: Friendly repository discovery ───────────────────────────────────

# High-recall GitHub repository search families (a hit is never proof of friendliness).
FRIENDLY_REPO_QUERY_FAMILIES: Dict[str, List[str]] = {
    "contribution_signals": ['"good first issue"', '"help wanted"', '"contributions welcome"', '"first contribution"'],
    "contributor_docs": ['"CONTRIBUTING.md"', '"contribution guidelines"'],
    "mentorship_onboarding": ['"new contributors"', '"beginner friendly"', '"newcomers"', '"mentorship"'],
    "external_contribution": ['"pull requests welcome"', '"community contributions"', '"external contributors"'],
}


def build_friendly_repo_queries(date_start: str = "") -> List[tuple]:
    """Bounded (family, variant, query) triples; one query per variant.

    Repository search is not language- or star-qualified here, so coverage records
    language=None rather than pretending those dimensions were applied.
    """
    out: List[tuple] = []
    suffix = " archived:false fork:false"
    if date_start:
        suffix += f" pushed:>={date_start}"
    for family, variants in FRIENDLY_REPO_QUERY_FAMILIES.items():
        for variant in variants:
            out.append((family, variant, f"{variant} in:readme,description{suffix}"))
    return out


def candidate_from_repo_node(node: Dict[str, Any], query_family: str, query: str) -> Candidate:
    """Convert one GraphQL Repository node into a CandidateKind.REPO friendly candidate.

    A search hit is a discovery signal only: friendliness is decided by
    `verify_friendly_repository()` from extracted first-party evidence.
    """
    repo_id = node.get("id")
    repo_url = node.get("url") or ""
    repo_name = node.get("nameWithOwner") or "unknown"
    lang_obj = node.get("primaryLanguage") or {}
    updated = node.get("updatedAt")

    def _text(key: str) -> str:
        obj = node.get(key) or {}
        return obj.get("text", "") if isinstance(obj, dict) else ""

    readme = _text("readme_md") or _text("readme_rst")
    contributing = _text("contributing") or _text("contributing_github")
    coc = _text("code_of_conduct") or _text("code_of_conduct_github")
    governance = _text("governance")

    evidences: List[Evidence] = []
    for text, kind in ((readme, "readme"), (contributing, "contributing_md"),
                       (coc, "code_of_conduct_md"), (governance, "governance_md")):
        if text and text.strip():
            evidences.extend(extract_friendly_evidence(text, source_kind=kind, source_url=repo_url or None))

    # Document presence is itself a first-party onboarding signal.
    def _add_presence(etype: str, source_kind: str, label: str) -> None:
        if any(e.evidence_type == etype and e.source_kind == source_kind for e in evidences):
            return
        evidences.append(Evidence(
            evidence_type=etype,
            source_url=repo_url or None,
            source_kind=source_kind,
            extracted_claim=label,
            confidence=0.85,
            evidence_strength=EvidenceStrength.FIRST_PARTY,
            supports_paid_claim=False,
        ))

    if contributing.strip():
        _add_presence(EvidenceType.CONTRIBUTING_GUIDE.value, "contributing_md", "CONTRIBUTING.md present")
    if coc.strip():
        _add_presence(EvidenceType.CODE_OF_CONDUCT.value, "code_of_conduct_md", "CODE_OF_CONDUCT.md present")

    now_str = datetime.now(timezone.utc).isoformat()
    cand = Candidate(
        candidate_id=f"REPO_{repo_id or repo_name}",
        candidate_kind=CandidateKind.REPO,
        repo_name_with_owner=repo_name,
        repo_url=repo_url,
        repo_node_id=repo_id,
        language=lang_obj.get("name") if lang_obj else None,
        description=node.get("description") or "",
        body_content=(readme or "")[:4000],
        activity=ActivityMetrics(
            stars=node.get("stargazerCount", 0) or 0,
            forks=node.get("forkCount", 0) or 0,
            merged_prs=(node.get("mergedPRs") or {}).get("totalCount", 0) or 0,
            closed_prs=(node.get("closed_prs") or {}).get("totalCount", 0) or 0,
            updated_at=updated,
            is_archived=bool(node.get("isArchived")),
            is_disabled=bool(node.get("isDisabled")),
        ),
        evidences=evidences,
        discovery_provenance=[
            DiscoveryProvenance(
                channel="friendly_repository",
                query_family=query_family,
                query=query,
                discovered_at=now_str,
                source_ref=repo_id or repo_url,
            )
        ],
    )
    cand.signals.is_friendly_only = friendly_repo_score(cand) > 0
    return cand


def _repo_doc_text(node: Dict[str, Any], *keys: str) -> str:
    """First non-empty blob text among the given GraphQL keys."""
    for key in keys:
        obj = node.get(key) or {}
        text = obj.get("text", "") if isinstance(obj, dict) else ""
        if text and text.strip():
            return text
    return ""


def _base_repo_candidate(
    node: Dict[str, Any], *, channel: str, query_family: str, query: str,
    evidences: List[Evidence], body: str, candidate_prefix: str,
) -> Candidate:
    """Shared repo-candidate construction for the security/grant channels."""
    repo_id = node.get("id")
    repo_url = node.get("url") or ""
    lang_obj = node.get("primaryLanguage") or {}
    now_str = datetime.now(timezone.utc).isoformat()
    return Candidate(
        candidate_id=f"{candidate_prefix}_{repo_id or node.get('nameWithOwner') or 'unknown'}",
        candidate_kind=CandidateKind.REPO,
        repo_name_with_owner=node.get("nameWithOwner") or "unknown",
        repo_url=repo_url,
        repo_node_id=repo_id,
        language=lang_obj.get("name") if lang_obj else None,
        description=node.get("description") or "",
        body_content=(body or "")[:4000],
        activity=ActivityMetrics(
            stars=node.get("stargazerCount", 0) or 0,
            forks=node.get("forkCount", 0) or 0,
            updated_at=node.get("updatedAt"),
            is_archived=bool(node.get("isArchived")),
            is_disabled=bool(node.get("isDisabled")),
        ),
        evidences=evidences,
        discovery_provenance=[
            DiscoveryProvenance(
                channel=channel, query_family=query_family, query=query,
                discovered_at=now_str, source_ref=repo_id or repo_url,
            )
        ],
    )


def candidate_from_security_node(node: Dict[str, Any], query_family: str, query: str) -> Candidate:
    """Phase 3D: GraphQL Repository node -> security CandidateKind.REPO.

    SECURITY.md presence alone is discovery input, never proof of payment.
    """
    repo_url = node.get("url") or ""
    readme = _repo_doc_text(node, "readme_md", "readme_rst")
    security = _repo_doc_text(node, "security_md", "security_github_md")
    repo_hint = f"{node.get('nameWithOwner') or ''} {node.get('description') or ''}"

    evidences: List[Evidence] = []
    for text, kind in ((readme, "readme"), (security, "security_md")):
        if text:
            evidences.extend(extract_security_evidence(
                text, source_kind=kind, source_url=repo_url or None, repo_hint=repo_hint))
    if node.get("homepageUrl"):
        evidences.append(Evidence(
            evidence_type=EvidenceType.PLATFORM_LINK.value,
            source_url=node.get("homepageUrl"),
            source_kind="homepage",
            extracted_claim=f"Repository homepage: {node.get('homepageUrl')}",
            confidence=0.60,
            evidence_strength=EvidenceStrength.WEAK,
            supports_paid_claim=False,
            scope=EvidenceScope.SECURITY,
        ))

    cand = _base_repo_candidate(
        node, channel="security_bounty", query_family=query_family, query=query,
        evidences=evidences, body=security or readme, candidate_prefix="SEC",
    )
    cand.signals.has_security_bounty = any(
        e.evidence_type == EvidenceType.SECURITY_BOUNTY_POLICY.value and e.supports_paid_claim
        for e in evidences
    )
    return cand


def candidate_from_grant_node(node: Dict[str, Any], query_family: str, query: str) -> Candidate:
    """Phase 3D: GraphQL Repository node -> developer-grant CandidateKind.REPO."""
    repo_url = node.get("url") or ""
    readme = _repo_doc_text(node, "readme_md", "readme_rst")
    contributing = _repo_doc_text(node, "contributing")
    governance = _repo_doc_text(node, "governance")
    grants_md = _repo_doc_text(node, "grants_md")

    evidences: List[Evidence] = []
    for text, kind in ((readme, "readme"), (contributing, "contributing_md"),
                       (governance, "governance_md"), (grants_md, "grants_md")):
        if text:
            evidences.extend(extract_grant_evidence(text, source_kind=kind, source_url=repo_url or None))

    cand = _base_repo_candidate(
        node, channel="developer_grant", query_family=query_family, query=query,
        evidences=evidences, body=readme, candidate_prefix="GRANT",
    )
    cand.signals.has_developer_grant = any(
        e.evidence_type == EvidenceType.GRANT_PROGRAM.value and e.supports_paid_claim
        for e in evidences
    )
    return cand


class _VariantScheduledChannel:
    """Shared restart-safe per-variant scheduling for multi-query search channels.

    Ordering is derived purely from persisted coverage (Phase 3B.2): fairness must
    not depend on any in-memory pointer, so repeated short processes keep progress.

    Subclasses provide: `_queries(date_start)`, `_search(query, cursor)`,
    `_candidate_from_node(node, family, query)` and `_query_families()`.
    """
    name: str = ""
    query_family: str = ""

    def __init__(
        self,
        github_client: GitHubClient,
        max_families: Optional[int] = None,
        max_queries_per_run: int = 6,
        max_pages_per_variant: int = 1,
        rescan_ttl_seconds: int = 3600,
    ) -> None:
        self.github_client = github_client
        self.max_families = max_families
        self.max_queries_per_run = max_queries_per_run
        self.max_pages_per_variant = max_pages_per_variant
        self.rescan_ttl_seconds = rescan_ttl_seconds
        self.coverage: Optional[DiscoveryCoverageState] = None

    # ── subclass hooks ─────────────────────────────────────────────────────
    def _query_families(self) -> Dict[str, List[str]]:
        raise NotImplementedError

    def _queries(self, date_start: str) -> List[tuple]:
        raise NotImplementedError

    def _search(self, query: str, cursor: Optional[str]) -> Dict[str, Any]:
        raise NotImplementedError

    def _candidate_from_node(self, node: Dict[str, Any], family: str, query: str) -> Candidate:
        raise NotImplementedError

    # ── shared machinery ───────────────────────────────────────────────────
    def attach_coverage(self, coverage_state: DiscoveryCoverageState) -> None:
        """Scanner injects coverage so the channel can resume per-variant cursors."""
        self.coverage = coverage_state

    def _rescan_due(self, entry: Optional[Dict[str, Any]]) -> bool:
        """True when a completed variant may start a fresh cycle again."""
        if not entry:
            return True
        last = entry.get("last_scanned_at")
        if not last:
            return True
        try:
            dt = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
        except ValueError:
            return True
        return (datetime.now(timezone.utc) - dt).total_seconds() >= self.rescan_ttl_seconds

    def _variant_plan(
        self, queries: List[tuple], language: Optional[str], date_start: str, date_end: str,
    ) -> List[tuple]:
        """Restart-safe fair ordering derived purely from persisted coverage.

        Priority: never-scanned -> incomplete (oldest first) -> TTL-expired (oldest first).
        Completed-and-recent variants are omitted. A cursor that is missing while
        `has_next_page` claims otherwise is corrupt: log and restart that variant.
        """
        allowed = None
        if self.max_families is not None:
            allowed = list(self._query_families())[: self.max_families]

        never: List[tuple] = []
        incomplete: List[tuple] = []
        expired: List[tuple] = []
        for family, variant, query in queries:
            if allowed is not None and family not in allowed:
                continue
            entry = None
            if self.coverage is not None:
                entry = self.coverage.get_query_progress(
                    self.name, family, variant, language, date_start, date_end,
                )
            if not entry:
                never.append((family, variant, query, entry))
            elif entry.get("has_next_page") and entry.get("end_cursor"):
                incomplete.append((family, variant, query, entry))
            elif entry.get("has_next_page") and not entry.get("end_cursor"):
                # Corrupt state: no cursor to resume from. Restart safely rather
                # than silently treating the variant as completed.
                logger.warning(
                    "[%s] corrupt coverage for variant %r (has_next_page=True, end_cursor=None) — restarting variant",
                    self.name, variant,
                )
                never.append((family, variant, query, entry))
            elif self._rescan_due(entry):
                expired.append((family, variant, query, entry))
        incomplete.sort(key=lambda t: str(t[3].get("last_scanned_at") or ""))
        expired.sort(key=lambda t: str(t[3].get("last_scanned_at") or ""))
        return never + incomplete + expired

    def discover(self, context: DiscoveryContext) -> DiscoveryBatch:
        date_start = context.date_start or ""
        date_end = context.date_end or ""
        language = None  # Neither issue nor repo search is language-qualified here.
        queries = self._queries(date_start)

        union = CandidateUnion()
        progress_list: List[DiscoveryQueryProgress] = []
        executed = pages = raw = 0

        for family, variant, query, entry in self._variant_plan(queries, language, date_start, date_end):
            if executed >= self.max_queries_per_run:
                break

            cursor = entry["end_cursor"] if (entry and entry.get("has_next_page") and entry.get("end_cursor")) else None
            page = self._search(query, cursor)
            executed += 1
            pages += page.get("pages_fetched", 1 if page.get("nodes") else 0)
            nodes = [n_ for n_ in page.get("nodes", []) if isinstance(n_, dict)]
            raw += len(nodes)
            for node in nodes:
                union.add(self._candidate_from_node(node, family, query))

            progress_list.append(DiscoveryQueryProgress(
                query_family=family,
                query_variant=variant,
                query=query,
                end_cursor=page.get("end_cursor"),
                has_next_page=bool(page.get("has_next_page")),
                total_found=page.get("total_found", 0) or 0,
                language=language,
                date_start=date_start,
            ))

        unique = len(union)
        logger.info(
            "[%s] queries=%d pages=%d raw_nodes=%d unique_candidates=%d dedup_ratio=%.2f",
            self.name, executed, pages, raw, unique, (1 - unique / raw) if raw else 0.0,
        )

        return DiscoveryBatch(
            candidates=union.values(),
            end_cursor=progress_list[-1].end_cursor if progress_list else None,
            has_next_page=any(p.has_next_page for p in progress_list),
            total_found=sum(p.total_found for p in progress_list),
            query_progress=progress_list,
        )


class PaidIssueDiscoveryChannel(_VariantScheduledChannel):
    """Phase 3B: real GitHub issue search -> CandidateKind.ISSUE (never MacroTargetData)."""
    name: str = "paid_issue"
    query_family: str = "paid_issue_search"

    def _query_families(self) -> Dict[str, List[str]]:
        return PAID_ISSUE_QUERY_FAMILIES

    def _queries(self, date_start: str) -> List[tuple]:
        return build_paid_issue_queries(date_start=date_start)

    def _search(self, query: str, cursor: Optional[str]) -> Dict[str, Any]:
        return self.github_client.search_paid_issues(
            query, cursor=cursor, max_pages=self.max_pages_per_variant,
        )

    def _candidate_from_node(self, node: Dict[str, Any], family: str, query: str) -> Candidate:
        return candidate_from_issue_node(node, family, query, github_client=self.github_client)


class FriendlyRepositoryDiscoveryChannel(_VariantScheduledChannel):
    """Phase 3C: real GitHub repository search -> CandidateKind.REPO (friendly-only capable).

    Scheduling reuses the restart-safe per-variant coverage plan.
    """
    name: str = "friendly_repository"
    query_family: str = "friendly_repo_search"

    def _query_families(self) -> Dict[str, List[str]]:
        return FRIENDLY_REPO_QUERY_FAMILIES

    def _queries(self, date_start: str) -> List[tuple]:
        return build_friendly_repo_queries(date_start=date_start)

    def _search(self, query: str, cursor: Optional[str]) -> Dict[str, Any]:
        return self.github_client.search_friendly_repositories(
            query, cursor=cursor, max_pages=self.max_pages_per_variant,
        )

    def _candidate_from_node(self, node: Dict[str, Any], family: str, query: str) -> Candidate:
        return candidate_from_repo_node(node, family, query)


class SecurityBountyDiscoveryChannel(_VariantScheduledChannel):
    """Phase 3D: real GitHub repository search -> security-bounty CandidateKind.REPO."""
    name: str = "security_bounty"
    query_family: str = "security_bounty_search"

    def _query_families(self) -> Dict[str, List[str]]:
        return SECURITY_QUERY_FAMILIES

    def _queries(self, date_start: str) -> List[tuple]:
        return build_security_repo_queries(date_start=date_start)

    def _search(self, query: str, cursor: Optional[str]) -> Dict[str, Any]:
        return self.github_client.search_security_repositories(
            query, cursor=cursor, max_pages=self.max_pages_per_variant,
        )

    def _candidate_from_node(self, node: Dict[str, Any], family: str, query: str) -> Candidate:
        return candidate_from_security_node(node, family, query)


class DeveloperGrantDiscoveryChannel(_VariantScheduledChannel):
    """Phase 3D: real GitHub repository search -> developer-grant CandidateKind.REPO."""
    name: str = "developer_grant"
    query_family: str = "developer_grant_search"

    def _query_families(self) -> Dict[str, List[str]]:
        return GRANT_QUERY_FAMILIES

    def _queries(self, date_start: str) -> List[tuple]:
        return build_grant_repo_queries(date_start=date_start)

    def _search(self, query: str, cursor: Optional[str]) -> Dict[str, Any]:
        return self.github_client.search_grant_repositories(
            query, cursor=cursor, max_pages=self.max_pages_per_variant,
        )

    def _candidate_from_node(self, node: Dict[str, Any], family: str, query: str) -> Candidate:
        return candidate_from_grant_node(node, family, query)

# ── Track-aware history (Phase 3C: money and reputation are separate goals) ────

PAID_TRACKS = frozenset({"paid_repo", "paid_issue"})
FRIENDLY_TRACK = "friendly_repo"


def history_key(canonical_id: str, track: str = "") -> str:
    """History key for a (canonical identity, evaluation track) pair."""
    return f"{track}:{canonical_id}" if track else canonical_id


def should_skip_candidate(
    candidate: Candidate | str,
    history: Dict[str, Any],
    review_retry_ttl_seconds: int = 3600,
    normal_skip_days: int = 30,
    track: str = "",
) -> bool:
    """
    Deterministic history retry & skip policy (Task 10 + Phase 3C track awareness).
    Shared by production scanner and all unit tests.

    Phase 3C: history is keyed by canonical_id + evaluation track, so a repository
    scanned for MONEY is not treated as already evaluated for REPUTATION. Legacy
    untracked entries are honoured only for the paid tracks.

    Returns:
      True: candidate should be SKIPPED (already processed recently)
      False: candidate should be PROCESSED (never seen or eligible for re-scan)
    """
    if isinstance(candidate, Candidate):
        key = candidate.canonical_id
        entry = history.get(history_key(key, track)) if track else None
        # Legacy (untracked) entries predate track awareness: they belong to the
        # paid tracks only, never to the friendly track.
        if not entry and (not track or track in PAID_TRACKS):
            entry = history.get(key)
            if not entry and candidate.target_url in history:
                entry = history.get(candidate.target_url)
        item_updated = candidate.activity.updated_at or ""
    else:
        key = str(candidate)
        entry = history.get(key)
        item_updated = ""

    if not entry:
        # Never-seen candidate -> do not skip
        return False

    h_status = entry.get("verification_status", "")
    h_review = entry.get("requires_deep_review", False)

    # 1. SUSPECTED or requires_deep_review targets: short retry TTL
    if h_status == VERIFICATION_SUSPECTED or h_review:
        last_scanned = entry.get("last_scanned_at", "")
        if last_scanned and review_retry_ttl_seconds > 0:
            try:
                s_dt = datetime.fromisoformat(last_scanned.replace("Z", "+00:00"))
                now_dt = datetime.now(timezone.utc)
                if (now_dt - s_dt).total_seconds() < review_retry_ttl_seconds:
                    return True  # Within TTL -> skip
            except ValueError:
                pass
        # Past review TTL (or review_retry_ttl_seconds == 0) -> do NOT skip
        return False

    # 2. Normal scanned targets: 30-day skip unless new updates pushed
    history_updated = entry.get("updated_at", "")
    if item_updated and history_updated:
        try:
            h_dt = datetime.fromisoformat(history_updated.replace("Z", "+00:00"))
            i_dt = datetime.fromisoformat(item_updated.replace("Z", "+00:00"))
            if (i_dt - h_dt).total_seconds() < normal_skip_days * 86400:
                return True  # No meaningful update within 30 days -> skip
            return False  # Updated since last scan -> do not skip
        except ValueError:
            if item_updated <= history_updated:
                return True
            return False
    elif item_updated and history_updated and item_updated <= history_updated:
        return True

    # If entry exists without timestamp comparisons, default to skipping
    return True


# ── Task 12: Candidate Prefiltering (Repo vs Issue Isolation) ──────────────────

def _prefilter_repository_candidate(candidate: Candidate) -> Tuple[bool, str]:
    """
    Repo-specific structural hard filters.
    Requires merged PR thresholds and merge rate.
    """
    # Dynamic PR thresholding
    pr_threshold = 100
    lower_desc = (candidate.description or "").lower()
    lower_body = (candidate.body_content or "").lower()
    combined_text = f"{lower_desc} {lower_body}"

    has_bounty_signals = (
        any(
            e.supports_paid_claim
            or e.evidence_type in ("payout_policy", "security_bounty_policy", "grant_program")
            for e in candidate.evidences
        )
        or any(
            t in (OpportunityType.CONTRIBUTOR_BOUNTY, OpportunityType.SECURITY_BOUNTY, OpportunityType.DEVELOPER_GRANT)
            for t in candidate.opportunity_types
        )
        or any(
            w in combined_text
            for w in [
                "algora", "polar.sh", "gitcoin", "opencollective", "bountysource",
                "opire", "paid contributor", "contributor bounty", "developer grant",
                "bug bounty", "immunefi", "hackerone", "huntr", "bugcrowd",
            ]
        )
    )

    if has_bounty_signals:
        pr_threshold = 15

    if candidate.activity.merged_prs <= pr_threshold:
        return False, f"Low community activity: {candidate.activity.merged_prs} merged PRs (threshold: >{pr_threshold})"

    if candidate.activity.merge_rate < 0.15:
        return False, f"Low merge rate: {candidate.activity.merge_rate:.2f} (threshold: >=0.15)"

    return True, "Passed repository structural filters"


def _prefilter_light_repository_candidate(candidate: Candidate, label: str) -> Tuple[bool, str]:
    """Conservative prefilter for the reputation/security/grant tracks.

    Deliberately does NOT apply the paid-repo structural thresholds (merged PRs,
    merge rate) — those belong to the contributor-bounty route only.
    """
    if not (candidate.repo_node_id or candidate.repo_url or candidate.repo_name_with_owner):
        return False, f"{label} candidate missing repository identity"
    if candidate.activity.is_archived or candidate.activity.is_disabled:
        return False, "Repository is archived/disabled"
    updated = candidate.activity.updated_at
    if updated:
        try:
            dt = datetime.fromisoformat(str(updated).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - dt).days > FRIENDLY_STALE_DAYS:
                return False, f"Repository stale: no updates within {FRIENDLY_STALE_DAYS} days"
        except ValueError:
            pass
    return True, f"Passed {label} prefilter"


# Channels whose tracks use the conservative prefilter instead of the paid
# structural thresholds (Phase 3D: independent per-track prefilters).
LIGHT_PREFILTER_CHANNELS = frozenset({
    "friendly_repository", "security_bounty", "developer_grant",
})


def prefilter_candidate(candidate: Candidate, channel: str = "") -> Tuple[bool, str]:
    """
    Phase 3A Task 12 + 3C + 3D: Central candidate prefilter.
    Isolates repository-only conditions (such as 100 merged PR minimum) so ISSUE
    candidates are never rejected by repository metrics, and so the
    friendly/security/grant tracks never inherit the paid structural thresholds.
    """
    if candidate.candidate_kind == CandidateKind.ISSUE:
        # Issue-specific prefilters
        if not candidate.issue_url and candidate.issue_number is None:
            return False, "Issue candidate missing issue URL or number"
        return True, "Passed issue prefilter"

    if channel in LIGHT_PREFILTER_CHANNELS:
        return _prefilter_light_repository_candidate(candidate, channel.replace("_", " "))

    # Repository candidates run through isolated repo filters
    return _prefilter_repository_candidate(candidate)
