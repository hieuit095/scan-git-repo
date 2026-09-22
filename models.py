"""
Bounty Hunter Radar — Data Models

Pydantic models for configuration, GitHub ecosystem/repo data, AI verdicts,
and the target_repo.json output schema.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from enum import Enum
from typing import ClassVar, List, Optional, Dict, Any

from pydantic import BaseModel, Field, field_validator

# ── Verification Status Constants ─────────────────────────────────────────────
VERIFICATION_VERIFIED = "VERIFIED"        # Legitimate funding confirmed
VERIFICATION_UNVERIFIED = "UNVERIFIED"    # Funding claimed but unconfirmed
VERIFICATION_SUSPECTED = "SUSPECTED"      # Sketchy or unclear
VERIFICATION_NONE = "NONE"                # Explicitly disqualified or no reward

FREE_MODELS = [
    "qwen/qwen-2.5-coder-32b-instruct:free",
    "google/gemini-2.0-flash-exp:free",
    "mistralai/mistral-small-24b-instruct-2501:free",
    "meta-llama/llama-3.2-3b-instruct:free",
]


class ScanConfig(BaseModel):
    github_tokens: List[str] = Field(..., min_length=1)
    minimax_api_key: str = Field(default="", validate_default=False)
    openrouter_api_key: str = Field(default="", validate_default=False)
    llm_provider: str = Field(default="jev")
    jev_model: str = Field(default="~typesafe/jev-latest")
    minimax_group_id: Optional[str] = Field(default=None)
    stars_min: int = Field(default=30, ge=0)
    stars_max: int = Field(default=5000, ge=1)
    star_range_min: int = Field(default=30, ge=0)
    star_range_max: int = Field(default=5000, ge=1)
    target_languages: List[str] = Field(..., min_length=1)
    min_qualified_repos: int = Field(default=10, ge=1)
    max_repos: int = Field(default=20, ge=1)
    ai_batch_size: int = Field(default=10, ge=1)
    ai_max_tokens: int = Field(default=20000, ge=5000, le=100000)
    max_search_pages: int = Field(default=5, ge=1)
    output_dir: str = Field(default=".")
    target_repo_file: str = Field(default="target_repo.json")
    dry_run: bool = Field(default=False)
    verbose: bool = Field(default=False)
    daemon_mode: bool = Field(default=False)
    daemon_sleep_minutes: int = Field(default=15, ge=1)
    continuous_mode: bool = Field(default=False)
    max_split_depth: int = Field(default=3, ge=1)

    @field_validator("minimax_api_key", mode="before")
    @classmethod
    def _strip_minimax_api_key(cls, v: object) -> str:
        if v is None:
            return ""
        raw = str(v).strip().strip('"').strip("'")
        if not raw and os.getenv("LLM_PROVIDER", "openrouter") == "minimax":
            raise ValueError("MINIMAX_API_KEY is empty or whitespace-only when LLM_PROVIDER is 'minimax'")
        return raw

    @field_validator("stars_max")
    @classmethod
    def stars_max_gte_min(cls, v: int, info: object) -> int:
        stars_min = info.data.get("stars_min", 0) if hasattr(info, "data") else 0
        if v < stars_min: raise ValueError(f"stars_max ({v}) must be >= stars_min ({stars_min})")
        return v

    @field_validator("star_range_max")
    @classmethod
    def star_range_max_gte_min(cls, v: int, info: object) -> int:
        star_range_min = info.data.get("star_range_min", 0) if hasattr(info, "data") else 0
        if v < star_range_min: raise ValueError(f"star_range_max ({v}) must be >= {star_range_min}")
        return v

    @field_validator("output_dir", mode="before")
    @classmethod
    def validate_output_dir(cls, v: object) -> str:
        from pathlib import Path
        raw = str(v).strip().strip('"').strip("'")
        if not raw: raw = "."
        resolved = Path(raw).resolve()
        if resolved.exists() and resolved.is_file():
            raise ValueError(f"SCAN_OUTPUT_DIR '{raw}' resolves to a file.")
        resolved.mkdir(parents=True, exist_ok=True)
        return str(resolved)

    @field_validator("target_languages", mode="before")
    @classmethod
    def validate_target_languages(cls, v: object) -> List[str]:
        if isinstance(v, str):
            cleaned = v.strip().strip('"').strip("'")
            parsed = [s.strip() for s in cleaned.split(",") if s.strip()]
        elif isinstance(v, list):
            parsed = [lang.strip() for lang in v if isinstance(lang, str) and lang.strip()]
        else:
            raise ValueError("TARGET_LANGUAGES must be a string or list")
        if not parsed:
            raise ValueError("TARGET_LANGUAGES is empty.")
        return parsed

    @property
    def resolved_repo_path(self) -> str:
        from pathlib import Path
        return str(Path(self.output_dir) / self.target_repo_file)

    @classmethod
    def from_env(cls, **cli_overrides: object) -> ScanConfig:
        raw_languages = os.getenv("TARGET_LANGUAGES", "")

        # Parse comma-separated GitHub tokens from GITHUB_TOKENS env var
        raw_tokens = os.getenv("GITHUB_TOKENS", os.getenv("GITHUB_TOKEN", ""))
        if isinstance(raw_tokens, str):
            tokens_list = [t.strip() for t in raw_tokens.split(",") if t.strip()]
        else:
            tokens_list = []

        env_map: dict[str, Any] = {
            "github_tokens": tokens_list,
            "minimax_api_key": os.getenv("MINIMAX_API_KEY", ""),
            "openrouter_api_key": os.getenv("OPENROUTER_API_KEY", ""),
            "llm_provider": os.getenv("LLM_PROVIDER", "jev"),
            "jev_model": os.getenv("JEV_MODEL", "~typesafe/jev-latest"),
            "minimax_group_id": os.getenv("MINIMAX_GROUP_ID", None),
            "stars_min": int(os.getenv("STARS_MIN", "30")),
            "stars_max": int(os.getenv("STARS_MAX", "5000")),
            "star_range_min": int(os.getenv("STAR_RANGE_MIN", os.getenv("STARS_MIN", "30"))),
            "star_range_max": int(os.getenv("STAR_RANGE_MAX", os.getenv("STARS_MAX", "5000"))),
            "target_languages": raw_languages,
            "min_qualified_repos": int(os.getenv("MIN_QUALIFIED_REPOS", "10")),
            "ai_batch_size": int(os.getenv("AI_BATCH_SIZE", "10")),
            "ai_max_tokens": int(os.getenv("AI_MAX_TOKENS", "20000")),
            "output_dir": os.getenv("SCAN_OUTPUT_DIR", "."),
            "target_repo_file": os.getenv("TARGET_REPO_FILE", "target_repo.json"),
            "daemon_mode": os.getenv("DAEMON_MODE", "false").lower() == "true",
            "daemon_sleep_minutes": int(os.getenv("DAEMON_SLEEP_MINUTES", "15")),
            "continuous_mode": os.getenv("CONTINUOUS_MODE", "false").lower() == "true",
            "max_split_depth": int(os.getenv("MAX_SPLIT_DEPTH", "3")),
        }
        merged = {k: v for k, v in env_map.items()}
        for k, v in cli_overrides.items():
            if v is not None:
                merged[k] = v
        return cls(**merged)


class FundingLink(BaseModel):
    platform: str
    url: str


class RepositoryFundingData(BaseModel):
    """Repository-level funding platform metadata."""
    has_sponsorships: bool = False
    funding_links: List[FundingLink] = Field(default_factory=list)

    @property
    def is_funded(self) -> bool:
        return self.has_sponsorships or len(self.funding_links) > 0

    @property
    def repo_fund_status(self) -> str:
        if self.is_funded:
            platforms = [link.platform for link in self.funding_links]
            return f"Funded ({', '.join(platforms) if platforms else 'Sponsors'})"
        return "Not Funded"


class MacroTargetData(BaseModel):
    """Data for Ecosystem Macro-Targets finding grant programs & sponsorships."""
    repo_url: str
    repo_name_with_owner: str
    ref_id: str = ""
    description: str = ""
    readme: str = ""
    language: Optional[str] = None
    stars: int = 0
    updated_at: Optional[str] = None
    merged_prs: int = 0
    closed_prs: int = 0
    repo_funding: RepositoryFundingData = Field(default_factory=RepositoryFundingData)

    # Phase 2: Security & Funding signal presence
    has_funding_yml: bool = Field(
        default=False,
        description="True if .github/FUNDING.yml was found and is non-empty.",
    )
    security_policy: str = Field(
        default="",
        description="The contents of SECURITY.md or .github/SECURITY.md if present.",
    )
    has_security_md: bool = Field(
        default=False,
        description="True if SECURITY.md or .github/SECURITY.md was found and is non-empty.",
    )
    has_bounty_md: bool = Field(
        default=False,
        description="True if BOUNTY.md or .github/BOUNTY.md was found and is non-empty.",
    )
    bounty_policy: str = Field(
        default="",
        description="The contents of BOUNTY.md or .github/BOUNTY.md if present.",
    )

    @property
    def merge_rate(self) -> float:
        # SAFETY CATCH #1: Zero-Division Prevention
        # If total PRs is 0, return 0.0 (dead project) — will fail merge_rate >= 0.15 filter
        total = self.merged_prs + self.closed_prs
        if total == 0:
            return 0.0
        return self.merged_prs / total

    @property
    def repo_value_score(self) -> int:
        """
        1-10 Value Score calibrated for contributor bounties and security grants.
        """
        score = 1

        # Explicit policy documents
        if self.has_bounty_md:
            score += 4  # Explicit contributor bounty policy
        if self.has_security_md:
            score += 3  # Explicit security disclosure policy
        if self.repo_funding.is_funded:
            score += 2
        if self.has_funding_yml:
            score += 1

        # Merge rate: proxy for maintainer responsiveness
        if self.merge_rate > 0.4:
            score += 1
        elif self.merge_rate > 0.2:
            score += 0

        # Text keyword signals
        lower_readme = self.readme.lower()
        lower_security = self.security_policy.lower()
        lower_bounty = self.bounty_policy.lower()
        combined_text = f"{lower_readme} {lower_security} {lower_bounty}"

        # Contributor bounty platforms
        has_contributor_platform = (
            "algora" in combined_text or
            "polar.sh" in combined_text or
            "gitcoin" in combined_text or
            "opencollective" in combined_text or
            "bountysource" in combined_text or
            "opire" in combined_text
        )
        if has_contributor_platform:
            score += 4

        # Security bug bounty platforms
        has_security_platform = (
            "immunefi" in combined_text or
            "hackerone" in combined_text or
            "huntr" in combined_text or
            "bugcrowd" in combined_text
        )
        if has_security_platform:
            score += 3

        if "paid contributor" in combined_text or "developer grant" in combined_text or "contributor reward" in combined_text:
            score += 2
        if "bug bounty" in combined_text or "bounty program" in combined_text:
            score += 2
        elif "bounty" in combined_text:
            score += 1
        if "security vulnerability" in combined_text or "responsible disclosure" in combined_text:
            score += 1

        return max(1, min(10, score))

    def passes_hard_filters(self) -> tuple[bool, str]:
        if self.repo_value_score < 2:
            return False, f"Repo value score too low ({self.repo_value_score}/10)"
        # SAFETY CATCH #1: merge_rate guard — dead projects with no PRs are invalid
        if self.merge_rate < 0.20:
            return False, f"Merge rate too low ({self.merge_rate:.1%})"
        return True, "passed"

    def get_pruned_payload(self) -> dict[str, str]:
        """Returns readme, description, bounty_policy, and security_policy pruned to prevent dilution."""
        return {
            "readme": self.readme[:4000],
            "description": self.description[:4000],
            "bounty_policy": self.bounty_policy[:3000],
            "security_policy": self.security_policy[:3000]
        }

    def estimate_tokens(self) -> int:
        """Estimate tokens for batching (words * 1.3) based on pruned text"""
        pruned = self.get_pruned_payload()
        text = f"{pruned['description']} {pruned['readme']} {pruned['bounty_policy']} {pruned['security_policy']}"
        return int(len(text.split()) * 1.3)


# ── Opportunity Domain Model (Phase 2) ────────────────────────────────────────

class OpportunityType(str, Enum):
    """
    Explicit opportunity classification.
    A candidate repository or issue may satisfy more than one opportunity type.
    """
    ISSUE_BOUNTY = "issue_bounty"              # Specific issue with monetary bounty
    CONTRIBUTOR_BOUNTY = "contributor_bounty"  # Repository rewards generic contributor PRs
    PAID_PR = "paid_pr"                        # Per-PR monetary compensation
    DEVELOPER_GRANT = "developer_grant"        # Ecosystem developer grants/stipends
    SECURITY_BOUNTY = "security_bounty"        # Bug bounty / vulnerability disclosure program
    PROJECT_FUNDING = "project_funding"        # Maintainer sponsorship / donations (NOT contributor payouts)
    FRIENDLY_ONLY = "friendly_only"            # Welcoming to external contributors (unpaid training ground)


class EvidenceType(str, Enum):
    """Specific verifiable evidence types anchoring an opportunity."""
    BOUNTY_COMMAND = "bounty_command"                    # e.g., /bounty $100 or maintainer reward command
    PLATFORM_LINK = "platform_link"                      # e.g., polar.sh/..., console.algora.io/...
    EXPLICIT_REWARD = "explicit_reward"                  # e.g., "$500 reward for fixing this issue"
    PAYOUT_POLICY = "payout_policy"                      # e.g., BOUNTY.md or contributor payout rules
    SECURITY_BOUNTY_POLICY = "security_bounty_policy"    # e.g., SECURITY.md with cash payout table
    GRANT_PROGRAM = "grant_program"                      # e.g., Gitcoin grant, ecosystem foundation grant
    PLATFORM_BOT_CONFIRMATION = "platform_bot_confirmation"  # e.g., AlgoraBot, PolarBot comment
    FUNDING_ONLY = "funding_only"                        # e.g., FUNDING.yml / GitHub Sponsors (creator only)
    NEGATIVE_POLICY = "negative_policy"                  # e.g., "bounties discontinued", "no external PRs"
    CONTRIBUTOR_ACTIVITY = "contributor_activity"        # e.g., external PR merge rates & vitality


class Evidence(BaseModel):
    """
    Structured proof object anchoring an opportunity claim.
    Replaces reliance on a single unvetted evidence_url.
    """
    evidence_type: str = Field(..., description="EvidenceType string or custom category")
    source_url: Optional[str] = Field(default=None, description="Direct URL to proof if available")
    source_kind: str = Field(..., description="Source medium: readme, bounty_md, security_md, issue_body, issue_comment, funding_yml, bot_event")
    actor: Optional[str] = Field(default=None, description="Author/bot who made the claim or command")
    actor_association: Optional[str] = Field(default=None, description="GitHub actor association (e.g. OWNER, MEMBER, COLLABORATOR, BOT)")
    timestamp: Optional[str] = Field(default=None, description="ISO timestamp of evidence when available")
    extracted_claim: str = Field(..., description="Exact quote, claim, or policy statement")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0, description="Verification confidence score (0.0 - 1.0)")


class AIVerdict(BaseModel):
    """AI verdict for a single ecosystem target."""
    ref_id: str = ""
    target_url: str = Field(default="", description="The URL of the ecosystem")
    entry_type: str = "repo"   # Always "repo" for ecosystem targets
    verification_status: str = "SUSPECTED"   # "VERIFIED" | "UNVERIFIED" | "SUSPECTED" | "NONE"
    language: str = "unknown"
    funding_scale: str = "unknown"   # E.g., "$50k Grant Pool", "Monthly Stipends"
    legitimacy_score: int = 0         # 1-10: Based on evidence of past payouts
    friendliness_score: int = 0       # 1-10: Based on community welcome and openness
    roi_summary: str = ""             # Brief analysis of effort vs. reward
    reasoning: str = ""              # Deep analysis citing specific proof
    evidence_url: str = ""           # Concrete link to bounty program, issue, or policy
    payout_platform: str = "unknown" # E.g. "Algora", "Polar", "Gitcoin", "Immunefi", "OpenCollective"
    # NEW COGNITIVE FIELDS FOR DOWNSTREAM:
    priority_score: str = "Standard Recon"
    ai_policy: str = "Neutral"
    diamond_target: bool = False
    suggested_rule: str = ""
    repo_summary: str = ""
    # Phase 2 domain fields:
    opportunity_types: List[OpportunityType] = Field(default_factory=list)
    evidences: List[Evidence] = Field(default_factory=list)

    @field_validator("legitimacy_score", mode="before")
    @classmethod
    def validate_legitimacy_score(cls, v: object) -> int:
        if v is None:
            return 0
        try:
            val = int(v)
            return max(0, min(10, val))
        except (ValueError, TypeError):
            return 0

    @field_validator("friendliness_score", mode="before")
    @classmethod
    def validate_friendliness_score(cls, v: object) -> int:
        if v is None:
            return 0
        try:
            val = int(v)
            return max(0, min(10, val))
        except (ValueError, TypeError):
            return 0


# ── Normalized Candidate & Verification Result Models ─────────────────────────

class CandidateKind(str, Enum):
    REPO = "repo"
    ISSUE = "issue"


class ActivityMetrics(BaseModel):
    stars: int = 0
    forks: int = 0
    merged_prs: int = 0
    closed_prs: int = 0
    open_issues: int = 0
    closed_issues: int = 0
    comments_count: int = 0
    updated_at: Optional[str] = None

    @property
    def merge_rate(self) -> float:
        total = self.merged_prs + self.closed_prs
        if total == 0:
            return 0.0
        return self.merged_prs / total


class OpportunitySignals(BaseModel):
    has_contributor_reward: bool = False
    has_project_funding_only: bool = False
    has_security_bounty: bool = False
    has_active_issue_bounty: bool = False
    has_developer_grant: bool = False
    is_friendly_only: bool = False
    is_discontinued: bool = False
    is_closed_prs: bool = False
    payout_platform: Optional[str] = None
    bounty_amount: Optional[str] = None
    ai_policy: str = "Neutral"


class Candidate(BaseModel):
    """
    Normalized internal candidate structure that can represent either:
    - a repository candidate
    - an issue candidate
    without forcing them into source-specific fields.
    """
    candidate_id: str
    candidate_kind: CandidateKind = CandidateKind.REPO
    repo_name_with_owner: str
    repo_url: str
    issue_number: Optional[int] = None
    issue_title: Optional[str] = None
    issue_url: Optional[str] = None
    language: Optional[str] = None
    description: str = ""
    body_content: str = ""  # README for repos, issue description for issues
    activity: ActivityMetrics = Field(default_factory=ActivityMetrics)
    evidences: List[Evidence] = Field(default_factory=list)
    opportunity_types: List[OpportunityType] = Field(default_factory=list)
    signals: OpportunitySignals = Field(default_factory=OpportunitySignals)
    funding_data: Optional[RepositoryFundingData] = None

    @classmethod
    def from_macro_target(cls, target: MacroTargetData) -> Candidate:
        evidences: List[Evidence] = []
        opp_types: List[OpportunityType] = []

        if target.has_bounty_md and target.bounty_policy:
            evidences.append(
                Evidence(
                    evidence_type=EvidenceType.PAYOUT_POLICY.value,
                    source_kind="bounty_md",
                    extracted_claim=target.bounty_policy[:300],
                    confidence=0.95,
                )
            )
            opp_types.append(OpportunityType.CONTRIBUTOR_BOUNTY)

        if target.has_security_md and target.security_policy:
            evidences.append(
                Evidence(
                    evidence_type=EvidenceType.SECURITY_BOUNTY_POLICY.value,
                    source_kind="security_md",
                    extracted_claim=target.security_policy[:300],
                    confidence=0.85,
                )
            )
            opp_types.append(OpportunityType.SECURITY_BOUNTY)

        # Repository funding links
        if target.has_funding_yml or target.repo_funding.is_funded:
            for link in target.repo_funding.funding_links:
                p_lower = link.platform.lower()
                if any(cp in p_lower for cp in ["algora", "polar", "gitcoin", "opire"]):
                    evidences.append(
                        Evidence(
                            evidence_type=EvidenceType.PLATFORM_LINK.value,
                            source_url=link.url,
                            source_kind="funding_links",
                            extracted_claim=f"Contributor bounty platform: {link.platform}",
                            confidence=0.95,
                        )
                    )
                    opp_types.append(OpportunityType.CONTRIBUTOR_BOUNTY)
                else:
                    # Critical distinction: Maintainer donation only!
                    evidences.append(
                        Evidence(
                            evidence_type=EvidenceType.FUNDING_ONLY.value,
                            source_url=link.url,
                            source_kind="funding_links",
                            extracted_claim=f"Project sponsorship link: {link.platform}",
                            confidence=0.80,
                        )
                    )
                    if OpportunityType.PROJECT_FUNDING not in opp_types:
                        opp_types.append(OpportunityType.PROJECT_FUNDING)

            if target.has_funding_yml and OpportunityType.PROJECT_FUNDING not in opp_types and OpportunityType.CONTRIBUTOR_BOUNTY not in opp_types:
                opp_types.append(OpportunityType.PROJECT_FUNDING)
                evidences.append(
                    Evidence(
                        evidence_type=EvidenceType.FUNDING_ONLY.value,
                        source_kind="funding_yml",
                        extracted_claim="Repository includes .github/FUNDING.yml",
                        confidence=0.75,
                    )
                )

        activity = ActivityMetrics(
            stars=target.stars,
            merged_prs=target.merged_prs,
            closed_prs=target.closed_prs,
            updated_at=target.updated_at,
        )

        return cls(
            candidate_id=target.ref_id or "REF_000",
            candidate_kind=CandidateKind.REPO,
            repo_name_with_owner=target.repo_name_with_owner,
            repo_url=target.repo_url,
            language=target.language,
            description=target.description,
            body_content=target.readme,
            activity=activity,
            evidences=evidences,
            opportunity_types=list(dict.fromkeys(opp_types)),
            funding_data=target.repo_funding,
        )

    def to_macro_target(self) -> MacroTargetData:
        bounty_policy = ""
        security_policy = ""
        for e in self.evidences:
            if e.evidence_type == EvidenceType.PAYOUT_POLICY.value:
                bounty_policy = e.extracted_claim
            elif e.evidence_type == EvidenceType.SECURITY_BOUNTY_POLICY.value:
                security_policy = e.extracted_claim

        has_bounty = any(e.evidence_type == EvidenceType.PAYOUT_POLICY.value for e in self.evidences)
        has_sec = any(e.evidence_type == EvidenceType.SECURITY_BOUNTY_POLICY.value for e in self.evidences)
        has_fund_yml = any(e.evidence_type == EvidenceType.FUNDING_ONLY.value or e.source_kind == "funding_yml" for e in self.evidences)

        return MacroTargetData(
            repo_url=self.repo_url,
            repo_name_with_owner=self.repo_name_with_owner,
            ref_id=self.candidate_id,
            description=self.description,
            readme=self.body_content,
            language=self.language,
            stars=self.activity.stars,
            updated_at=self.activity.updated_at,
            merged_prs=self.activity.merged_prs,
            closed_prs=self.activity.closed_prs,
            repo_funding=self.funding_data or RepositoryFundingData(),
            has_funding_yml=has_fund_yml,
            security_policy=security_policy,
            has_security_md=has_sec,
            has_bounty_md=has_bounty,
            bounty_policy=bounty_policy,
        )


class VerificationResult(BaseModel):
    candidate_id: str
    target_url: str
    candidate_kind: CandidateKind = CandidateKind.REPO
    verification_status: str = VERIFICATION_SUSPECTED
    opportunity_types: List[OpportunityType] = Field(default_factory=list)
    legitimacy_score: int = 0
    friendliness_score: int = 0
    evidences: List[Evidence] = Field(default_factory=list)
    primary_platform: str = "unknown"
    payout_platform: str = "unknown"
    funding_scale: str = "unknown"
    reasoning: str = ""
    roi_summary: str = ""
    priority_score: str = "Standard Recon"
    ai_policy: str = "Neutral"
    diamond_target: bool = False
    suggested_rule: str = ""
    repo_summary: str = ""

    @property
    def is_confirmed_paid(self) -> bool:
        paid_types = {
            OpportunityType.ISSUE_BOUNTY,
            OpportunityType.CONTRIBUTOR_BOUNTY,
            OpportunityType.PAID_PR,
            OpportunityType.DEVELOPER_GRANT,
            OpportunityType.SECURITY_BOUNTY,
        }
        has_paid_type = any(t in paid_types for t in self.opportunity_types)
        has_valid_evidence = any(
            e.confidence >= 0.7 and e.evidence_type != EvidenceType.FUNDING_ONLY.value
            for e in self.evidences
        )
        return (
            self.verification_status == VERIFICATION_VERIFIED
            and has_paid_type
            and has_valid_evidence
        )

    @property
    def is_friendly_only(self) -> bool:
        return (
            OpportunityType.FRIENDLY_ONLY in self.opportunity_types
            and not self.is_confirmed_paid
        )

    @property
    def has_project_funding_only(self) -> bool:
        return (
            OpportunityType.PROJECT_FUNDING in self.opportunity_types
            and not self.is_confirmed_paid
        )

    def to_ai_verdict(self) -> AIVerdict:
        primary_proof_url = ""
        for e in self.evidences:
            if e.source_url and e.confidence >= 0.7:
                primary_proof_url = e.source_url
                break
        return AIVerdict(
            ref_id=self.candidate_id,
            target_url=self.target_url,
            entry_type=self.candidate_kind.value,
            verification_status=self.verification_status,
            funding_scale=self.funding_scale,
            legitimacy_score=self.legitimacy_score,
            friendliness_score=self.friendliness_score,
            roi_summary=self.roi_summary,
            reasoning=self.reasoning,
            evidence_url=primary_proof_url,
            payout_platform=self.payout_platform,
            priority_score=self.priority_score,
            ai_policy=self.ai_policy,
            diamond_target=self.diamond_target,
            suggested_rule=self.suggested_rule,
            repo_summary=self.repo_summary,
            opportunity_types=self.opportunity_types,
            evidences=self.evidences,
        )

    @classmethod
    def from_ai_verdict(cls, verdict: AIVerdict, candidate_id: str = "") -> VerificationResult:
        cid = candidate_id or verdict.ref_id or "REF_000"
        ckind = CandidateKind.ISSUE if verdict.entry_type == "issue" else CandidateKind.REPO
        evs = list(verdict.evidences)
        if not evs and verdict.evidence_url:
            evs.append(
                Evidence(
                    evidence_type=EvidenceType.PLATFORM_LINK.value,
                    source_url=verdict.evidence_url,
                    source_kind="verdict",
                    extracted_claim=f"Payout platform link on {verdict.payout_platform}",
                    confidence=0.9 if verdict.verification_status == VERIFICATION_VERIFIED else 0.5,
                )
            )
        return cls(
            candidate_id=cid,
            target_url=verdict.target_url,
            candidate_kind=ckind,
            verification_status=verdict.verification_status,
            opportunity_types=verdict.opportunity_types,
            legitimacy_score=verdict.legitimacy_score,
            friendliness_score=verdict.friendliness_score,
            evidences=evs,
            primary_platform=verdict.payout_platform,
            payout_platform=verdict.payout_platform,
            funding_scale=verdict.funding_scale,
            reasoning=verdict.reasoning,
            roi_summary=verdict.roi_summary,
            priority_score=verdict.priority_score,
            ai_policy=verdict.ai_policy,
            diamond_target=verdict.diamond_target,
            suggested_rule=verdict.suggested_rule,
            repo_summary=verdict.repo_summary,
        )


class TargetEntry(BaseModel):
    entry_type: str = "repo"
    repo_url: str
    target: str = Field(default="", description="Alias for repo_url for backward compatibility")
    language: str = "unknown"
    issue_info: Dict[str, Any] = Field(default_factory=dict)
    rule: str = "general-security"
    verification_status: str = "SUSPECTED"
    status: str = "PENDING"
    stars: int = 0
    bounty_amount: str = "unknown"
    payout_platform: str = "unknown"
    evidence_url: str = ""
    repo_fund_status: str = "unknown"
    priority_score: str = "Standard Recon"
    roi_summary: str = ""
    friendliness_score: int = 0
    ai_policy: str = "Neutral"
    diamond_target: bool = False
    scanned_at: str = ""
    # Phase 2 domain fields:
    opportunity_types: List[OpportunityType] = Field(default_factory=list)
    evidences: List[Evidence] = Field(default_factory=list)
    # Internal tracking
    legitimacy_score: int = 0
    reasoning: str = ""

    def model_post_init(self, __context: Any) -> None:
        if self.repo_url and not self.target:
            self.target = self.repo_url
        elif self.target and not self.repo_url:
            self.repo_url = self.target


class ScanResult(BaseModel):
    qualified: List[TargetEntry] = Field(default_factory=list)
    total_candidates: int = 0
    survived_hard_filters: int = 0
    analyzed_by_ai: int = 0
    qualified_count: int = 0
    gatekept_count: int = 0
    session_language: str = ""
    star_band: str = ""
