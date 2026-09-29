"""
Bounty Hunter Radar — Data Models

Pydantic models for configuration, GitHub ecosystem/repo data, AI verdicts,
and the target_repo.json output schema.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from enum import Enum
from typing import ClassVar, List, Optional, Dict, Any, Union

from pydantic import BaseModel, Field, field_validator, model_validator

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


def _env_int(name: str, default: int) -> int:
    """Phase 10: env-configurable integer with a safe fallback."""
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    """Phase 11: env-configurable boolean with a safe fallback."""
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


def _env_float(name: str, default: float) -> float:
    """Phase 11: env-configurable float with a safe fallback."""
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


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
    handoff_file: str = Field(default="handoff_manifest.json", description="Phase 15: downstream agent handoff manifest")
    dry_run: bool = Field(default=False)
    verbose: bool = Field(default=False)
    daemon_mode: bool = Field(default=False)
    daemon_sleep_minutes: int = Field(default=15, ge=1)
    continuous_mode: bool = Field(default=False)
    max_split_depth: int = Field(default=3, ge=1)
    max_iterations: Optional[int] = Field(default=None, description="Max scanner iterations (None defaults to 10 for batch, inf for continuous)")
    review_retry_ttl_seconds: int = Field(default=3600, ge=0, description="Retry TTL for SUSPECTED targets requiring review")
    # Phase 10: paid-issue opportunity liveness thresholds (days).
    # Defaults may be overridden by PAID_ISSUE_FRESH_DAYS / PAID_ISSUE_STALE_DAYS.
    paid_issue_fresh_days: int = Field(
        default_factory=lambda: _env_int("PAID_ISSUE_FRESH_DAYS", 180), ge=1,
        description="Opportunity age at or below this is FRESH")
    paid_issue_stale_days: int = Field(
        default_factory=lambda: _env_int("PAID_ISSUE_STALE_DAYS", 365), ge=1,
        description="Opportunity age above this is STALE")
    # Phase 11: semantic review (JEV) + escalation LLM. Disabled => Phase 10 behavior.
    semantic_review_enabled: bool = Field(
        default_factory=lambda: _env_bool("SEMANTIC_REVIEW_ENABLED", True))
    jev_semantic_low_threshold: float = Field(
        default_factory=lambda: _env_float("JEV_SEMANTIC_LOW_THRESHOLD", 0.35))
    jev_semantic_high_threshold: float = Field(
        default_factory=lambda: _env_float("JEV_SEMANTIC_HIGH_THRESHOLD", 0.85))
    semantic_llm_enabled: bool = Field(
        default_factory=lambda: _env_bool("SEMANTIC_LLM_ENABLED", True))
    semantic_llm_model: str = Field(default_factory=lambda: os.getenv("SEMANTIC_LLM_MODEL", ""))
    semantic_llm_max_tokens: int = Field(
        default_factory=lambda: _env_int("SEMANTIC_LLM_MAX_TOKENS", 700), ge=64)
    # Phase B: Command Code Provider API and provider separation
    jev_provider: str = Field(
        default="openrouter",
        description="Provider for JEV semantic review: openrouter | commandcode",
    )
    semantic_llm_provider: str = Field(
        default="openrouter",
        description="Provider for semantic LLM escalation: openrouter | commandcode",
    )
    commandcode_api_key: Optional[str] = Field(
        default=None,
        description="Command Code Provider API Key",
    )
    commandcode_base_url: str = Field(
        default="https://api.commandcode.ai",
        description="Command Code Provider API Base URL",
    )
    commandcode_jev_model: str = Field(
        default="typesafe/jev",
        description="Command Code JEV model identifier",
    )
    commandcode_chat_model: Optional[str] = Field(
        default=None,
        description="Command Code Chat model identifier for escalation",
    )
    search_date_start: Optional[str] = Field(
        default=None,
        description="Frozen start date window (YYYY-MM-DD) for reproducible search queries",
    )

    @field_validator("commandcode_api_key", mode="before")
    @classmethod
    def _strip_commandcode_api_key(cls, v: object) -> Optional[str]:
        if v is None:
            return None
        raw = str(v).strip().strip('"').strip("'")
        return raw or None

    @field_validator("jev_semantic_high_threshold")
    @classmethod
    def _high_gt_low(cls, v: float, info: object) -> float:
        low = info.data.get("jev_semantic_low_threshold", 0.35) if hasattr(info, "data") else 0.35
        if not (0.0 <= low < v <= 1.0):
            raise ValueError("require 0 <= jev_semantic_low_threshold < jev_semantic_high_threshold <= 1")
        return v

    @field_validator("paid_issue_stale_days")
    @classmethod
    def _stale_gte_fresh(cls, v: int, info: object) -> int:
        fresh = info.data.get("paid_issue_fresh_days", 180) if hasattr(info, "data") else 180
        if v < fresh:
            raise ValueError("paid_issue_stale_days must be >= paid_issue_fresh_days")
        return v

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
            "handoff_file": os.getenv("HANDOFF_FILE", "handoff_manifest.json"),
            "daemon_mode": os.getenv("DAEMON_MODE", "false").lower() == "true",
            "daemon_sleep_minutes": int(os.getenv("DAEMON_SLEEP_MINUTES", "15")),
            "continuous_mode": os.getenv("CONTINUOUS_MODE", "false").lower() == "true",
            "max_split_depth": int(os.getenv("MAX_SPLIT_DEPTH", "3")),
            "jev_provider": (os.getenv("JEV_PROVIDER") or "openrouter").lower().strip(),
            "semantic_llm_provider": (os.getenv("SEMANTIC_LLM_PROVIDER") or "openrouter").lower().strip(),
            "commandcode_api_key": os.getenv("COMMANDCODE_API_KEY") or None,
            "commandcode_base_url": os.getenv("COMMANDCODE_BASE_URL", "https://api.commandcode.ai").strip(),
            "commandcode_jev_model": os.getenv("COMMANDCODE_JEV_MODEL", "typesafe/jev").strip(),
            "commandcode_chat_model": os.getenv("COMMANDCODE_CHAT_MODEL") or None,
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
    repo_node_id: Optional[str] = None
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


# ── Opportunity Domain Model (Phase 2 & Phase 2.5 Hardening) ──────────────────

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
    SECURITY_POLICY_PRESENT = "security_policy_present"  # e.g., SECURITY.md exists but is UNPAID disclosure
    # Phase 3C: friendliness (BUILD REPUTATION) evidence. Never satisfies paid claims.
    CONTRIBUTIONS_WELCOME = "contributions_welcome"      # e.g., "Pull requests are welcome"
    CONTRIBUTING_GUIDE = "contributing_guide"            # e.g., CONTRIBUTING.md present
    GOOD_FIRST_ISSUE_SIGNAL = "good_first_issue_signal"  # e.g., "good first issue" labels/mentions
    HELP_WANTED_SIGNAL = "help_wanted_signal"            # e.g., "help wanted"
    NEWCOMER_GUIDANCE = "newcomer_guidance"              # e.g., "new contributors", mentorship
    CODE_OF_CONDUCT = "code_of_conduct"                  # e.g., CODE_OF_CONDUCT.md present
    EXTERNAL_PR_POLICY = "external_pr_policy"            # explicit external-contribution policy statement
    AI_CONTRIBUTION_POLICY = "ai_contribution_policy"    # explicit AI-contribution policy statement


class EvidenceStrength(str, Enum):
    """Authority and trust tier of the evidence source."""
    NONE = "none"
    WEAK = "weak"
    FIRST_PARTY = "first_party"
    AUTHORIZED = "authorized"
    PLATFORM_CONFIRMED = "platform_confirmed"


class ClaimabilityStatus(str, Enum):
    """Phase 6: can external work on this opportunity actually be claimed NOW?

    Separate dimension from payment proof: escrowed money does not prove the work
    is available, and available work does not prove payment.
    """
    CLAIMABLE = "claimable"
    UNAVAILABLE = "unavailable"
    CONFLICTED = "conflicted"
    UNKNOWN = "unknown"


class EvidenceScope(str, Enum):
    """Phase 3C.1: which evaluation track an evidence item belongs to.

    Prevents cross-track contamination: a paid-repo negative ("bounties
    discontinued") must never disqualify friendliness, and a friendly negative
    ("no external PRs") must never disqualify a paid bounty.
    """
    GENERAL = "general"
    PAID_REPO = "paid_repo"
    PAID_ISSUE = "paid_issue"
    FRIENDLY_REPO = "friendly_repo"
    SECURITY = "security"
    GRANT = "grant"


# Unambiguous evidence types carry their own scope. Ambiguous ones (NEGATIVE_POLICY)
# must be scoped explicitly by their producer.
EVIDENCE_TYPE_SCOPE: Dict[str, "EvidenceScope"] = {
    EvidenceType.BOUNTY_COMMAND.value: EvidenceScope.PAID_ISSUE,
    EvidenceType.EXPLICIT_REWARD.value: EvidenceScope.PAID_ISSUE,
    EvidenceType.PLATFORM_BOT_CONFIRMATION.value: EvidenceScope.PAID_ISSUE,
    EvidenceType.PAYOUT_POLICY.value: EvidenceScope.PAID_REPO,
    EvidenceType.PLATFORM_LINK.value: EvidenceScope.PAID_REPO,
    EvidenceType.FUNDING_ONLY.value: EvidenceScope.PAID_REPO,
    EvidenceType.CONTRIBUTOR_ACTIVITY.value: EvidenceScope.PAID_REPO,
    EvidenceType.SECURITY_BOUNTY_POLICY.value: EvidenceScope.SECURITY,
    EvidenceType.SECURITY_POLICY_PRESENT.value: EvidenceScope.SECURITY,
    EvidenceType.GRANT_PROGRAM.value: EvidenceScope.GRANT,
    EvidenceType.CONTRIBUTIONS_WELCOME.value: EvidenceScope.FRIENDLY_REPO,
    EvidenceType.CONTRIBUTING_GUIDE.value: EvidenceScope.FRIENDLY_REPO,
    EvidenceType.GOOD_FIRST_ISSUE_SIGNAL.value: EvidenceScope.FRIENDLY_REPO,
    EvidenceType.HELP_WANTED_SIGNAL.value: EvidenceScope.FRIENDLY_REPO,
    EvidenceType.NEWCOMER_GUIDANCE.value: EvidenceScope.FRIENDLY_REPO,
    EvidenceType.CODE_OF_CONDUCT.value: EvidenceScope.FRIENDLY_REPO,
    EvidenceType.EXTERNAL_PR_POLICY.value: EvidenceScope.FRIENDLY_REPO,
    EvidenceType.AI_CONTRIBUTION_POLICY.value: EvidenceScope.FRIENDLY_REPO,
}

# Scopes whose negatives may disqualify a paid opportunity (GENERAL = legacy data).
PAID_EVIDENCE_SCOPES = frozenset({
    EvidenceScope.GENERAL, EvidenceScope.PAID_REPO, EvidenceScope.PAID_ISSUE,
})


class FreshnessStatus(str, Enum):
    """Phase 10: is the OPPORTUNITY currently live? Separate from payment and
    claimability — it never replaces either, it only gates actionability."""
    FRESH = "fresh"
    STALE = "stale"
    REVIVED = "revived"
    UNKNOWN = "unknown"


# Phase 10: only these states make a paid issue actionable right now.
QUALIFYING_FRESHNESS = frozenset({FreshnessStatus.FRESH, FreshnessStatus.REVIVED})


EVIDENCE_AUTHORITY_RANK: Dict[str, int] = {
    EvidenceStrength.NONE.value: 0,
    EvidenceStrength.WEAK.value: 1,
    EvidenceStrength.FIRST_PARTY.value: 2,
    EvidenceStrength.AUTHORIZED.value: 3,
    EvidenceStrength.PLATFORM_CONFIRMED.value: 4,
    "none": 0,
    "weak": 1,
    "first_party": 2,
    "authorized": 3,
    "platform_confirmed": 4,
}


PAID_EVIDENCE_ALLOWLIST = {
    EvidenceType.BOUNTY_COMMAND.value,
    EvidenceType.EXPLICIT_REWARD.value,
    EvidenceType.PAYOUT_POLICY.value,
    EvidenceType.GRANT_PROGRAM.value,
    EvidenceType.PLATFORM_BOT_CONFIRMATION.value,
    EvidenceType.SECURITY_BOUNTY_POLICY.value,
}


def classify_bounty_policy(text: str) -> tuple[str, bool, float, str]:
    """
    Phase 2.6 Task 3 & Phase 3A Pre-Flight 1: Deterministic semantic classifier for BOUNTY.md content.
    Rule: supports_paid_claim=True requires BOTH contributor/reward context AND explicit monetary context.
    Negative context (volunteer-only, reputation points, non-cash, etc.) decisively overrides.
    Returns: (evidence_type, supports_paid_claim, confidence, explanation)
    """
    if not text or not text.strip():
        return (
            EvidenceType.PAYOUT_POLICY.value,
            False,
            0.0,
            "Empty bounty policy",
        )

    lower = text.lower()

    # 1. Discontinued / negative / unpaid statements (Disqualifies or overrides)
    negative_patterns = [
        "ended in", "program ended", "program has ended", "bounty program ended",
        "no longer provide", "no longer offer", "no longer active", "no longer available",
        "discontinued", "bounties discontinued", "program discontinued", "is discontinued",
        "rewards are no longer", "bounties are paused", "program paused",
        "pays nothing", "this repository itself pays nothing", "we do not pay",
        "we do not offer bounties", "no bounty", "no bounties", "no monetary",
        "handled elsewhere", "reported elsewhere", "may consider rewards in the future",
        "may consider bounties in the future",
        # Phase 3A Pre-Flight 1: Non-cash / volunteer / reputation reward negatives
        "volunteer-only", "volunteer only", "volunteer-based", "volunteer based",
        "community points", "reputation badges", "reputation badge", "reputation points",
        "non-cash", "non-cash rewards", "non-monetary", "non-monetary rewards",
        "no cash", "no cash payouts", "no cash payout",
        "recognize contributors who", "recognizes contributors who",
        "swag only", "recognition only", "badge only", "badges only",
    ]
    if any(p in lower for p in negative_patterns):
        return (
            EvidenceType.NEGATIVE_POLICY.value,
            False,
            0.95,
            "Bounty policy states bounties are discontinued, unpaid, volunteer-only, non-cash, or handled elsewhere",
        )

    # 2. Non-monetary rewards only (swag/stickers without cash)
    has_swag = any(s in lower for s in ["swag", "t-shirt", "stickers", "hall of fame", "shoutout", "badge", "badges", "points", "reputation", "recognition"])
    has_currency_amount = bool(re.search(r"(\$|€|£)\s*\d+|\d+\s*(?:usd|eur|usdc|usdt|dollars)", lower))
    has_cash_indicator = any(c in lower for c in [
        "$", "€", "£", "usd", "eur", "usdt", "usdc", "cash", "crypto", "dollars",
        "payment", "paid", "pay", "payout", "payouts", "compensation", "compensat",
        "crypto payment", "financial compensation", "monetary reward", "monetary compensation",
        "polar", "algora", "opire",
        "per merged pr", "per accepted",
    ])

    if has_swag and not (has_cash_indicator or has_currency_amount):
        return (
            EvidenceType.NEGATIVE_POLICY.value,
            False,
            0.90,
            "Bounty policy offers non-monetary rewards only (swag/recognition/points)",
        )

    # 3. Active monetary bounty
    # Rule: supports_paid_claim=True requires BOTH:
    #   contributor/reward context AND explicit monetary context
    has_monetary_context = has_currency_amount or has_cash_indicator
    has_bounty_word = any(b in lower for b in ["bounty", "bounties", "reward", "rewards", "compensat", "payout", "payouts"])
    has_contributor_context = any(w in lower for w in [
        "contributor", "contributors", "issue", "issues", "pr", "pull request",
        "merged", "accepted", "offered", "polar", "algora", "opire", "fixing",
        "developer", "developers",
    ])

    if has_monetary_context and (has_contributor_context or has_bounty_word):
        return (
            EvidenceType.PAYOUT_POLICY.value,
            True,
            0.95,
            "Explicit monetary compensation terms for contributors",
        )

    # 4. Ambiguous / generic mention without concrete monetary payout terms
    return (
        EvidenceType.PAYOUT_POLICY.value,
        False,
        0.60,
        "Generic bounty policy mention without confirmed monetary payout terms",
    )


def is_monetary_security_policy(text: str) -> bool:
    """
    Phase 2.6 Task 4 & Phase 3A Pre-Flight 2: Distinguishes genuine monetary security bounties from
    unpaid disclosure policies, explicit platform negations, and discontinued programs.
    Evaluates global negative statements BEFORE positive platform URLs or platform names.
    Precedence:
      explicit negative / discontinued > platform-specific negative > positive monetary terms > platform URL
    A platform URL alone is supporting evidence, NOT sufficient proof.
    """
    if not text:
        return False
    lower = text.lower()

    # 1. Global explicit negative / discontinued / unpaid statements (evaluated FIRST)
    global_negative_patterns = [
        "no monetary", "no monetary reward", "no monetary rewards", "not monetary",
        "reports are unpaid", "reports are not paid", "unpaid", "not paid",
        "volunteer-based", "volunteer based", "volunteer-only", "volunteer only",
        "no bounty", "no bounties", "no active bounty", "no active bounties",
        "no reward", "no rewards", "we do not offer bounties", "does not offer bounties",
        "we do not pay", "does not pay", "pays nothing", "no cash", "no cash payouts",
        "bounty payments ended", "bounties ended", "program ended", "bounty ended",
        "ended the bounty", "ended in", "rewards are no longer",
        "previously used", "reference only", "for reference only",
        "for historical information", "historical reference", "historical information",
        "migrated away", "discontinued", "paused",
        "swag only", "hall of fame only", "recognition only", "badges only",
    ]
    if any(neg in lower for neg in global_negative_patterns):
        return False

    # 2. Platform-specific negative checks
    platforms = ["immunefi", "hackerone", "bugcrowd", "huntr"]
    found_platforms = [p for p in platforms if p in lower]
    if found_platforms:
        for p in found_platforms:
            for neg in [
                "do not use", "don't use", "does not use", "not using",
                "has no", "have no", "not participating", "left", "inactive",
                "retired", "ended", "unpaid", "not paid",
            ]:
                if (
                    f"{neg} {p}" in lower
                    or f"{neg} a {p}" in lower
                    or f"{p} reports are not paid" in lower
                    or f"{p} is not paid" in lower
                    or f"{p} bounty is not" in lower
                    or f"{p} has no" in lower
                    or f"{p} and ended" in lower
                    or f"{p} is unpaid" in lower
                ):
                    return False

    # 3. Positive monetary terms & context
    has_currency_amount = bool(re.search(r"(\$|€|£)\s*\d+|\d+\s*(?:usd|eur|usdc|usdt|dollars)", lower))
    has_cash_indicator = any(c in lower for c in [
        "$", "€", "£", "usd", "eur", "usdt", "usdc", "cash", "crypto",
        "bounty payout", "payouts", "monetary reward", "paid bounty", "reward pool",
        "payouts up to", "bounties up to", "eligible for payout", "eligible for bounty",
        "eligible for reward",
    ])
    has_positive_monetary = has_currency_amount or has_cash_indicator

    # 4. Platform URL check (supporting evidence, requires positive monetary terms)
    if found_platforms:
        has_platform_url = any(f"{p}.com" in lower or f"{p}.dev" in lower for p in found_platforms)
        # Platform URL alone is supporting evidence, not sufficient proof
        if has_platform_url and has_positive_monetary:
            return True
        if has_platform_url and not has_positive_monetary:
            return False

        if has_positive_monetary:
            return True

    # 5. General non-platform monetary check
    has_bounty_word = any(w in lower for w in ["bounty", "reward", "payout", "vulnerability reward"])
    return has_bounty_word and has_positive_monetary


def is_open_developer_grant(text: str) -> bool:
    """
    Phase 2.6 Task 5: Distinguishes project funding (project was awarded a grant)
    from open developer grant programs (external developers may apply for grants).
    """
    if not text:
        return False
    lower = text.lower()
    open_grant_patterns = [
        "apply for grant", "apply for a grant", "apply for grants",
        "grants for developers", "developer grant program", "contributor grant",
        "grants between", "developers may apply", "open to grant applications",
        "grant applications are open", "rfp", "request for proposals",
    ]
    return any(p in lower for p in open_grant_patterns)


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
    evidence_strength: EvidenceStrength = Field(default=EvidenceStrength.WEAK, description="Authority tier of source")
    supports_paid_claim: bool = Field(default=False, description="True ONLY if this evidence explicitly proves external contributor payout")
    scope: EvidenceScope = Field(
        default=EvidenceScope.GENERAL,
        description="Evaluation track this evidence belongs to (Phase 3C.1); legacy records load as GENERAL",
    )

    @model_validator(mode="after")
    def _default_scope_from_type(self) -> "Evidence":
        """Fill scope from unambiguous evidence types; ambiguous types stay GENERAL."""
        if self.scope == EvidenceScope.GENERAL:
            mapped = EVIDENCE_TYPE_SCOPE.get(self.evidence_type)
            if mapped is not None:
                self.scope = mapped
        return self


def is_paid_disqualifying_negative(evidence: Evidence) -> bool:
    """Paid tracks accept paid-scoped (and legacy GENERAL) negatives only."""
    return (
        evidence.evidence_type == EvidenceType.NEGATIVE_POLICY.value
        and evidence.confidence >= 0.60
        and evidence.scope in PAID_EVIDENCE_SCOPES
    )


# Shared monetary anchor (Phase 3D: used by the security/grant verifiers).
MONEY_AMOUNT_RE = re.compile(
    r"(?:\$\s*\d[\d,]*(?:\.\d{1,2})?|\b\d[\d,]*\s*(?:USD|USDC|USDT|EUR|dollars?)\b)",
    re.IGNORECASE,
)


def has_money_amount(text: str) -> bool:
    return bool(MONEY_AMOUNT_RE.search(text or ""))


# Phase 3D: shared deterministic claim-locality filters. A reward claim must be
# local (money + program language in one sentence) and must not be a search
# dork, a listing/write-up, a template, or an exclusion clause.
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\r?\n+")


def split_sentences(text: str) -> List[str]:
    """Sentence/line split that also handles CRLF blob content."""
    return [s.strip() for s in SENTENCE_SPLIT_RE.split(text or "") if s and s.strip()]


DORK_OR_LISTING_RE = re.compile(
    r"site:|\bintext:|\bintitle:|write[- ]?ups?\b|\blist\s+of\b|awesome-|\bdork\b|"
    r"\btemplates?\b|\bskeletons?\b|response\s+writer",
    re.IGNORECASE,
)
INELIGIBLE_RE = re.compile(
    r"\bnot\s+eligible\b|\bineligible\b|\bexcluded\s+from\b|\bnot\s+accepted\b|\bnot\s+qualify\b",
    re.IGNORECASE,
)


def is_valid_claim_sentence(sentence: str) -> bool:
    """Reject dork/listing/template genres and exclusion clauses as claim sources."""
    if not sentence or not sentence.strip():
        return False
    if DORK_OR_LISTING_RE.search(sentence):
        return False
    if INELIGIBLE_RE.search(sentence):
        return False
    return True


def find_local_claim(
    text: str,
    phrase_patterns: List[Any],
    require_money: bool = True,
    reject_patterns: Optional[List[Any]] = None,
) -> Optional[str]:
    """First sentence holding a positive phrase (and money, by default) locally.

    `reject_patterns` skips sentences that look like receipts/records rather than
    an offer (e.g. a project documenting its own submitted grant application).
    """
    for s in split_sentences(text):
        if require_money and not has_money_amount(s):
            continue
        if not any(p.search(s) for p in phrase_patterns):
            continue
        if reject_patterns and any(p.search(s) for p in reject_patterns):
            continue
        if not is_valid_claim_sentence(s):
            continue
        return s[:240]
    return None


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
    # Phase 2 & 2.5 domain fields:
    opportunity_types: List[OpportunityType] = Field(default_factory=list)
    evidences: List[Evidence] = Field(default_factory=list)
    requires_deep_review: bool = False
    is_confirmed_paid: bool = False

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


class DiscoveryProvenance(BaseModel):
    """
    Phase 3A Task 4: Preserves discovery channel history for multi-channel attribution.
    """
    channel: str = Field(..., description="Discovery channel identifier, e.g. 'macro_repository'")
    query_family: str = Field(..., description="Query family category, e.g. 'ecosystem_shards'")
    query: Optional[str] = Field(default=None, description="Specific query string or filter parameters")
    discovered_at: str = Field(..., description="ISO 8601 timestamp when candidate was discovered")
    source_ref: Optional[str] = Field(default=None, description="External or batch identifier if present")


class PaymentSignal(BaseModel):
    """Phase 8: one dated payment statement (temporal view over existing Evidence).

    Does not replace Evidence — it only orders payment claims by their authority
    and time so the LATEST authoritative state wins.
    """
    state: str  # "positive" | "negative"
    authority: EvidenceStrength = EvidenceStrength.WEAK
    timestamp: str = ""
    source_kind: str = ""
    source_url: str = ""
    actor: str = ""
    actor_association: str = ""
    evidence: Evidence

    @property
    def is_authoritative(self) -> bool:
        return self.authority in (EvidenceStrength.AUTHORIZED, EvidenceStrength.PLATFORM_CONFIRMED)


class ClaimabilitySignal(BaseModel):
    """Phase 7: one piece of claimability state with its authority and time.

    Deliberately NOT an EvidenceType: payment proof and work availability are
    separate domains. Claimability never contributes to paid evidence.
    """
    status: ClaimabilityStatus
    authority: EvidenceStrength = EvidenceStrength.WEAK
    source_kind: str = ""
    source_url: str = ""
    actor: str = ""
    actor_association: str = ""
    timestamp: str = ""
    extracted_claim: str = ""

    @property
    def is_authoritative(self) -> bool:
        return self.authority in (EvidenceStrength.AUTHORIZED, EvidenceStrength.PLATFORM_CONFIRMED)


class IssueComment(BaseModel):
    """Phase 6: full issue comment text plus its author authority.

    Kept alongside money evidences because claimability must be evaluated on the
    complete comment text (money extraction only retains matched sentences).
    """
    body: str = ""
    author: Optional[str] = None
    author_association: Optional[str] = None
    url: Optional[str] = None
    created_at: Optional[str] = None
    # Effective time of the comment text (last edit if the platform provides it).
    effective_at: Optional[str] = None


class ActivityMetrics(BaseModel):
    stars: int = 0
    forks: int = 0
    merged_prs: int = 0
    closed_prs: int = 0
    open_issues: int = 0
    closed_issues: int = 0
    comments_count: int = 0
    updated_at: Optional[str] = None
    # Phase 3C: repository state for deterministic friendly checks.
    is_archived: bool = False
    is_disabled: bool = False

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
    repo_node_id: Optional[str] = None
    issue_node_id: Optional[str] = None
    issue_number: Optional[int] = None
    issue_title: Optional[str] = None
    issue_url: Optional[str] = None
    issue_state: Optional[str] = Field(default=None, description="GitHub issue state: OPEN or CLOSED")
    issue_updated_at: Optional[str] = Field(
        default=None, description="Phase 7: issue updatedAt — scan freshness/history metadata")
    issue_created_at: Optional[str] = Field(
        default=None, description="Phase 10: issue createdAt — opportunity age basis")
    issue_body_effective_at: Optional[str] = Field(
        default=None,
        description="Phase 8: when the current body text became current (lastEditedAt or createdAt)")
    issue_body_full: str = Field(
        default="", description="Phase 7: full (untruncated) issue body, verification input only")
    issue_author_association: Optional[str] = Field(
        default=None, description="Phase 6: issue author's GitHub association (body authority)")
    issue_assignees: List[str] = Field(
        default_factory=list, description="Phase 6: GitHub logins assigned to the issue")
    issue_labels: List[str] = Field(
        default_factory=list, description="Phase 6: issue label names (supporting claimability signal)")
    issue_comments: List[IssueComment] = Field(
        default_factory=list, description="Phase 6: full comment texts + author authority")
    language: Optional[str] = None
    description: str = ""
    body_content: str = ""  # README for repos, issue description for issues
    activity: ActivityMetrics = Field(default_factory=ActivityMetrics)
    evidences: List[Evidence] = Field(default_factory=list)
    opportunity_types: List[OpportunityType] = Field(default_factory=list)
    signals: OpportunitySignals = Field(default_factory=OpportunitySignals)
    funding_data: Optional[RepositoryFundingData] = None
    discovery_provenance: List[DiscoveryProvenance] = Field(default_factory=list)

    @property
    def canonical_id(self) -> str:
        """
        Phase 3A Task 3: Stable canonical identity.
        Format:
          issue:
            1. github:issue:<issue_node_id>
            2. issue:<owner>/<repo>#<issue_number> (when issue_number is positive)
            3. issue-url:<normalized URL> (when issue_url is present)
            otherwise: raises ValueError (fails closed, never collapses to #0)
          repo:
            1. github:repo:<repo_node_id>
            2. repo:<owner>/<repo>
        """
        if self.candidate_kind == CandidateKind.ISSUE:
            if self.issue_node_id:
                return f"github:issue:{self.issue_node_id}"
            if self.issue_number is not None and self.issue_number > 0:
                repo_part = self.repo_name_with_owner or "unknown"
                return f"issue:{repo_part}#{self.issue_number}"
            if self.issue_url and self.issue_url.strip():
                norm_url = self.issue_url.strip().lower().rstrip("/")
                return f"issue-url:{norm_url}"
            raise ValueError(
                f"CandidateKind.ISSUE requires at least one stable issue locator "
                f"(issue_node_id, positive issue_number, or issue_url). None provided for '{self.repo_name_with_owner}'."
            )
        else:
            if self.repo_node_id:
                return f"github:repo:{self.repo_node_id}"
            repo_part = self.repo_name_with_owner or "unknown"
            return f"repo:{repo_part}"

    @property
    def target_url(self) -> str:
        """Returns the canonical target URL (issue_url for issues, repo_url for repos)."""
        if self.candidate_kind == CandidateKind.ISSUE and self.issue_url:
            return self.issue_url
        return self.repo_url

    @classmethod
    def from_macro_target(cls, target: MacroTargetData) -> Candidate:
        """
        Adapts a legacy MacroTargetData repository into the canonical Candidate domain object.
        Applies strict evidence trust and distinguishes security policies / funding links.
        """
        evidences: List[Evidence] = []
        opp_types: List[OpportunityType] = []

        # 1. Contributor Bounty Policy (BOUNTY.md) - Task 3: Deterministic classification
        if target.has_bounty_md and target.bounty_policy:
            ev_type, sup_paid, conf, expl = classify_bounty_policy(target.bounty_policy)
            evidences.append(
                Evidence(
                    evidence_type=ev_type,
                    source_kind="bounty_md",
                    extracted_claim=target.bounty_policy,
                    confidence=conf,
                    evidence_strength=EvidenceStrength.FIRST_PARTY,
                    supports_paid_claim=sup_paid,
                    # Phase 3C.1: BOUNTY.md negatives are repo-level PAID policy and
                    # must never be read as an external-contribution rejection.
                    scope=EvidenceScope.PAID_REPO,
                )
            )
            if sup_paid:
                opp_types.append(OpportunityType.CONTRIBUTOR_BOUNTY)

        # 2. Security Policy (SECURITY.md) — Task 4: Check for monetary payout terms with negation guard
        if target.has_security_md and target.security_policy:
            if is_monetary_security_policy(target.security_policy):
                evidences.append(
                    Evidence(
                        evidence_type=EvidenceType.SECURITY_BOUNTY_POLICY.value,
                        source_kind="security_md",
                        extracted_claim=target.security_policy,
                        confidence=0.90,
                        evidence_strength=EvidenceStrength.FIRST_PARTY,
                        supports_paid_claim=True,
                    )
                )
                opp_types.append(OpportunityType.SECURITY_BOUNTY)
            else:
                # Unpaid responsible disclosure policy
                evidences.append(
                    Evidence(
                        evidence_type=EvidenceType.SECURITY_POLICY_PRESENT.value,
                        source_kind="security_md",
                        extracted_claim=target.security_policy,
                        confidence=0.80,
                        evidence_strength=EvidenceStrength.FIRST_PARTY,
                        supports_paid_claim=False,
                    )
                )

        # 3. Repository funding links — Task 5: Distinguish project recipient vs open grant program
        combined_text = f"{target.description} {target.readme}"
        if target.has_funding_yml or target.repo_funding.is_funded:
            for link in target.repo_funding.funding_links:
                p_lower = link.platform.lower()
                # Gitcoin is a project grant / developer grant, NOT an issue contributor bounty
                if "gitcoin" in p_lower:
                    if is_open_developer_grant(combined_text):
                        evidences.append(
                            Evidence(
                                evidence_type=EvidenceType.GRANT_PROGRAM.value,
                                source_url=link.url,
                                source_kind="funding_links",
                                extracted_claim=f"Open developer grant program: {link.platform}",
                                confidence=0.85,
                                evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
                                supports_paid_claim=True,
                            )
                        )
                        if OpportunityType.DEVELOPER_GRANT not in opp_types:
                            opp_types.append(OpportunityType.DEVELOPER_GRANT)
                    else:
                        # Project recipient / sponsorship only
                        evidences.append(
                            Evidence(
                                evidence_type=EvidenceType.FUNDING_ONLY.value,
                                source_url=link.url,
                                source_kind="funding_links",
                                extracted_claim=f"Project sponsorship/grant recipient link: {link.platform}",
                                confidence=0.85,
                                evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
                                supports_paid_claim=False,
                            )
                        )
                        if OpportunityType.PROJECT_FUNDING not in opp_types:
                            opp_types.append(OpportunityType.PROJECT_FUNDING)
                elif any(cp in p_lower for cp in ["algora", "polar", "opire"]):
                    # Task 6: A platform funding link alone is supporting evidence (PLATFORM_LINK), not standalone proof
                    evidences.append(
                        Evidence(
                            evidence_type=EvidenceType.PLATFORM_LINK.value,
                            source_url=link.url,
                            source_kind="funding_links",
                            extracted_claim=f"Platform profile: {link.platform}",
                            confidence=0.85,
                            evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
                            supports_paid_claim=False,
                        )
                    )
                else:
                    # Task 5 & 6: Maintainer donation / sponsorship only!
                    evidences.append(
                        Evidence(
                            evidence_type=EvidenceType.FUNDING_ONLY.value,
                            source_url=link.url,
                            source_kind="funding_links",
                            extracted_claim=f"Project creator sponsorship link: {link.platform}",
                            confidence=0.85,
                            evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
                            supports_paid_claim=False,
                        )
                    )
                    if OpportunityType.PROJECT_FUNDING not in opp_types:
                        opp_types.append(OpportunityType.PROJECT_FUNDING)

            if target.has_funding_yml and OpportunityType.PROJECT_FUNDING not in opp_types:
                opp_types.append(OpportunityType.PROJECT_FUNDING)
                evidences.append(
                    Evidence(
                        evidence_type=EvidenceType.FUNDING_ONLY.value,
                        source_kind="funding_yml",
                        extracted_claim="Repository includes .github/FUNDING.yml",
                        confidence=0.80,
                        evidence_strength=EvidenceStrength.FIRST_PARTY,
                        supports_paid_claim=False,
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
            repo_node_id=target.repo_node_id,
            language=target.language,
            description=target.description,
            body_content=target.readme,
            activity=activity,
            evidences=evidences,
            opportunity_types=list(dict.fromkeys(opp_types)),
            funding_data=target.repo_funding,
        )

    def to_macro_target(self) -> MacroTargetData:
        """
        Legacy compatibility adapter for MacroTargetData.
        Note: Issue candidates CANNOT be represented as MacroTargetData (Task 12).
        """
        if self.candidate_kind == CandidateKind.ISSUE:
            raise ValueError(
                f"CandidateKind.ISSUE (issue #{self.issue_number}) cannot be converted to legacy MacroTargetData. "
                "Issues must be processed as Candidate domain objects."
            )

        bounty_policy = ""
        security_policy = ""
        for e in self.evidences:
            if e.source_kind == "bounty_md" or e.evidence_type in (EvidenceType.PAYOUT_POLICY.value, EvidenceType.NEGATIVE_POLICY.value):
                if not bounty_policy:
                    bounty_policy = e.extracted_claim
            elif e.source_kind == "security_md" or e.evidence_type in (EvidenceType.SECURITY_BOUNTY_POLICY.value, EvidenceType.SECURITY_POLICY_PRESENT.value):
                if not security_policy:
                    security_policy = e.extracted_claim

        has_bounty = any(e.source_kind == "bounty_md" or e.evidence_type in (EvidenceType.PAYOUT_POLICY.value, EvidenceType.NEGATIVE_POLICY.value) for e in self.evidences)
        has_sec = any(e.source_kind == "security_md" or e.evidence_type in (EvidenceType.SECURITY_BOUNTY_POLICY.value, EvidenceType.SECURITY_POLICY_PRESENT.value) for e in self.evidences)
        has_fund_yml = any(e.evidence_type == EvidenceType.FUNDING_ONLY.value or e.source_kind == "funding_yml" for e in self.evidences)

        return MacroTargetData(
            repo_url=self.repo_url,
            repo_name_with_owner=self.repo_name_with_owner,
            repo_node_id=self.repo_node_id,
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


def verify_paid_evidence(
    signals: Any,
    evidences: List[Evidence],
    legitimacy_score: int,
) -> tuple[bool, str, List[OpportunityType]]:
    """
    Central deterministic verification policy (Task 8 & 9).
    Enforces negative evidence precedence, critical signals completeness,
    and positive allowlist checks.
    """
    # 1. Negative Evidence Precedence (Task 9 + 3C.1 paid scope only)
    for e in evidences:
        if is_paid_disqualifying_negative(e):
            return False, f"Disqualified by negative policy: {e.extracted_claim}", []

    if hasattr(signals, "program_discontinued") and signals.program_discontinued.is_present:
        if signals.program_discontinued.probability_yes is not None and signals.program_discontinued.probability_yes >= 0.60:
            return False, "Disqualified: Reward program explicitly identified as discontinued/ended", []

    if hasattr(signals, "external_contributors_allowed") and signals.external_contributors_allowed.is_present:
        if signals.external_contributors_allowed.probability_yes is not None and signals.external_contributors_allowed.probability_yes < 0.20:
            return False, "Disqualified: External pull requests are not accepted", []

    if hasattr(signals, "reward_non_monetary") and signals.reward_non_monetary.is_present:
        p_non_mon = signals.reward_non_monetary.probability_yes or 0.0
        p_fin = (signals.financial_reward_signal.probability_yes or 0.0) if hasattr(signals, "financial_reward_signal") and signals.financial_reward_signal.is_present else 0.0
        if p_non_mon >= 0.70 and p_fin < 0.50:
            return False, "Disqualified: Rewards are strictly non-monetary (swag/stickers)", []

    if hasattr(signals, "project_funding_only") and signals.project_funding_only.is_present:
        if signals.project_funding_only.probability_yes is not None and signals.project_funding_only.probability_yes >= 0.75:
            con_p = signals.contributor_reward.probability_yes or 0.0 if hasattr(signals, "contributor_reward") and signals.contributor_reward.is_present else 0.0
            sec_p = signals.security_reward.probability_yes or 0.0 if hasattr(signals, "security_reward") and signals.security_reward.is_present else 0.0
            if con_p < 0.35 and sec_p < 0.35:
                return False, "Disqualified: Sponsorship links exist for creator only (no contributor payouts)", [OpportunityType.PROJECT_FUNDING]

    # 2. Critical signals completeness (Task 3)
    if hasattr(signals, "critical_signals_present") and not signals.critical_signals_present:
        return False, "Missing critical Jev decision fields; requires deep review", []

    # 3. Semantic signals check
    p_fin = signals.financial_reward_signal.probability_yes if hasattr(signals, "financial_reward_signal") and signals.financial_reward_signal.is_present and signals.financial_reward_signal.probability_yes is not None else 0.0
    p_act = signals.program_active.probability_yes if hasattr(signals, "program_active") and signals.program_active.is_present and signals.program_active.probability_yes is not None else 0.0
    p_ext = signals.externally_claimable.probability_yes if hasattr(signals, "externally_claimable") and signals.externally_claimable.is_present and signals.externally_claimable.probability_yes is not None else 0.0
    p_con = signals.contributor_reward.probability_yes if hasattr(signals, "contributor_reward") and signals.contributor_reward.is_present and signals.contributor_reward.probability_yes is not None else 0.0
    p_sec = signals.security_reward.probability_yes if hasattr(signals, "security_reward") and signals.security_reward.is_present and signals.security_reward.probability_yes is not None else 0.0

    semantic_ok = (
        p_fin >= 0.65
        and p_act >= 0.55
        and p_ext >= 0.45
        and (p_con >= 0.45 or p_sec >= 0.45)
        and legitimacy_score >= 6
    )
    if not semantic_ok:
        return False, "Semantic signals do not meet confirmed paid thresholds", []

    # 4. Positive paid allowlist check (Task 5)
    valid_paid_evidences = [
        e for e in evidences
        if e.evidence_type in PAID_EVIDENCE_ALLOWLIST
        and e.supports_paid_claim
        and e.confidence >= 0.70
    ]

    if not valid_paid_evidences:
        return False, "Lacks deterministic positive paid evidence from allowlist (generic platform link/unpaid SECURITY.md insufficient)", []

    confirmed_types: List[OpportunityType] = []
    for e in valid_paid_evidences:
        if e.evidence_type == EvidenceType.SECURITY_BOUNTY_POLICY.value:
            if OpportunityType.SECURITY_BOUNTY not in confirmed_types:
                confirmed_types.append(OpportunityType.SECURITY_BOUNTY)
        elif e.evidence_type == EvidenceType.GRANT_PROGRAM.value:
            if OpportunityType.DEVELOPER_GRANT not in confirmed_types:
                confirmed_types.append(OpportunityType.DEVELOPER_GRANT)
        elif e.evidence_type in (EvidenceType.BOUNTY_COMMAND.value, EvidenceType.EXPLICIT_REWARD.value, EvidenceType.PLATFORM_BOT_CONFIRMATION.value):
            if OpportunityType.ISSUE_BOUNTY not in confirmed_types:
                confirmed_types.append(OpportunityType.ISSUE_BOUNTY)
        elif e.evidence_type == EvidenceType.PAYOUT_POLICY.value:
            if OpportunityType.CONTRIBUTOR_BOUNTY not in confirmed_types:
                confirmed_types.append(OpportunityType.CONTRIBUTOR_BOUNTY)

    if p_con >= 0.45 and OpportunityType.CONTRIBUTOR_BOUNTY not in confirmed_types:
        confirmed_types.append(OpportunityType.CONTRIBUTOR_BOUNTY)
    if p_sec >= 0.45 and any(e.evidence_type == EvidenceType.SECURITY_BOUNTY_POLICY.value for e in valid_paid_evidences):
        if OpportunityType.SECURITY_BOUNTY not in confirmed_types:
            confirmed_types.append(OpportunityType.SECURITY_BOUNTY)

    return True, "Deterministic evidence verified", confirmed_types


def finalize_verdict(
    target: Union[MacroTargetData, Candidate],
    verdict: AIVerdict,
) -> AIVerdict:
    """
    Zero-Trust Deterministic Finalizer (Phase 2.6 Task 2).
    Guarantees that NO AI provider (Jev, OpenRouter, MiniMax) can grant final
    VERIFIED status without satisfying the central deterministic verify_paid_evidence policy.
    """
    if isinstance(target, Candidate):
        candidate = target
    else:
        candidate = Candidate.from_macro_target(target)

    # 1. Reconstruct / merge structured deterministic evidences
    evidences: List[Evidence] = list(candidate.evidences)
    if verdict.evidence_url and not any(e.source_url == verdict.evidence_url for e in evidences):
        evidences.append(
            Evidence(
                evidence_type=EvidenceType.PLATFORM_LINK.value,
                source_url=verdict.evidence_url,
                source_kind="verdict",
                extracted_claim=f"Provider cited platform link: {verdict.evidence_url}",
                confidence=0.85,
                evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
                supports_paid_claim=False,
            )
        )

    # 2. Negative evidence precedence (Task 9 & Phase 2.6)
    has_negative = any(is_paid_disqualifying_negative(e) for e in evidences)
    if has_negative:
        verdict.verification_status = VERIFICATION_NONE
        verdict.is_confirmed_paid = False
        verdict.requires_deep_review = False
        verdict.roi_summary = "Zero ROI: Disqualified by negative policy"
        verdict.reasoning = "Deterministic Zero-Trust rejection: Disqualified by explicit negative policy."
        verdict.opportunity_types = [
            t for t in verdict.opportunity_types
            if t not in {
                OpportunityType.ISSUE_BOUNTY,
                OpportunityType.CONTRIBUTOR_BOUNTY,
                OpportunityType.SECURITY_BOUNTY,
                OpportunityType.PAID_PR,
            }
        ]
        verdict.evidences = evidences
        return verdict

    # 3. Check positive paid allowlist
    valid_paid_evidences = [
        e for e in evidences
        if e.evidence_type in PAID_EVIDENCE_ALLOWLIST
        and e.supports_paid_claim
        and e.confidence >= 0.70
    ]

    # 4. Strictly evaluate provider's proposed VERIFIED
    if verdict.verification_status == VERIFICATION_VERIFIED:
        if valid_paid_evidences and verdict.legitimacy_score >= 6:
            verdict.is_confirmed_paid = True
            verdict.requires_deep_review = False
        else:
            # Downgrade: provider claimed VERIFIED, but evidence is insufficient!
            verdict.is_confirmed_paid = False
            if verdict.legitimacy_score >= 4 or verdict.evidence_url or any(e.confidence >= 0.5 for e in evidences):
                verdict.verification_status = VERIFICATION_SUSPECTED
                verdict.requires_deep_review = True
                verdict.reasoning = (
                    f"Zero-Trust Guard: Provider proposed VERIFIED, but downgraded to SUSPECTED. "
                    f"Lacks deterministic allowlist evidence with supports_paid_claim=True."
                )
                verdict.roi_summary = "Unconfirmed / Moderate ROI"
            else:
                verdict.verification_status = VERIFICATION_NONE
                verdict.requires_deep_review = False
                verdict.reasoning = (
                    f"Zero-Trust Guard: Provider proposed VERIFIED, but rejected due to lack of paid evidence."
                )
                verdict.roi_summary = "Zero ROI: No verifiable reward detected"
    elif verdict.verification_status == VERIFICATION_SUSPECTED or verdict.requires_deep_review:
        verdict.is_confirmed_paid = False
        verdict.requires_deep_review = True
    else:
        verdict.is_confirmed_paid = False

    # 5. Opportunity Types validation (Task 6: ISSUE_BOUNTY requires issue-level proof)
    if candidate.candidate_kind == CandidateKind.REPO:
        verdict.opportunity_types = [t for t in verdict.opportunity_types if t != OpportunityType.ISSUE_BOUNTY]
        if verdict.is_confirmed_paid and OpportunityType.CONTRIBUTOR_BOUNTY not in verdict.opportunity_types:
            verdict.opportunity_types.append(OpportunityType.CONTRIBUTOR_BOUNTY)

    verdict.evidences = evidences
    return verdict


# ── Phase 3C.1 / 3D: Multi-track outcomes & canonical aggregation ─────────────

# Phase 3D: centralized track names (no scattered string literals).
TRACK_PAID_REPO = "paid_repo"
TRACK_PAID_ISSUE = "paid_issue"
TRACK_FRIENDLY_REPO = "friendly_repo"
TRACK_SECURITY = "security"
TRACK_GRANT = "grant"


class TrackGoal(str, Enum):
    """What business goal a track serves. Drives aggregate monetary semantics."""
    MONEY = "money"
    REPUTATION = "reputation"


TRACK_GOALS: Dict[str, TrackGoal] = {
    TRACK_PAID_REPO: TrackGoal.MONEY,
    TRACK_PAID_ISSUE: TrackGoal.MONEY,
    TRACK_SECURITY: TrackGoal.MONEY,
    TRACK_GRANT: TrackGoal.MONEY,
    TRACK_FRIENDLY_REPO: TrackGoal.REPUTATION,
}

# Tracks that can confirm payment (derived — never hardcoded per track elsewhere).
MONEY_TRACK_NAMES = frozenset(t for t, g in TRACK_GOALS.items() if g == TrackGoal.MONEY)
REPUTATION_TRACK_NAMES = frozenset(t for t, g in TRACK_GOALS.items() if g == TrackGoal.REPUTATION)

# Phase 4/5: ACTIVE production money tracks (explicit — a future MONEY track is
# NOT production-active until it is added here).
# `friendly_repo` is intentionally NOT active/production (reputation only).
PRODUCTION_MONEY_TRACKS = frozenset({
    TRACK_PAID_REPO,
    TRACK_PAID_ISSUE,
    TRACK_SECURITY,
    TRACK_GRANT,
})
ACTIVE_MONEY_TRACKS = PRODUCTION_MONEY_TRACKS

# Backwards-compatible aliases (Phase 3C.1 names).
PAID_TRACK_NAMES = frozenset({TRACK_PAID_REPO, TRACK_PAID_ISSUE})
FRIENDLY_TRACK_NAME = TRACK_FRIENDLY_REPO

# Status ordering used for deterministic same-track merge tie-breaks.
STATUS_RANK: Dict[str, int] = {
    VERIFICATION_NONE: 0,
    VERIFICATION_SUSPECTED: 1,
    VERIFICATION_VERIFIED: 2,
}


class TrackOutcome(BaseModel):
    """One independent evaluation track's verdict for a single canonical target."""
    track: str
    verification_status: str = VERIFICATION_SUSPECTED
    opportunity_types: List[OpportunityType] = Field(default_factory=list)
    is_confirmed_paid: bool = False
    friendliness_score: int = 0
    legitimacy_score: int = 0
    requires_deep_review: bool = False
    reasoning: str = ""
    evidences: List[Evidence] = Field(default_factory=list)
    evaluated_at: str = ""
    # Phase 5: normalized money metadata (backward compatible defaults; legacy
    # serialized outcomes without these keys still load).
    payout_platform: str = "unknown"
    amount: str = "unknown"
    evidence_url: str = ""
    suggested_rule: str = ""
    roi_summary: str = ""
    # Phase 6: claimability is a separate dimension from payment proof.
    claimability_status: ClaimabilityStatus = ClaimabilityStatus.UNKNOWN
    claimability_reason: str = ""
    # Phase 7: payment state recorded independently so the claimability funnel is exact.
    payment_verified: bool = False
    # Phase 8: current payment state + deterministic primary evidence source.
    payment_state: str = ""      # positive | negative | conflicted | unknown
    payment_source: str = ""     # issue_title | issue_body | issue_comment | trusted_bot
    # Phase 9: canonical winning payment evidence (output truth for money metadata).
    payment_evidence_type: str = ""
    payment_actor: str = ""
    payment_timestamp: str = ""
    payment_claim: str = ""
    # Phase 9: discovered via the actionable_paid query family (discovery only).
    from_actionable_paid: bool = False
    # Phase 10: is the opportunity currently live? (paid_issue only for now)
    freshness_status: FreshnessStatus = FreshnessStatus.UNKNOWN
    freshness_reason: str = ""
    last_relevant_activity_at: str = ""
    # Opportunity age in whole days (-1 = unknown) — diagnostic buckets only.
    freshness_age_days: int = -1
    # Phase 11: semantic review provenance (AI never changes facts, only gated
    # reconciliation). "" | "promoted_claimability" | "revived" | "suppressed_payment"
    semantic_reviewed: bool = False
    semantic_source: str = ""
    semantic_reconciliation: str = ""
    semantic_reason: str = ""
    semantic_valid_spans: int = 0
    semantic_rejected_spans: int = 0
    # Phase E: Current-state & Actionability classification across all money tracks
    actionability_kind: str = "actionable_task"  # "actionable_task" | "confirmed_program"
    program_active: bool = True
    external_eligible: bool = True
    current_entry_point: str = ""


def _known(value: str) -> int:
    return 1 if value and value != "unknown" else 0


def _outcome_merge_key(outcome: TrackOutcome) -> tuple:
    """Total order for same-track merging, so merge(A,B) == merge(B,A).

    Newest evaluation wins; at equal timestamps a stronger/more informative
    outcome wins (status, then known metadata before unknown), with the
    serialized form as the final deterministic tie-break — never insertion order.
    """
    return (
        outcome.evaluated_at or "",
        STATUS_RANK.get(outcome.verification_status, -1),
        1 if outcome.is_confirmed_paid else 0,
        outcome.legitimacy_score,
        outcome.friendliness_score,
        len(outcome.evidences),
        # Phase 5: known money metadata must never be replaced by "unknown".
        _known(outcome.payout_platform),
        _known(outcome.amount),
        1 if outcome.evidence_url else 0,
        1 if outcome.suggested_rule else 0,
        outcome.model_dump_json(),
    )


def merge_track_outcome_maps(
    first: Dict[str, TrackOutcome],
    second: Dict[str, TrackOutcome],
) -> Dict[str, TrackOutcome]:
    """Order-independent merge: same track keeps the newest (then strongest) evaluation."""
    merged: Dict[str, TrackOutcome] = dict(first)
    for track, outcome in second.items():
        current = merged.get(track)
        if current is None:
            merged[track] = outcome
            continue
        merged[track] = max(current, outcome, key=_outcome_merge_key)
    return merged


# ── Phase 4: money-only qualification, payable types, track-aware authority ────

# Opportunity types that represent real money for external contributors.
PAYABLE_OPPORTUNITY_TYPES = frozenset({
    OpportunityType.ISSUE_BOUNTY,
    OpportunityType.CONTRIBUTOR_BOUNTY,
    OpportunityType.PAID_PR,
    OpportunityType.SECURITY_BOUNTY,
    OpportunityType.DEVELOPER_GRANT,
})
# Explicitly NOT payable (context/signal only).
NON_PAYABLE_OPPORTUNITY_TYPES = frozenset({
    OpportunityType.PROJECT_FUNDING,
    OpportunityType.FRIENDLY_ONLY,
})

# Minimum legitimacy for a money track to qualify (paid gold-mine threshold).
MONEY_TRACK_MIN_LEGITIMACY = 6
# Minimum confidence for evidence to count as proof at the money gate.
MONEY_EVIDENCE_MIN_CONFIDENCE = 0.70

AUTHORIZED_ISSUE_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
ISSUE_SPECIFIC_PAID_EVIDENCE_TYPES = frozenset({
    EvidenceType.BOUNTY_COMMAND.value,
    EvidenceType.EXPLICIT_REWARD.value,
    EvidenceType.PLATFORM_BOT_CONFIRMATION.value,
})

# Source kinds that are NOT first-party documents (AI verdicts, API envelopes).
NON_AUTHORITATIVE_SOURCE_KINDS = frozenset({"verdict", "api_response", "provider"})


def is_payable_opportunity_type(opportunity_type: Any) -> bool:
    """True only for opportunity types that represent real contributor money."""
    value = opportunity_type.value if hasattr(opportunity_type, "value") else opportunity_type
    return value in {t.value for t in PAYABLE_OPPORTUNITY_TYPES}


def evidence_is_authoritative_for_track(evidence: Evidence, track: str) -> bool:
    """Phase 4: per-track evidence authority (never weakened from 3B/3D rules).

    paid_issue : authorized human association or trusted platform bot, and an
                 issue-specific paid evidence type.
    paid_repo  : first-party official policy document (never an AI verdict).
    security   : first-party SECURITY_BOUNTY_POLICY evidence.
    grant      : first-party GRANT_PROGRAM evidence.
    """
    if evidence.source_kind in NON_AUTHORITATIVE_SOURCE_KINDS:
        return False

    if track == TRACK_PAID_ISSUE:
        if evidence.evidence_type not in ISSUE_SPECIFIC_PAID_EVIDENCE_TYPES:
            return False
        association = (evidence.actor_association or "").strip().upper()
        return association in AUTHORIZED_ISSUE_ASSOCIATIONS or evidence.evidence_strength == EvidenceStrength.PLATFORM_CONFIRMED

    if track == TRACK_PAID_REPO:
        return (
            evidence.evidence_type == EvidenceType.PAYOUT_POLICY.value
            and evidence.scope == EvidenceScope.PAID_REPO
            and evidence.evidence_strength in (
                EvidenceStrength.FIRST_PARTY,
                EvidenceStrength.AUTHORIZED,
                EvidenceStrength.PLATFORM_CONFIRMED,
            )
        )

    if track == TRACK_SECURITY:
        return (
            evidence.evidence_type == EvidenceType.SECURITY_BOUNTY_POLICY.value
            and evidence.scope == EvidenceScope.SECURITY
            and evidence.evidence_strength
            in (EvidenceStrength.FIRST_PARTY, EvidenceStrength.AUTHORIZED)
        )

    if track == TRACK_GRANT:
        return (
            evidence.evidence_type == EvidenceType.GRANT_PROGRAM.value
            and evidence.scope == EvidenceScope.GRANT
            and evidence.evidence_strength
            in (EvidenceStrength.FIRST_PARTY, EvidenceStrength.AUTHORIZED)
        )

    return False


def is_negative_authoritative_for_track(evidence: Evidence, track: str) -> bool:
    """Authoritative negatives for a track (used by the money gate)."""
    if evidence.evidence_type != EvidenceType.NEGATIVE_POLICY.value or evidence.confidence < 0.60:
        return False
    if track in PAID_TRACK_NAMES:
        return is_paid_disqualifying_negative(evidence)
    if track == TRACK_SECURITY:
        return evidence.scope == EvidenceScope.SECURITY
    if track == TRACK_GRANT:
        return evidence.scope == EvidenceScope.GRANT
    return False


def verify_money_track_outcome(outcome: TrackOutcome) -> bool:
    """Phase 4/5: FINAL zero-trust money authority gate for one track outcome.

    Requires: a track that is EXPLICITLY production-active (a future MONEY track
    is not activated by its goal alone), MONEY goal, VERIFIED, confirmed payment,
    a payable opportunity type, the money legitimacy threshold, at least one
    authoritative positive evidence at sufficient confidence, and no
    authoritative negative for the track. Track verifiers still run first.
    """
    if outcome.track not in PRODUCTION_MONEY_TRACKS:
        return False
    if TRACK_GOALS.get(outcome.track) != TrackGoal.MONEY:
        return False
    if outcome.verification_status != VERIFICATION_VERIFIED:
        return False
    if not outcome.is_confirmed_paid:
        return False
    if not any(is_payable_opportunity_type(t) for t in outcome.opportunity_types):
        return False
    # Phase 10: a paid issue must ALSO be currently live (fresh or revived).
    # Scoped to paid_issue only — no other track has a freshness model yet.
    if outcome.track == TRACK_PAID_ISSUE:
        status = outcome.freshness_status
        value = status.value if hasattr(status, "value") else str(status)
        if value not in {s.value for s in QUALIFYING_FRESHNESS}:
            return False
    # Phase E: Program must be active and external contributors eligible
    if not getattr(outcome, "program_active", True):
        return False
    if not getattr(outcome, "external_eligible", True):
        return False
    if outcome.legitimacy_score < MONEY_TRACK_MIN_LEGITIMACY:
        return False

    positives = [
        e for e in outcome.evidences
        if e.supports_paid_claim and e.confidence >= MONEY_EVIDENCE_MIN_CONFIDENCE
    ]
    if not any(evidence_is_authoritative_for_track(e, outcome.track) for e in positives):
        return False

    if any(is_negative_authoritative_for_track(e, outcome.track) for e in outcome.evidences):
        return False
    return True


# Default rule per money track (used when a track supplies no suggested_rule).
MONEY_TRACK_RULES: Dict[str, str] = {
    TRACK_PAID_REPO: "contributor-bounty",
    TRACK_PAID_ISSUE: "issue-bounty",
    TRACK_SECURITY: "security-bounty",
    TRACK_GRANT: "developer-grant",
}


def strongest_evidence_url(evidences: List[Evidence], require_paid_claim: bool = True) -> str:
    """Deterministic strongest evidence URL (strength, confidence, then URL)."""
    best_url = ""
    best_key: Optional[tuple] = None
    for e in evidences:
        if require_paid_claim and not e.supports_paid_claim:
            continue
        if not e.source_url:
            continue
        rank = EVIDENCE_AUTHORITY_RANK.get(
            e.evidence_strength.value if hasattr(e.evidence_strength, "value") else str(e.evidence_strength), 0
        )
        key = (rank, e.confidence, e.source_url)
        if best_key is None or key > best_key:
            best_url, best_key = e.source_url, key
    return best_url


def candidate_repo_identity(candidate: Candidate) -> str:
    """Repository identity of a candidate (issues group under their parent repo)."""
    if candidate.repo_node_id:
        return f"github:repo:{candidate.repo_node_id}"
    return f"repo:{candidate.repo_name_with_owner or candidate.repo_url}"


def aggregate_money_metadata(outcomes: Dict[str, TrackOutcome]) -> Dict[str, Any]:
    """Phase 5: canonical TargetEntry money fields derived from QUALIFYING money
    outcomes only. Order-independent (tracks processed in sorted order).

    Known values are never overwritten by `unknown`; amounts from different
    tracks are never summed.
    """
    qualifying = sorted(
        (o for o in outcomes.values() if verify_money_track_outcome(o)),
        key=lambda o: o.track,
    )
    if not qualifying:
        return {}

    rules: List[str] = []
    for o in qualifying:
        rule = o.suggested_rule or MONEY_TRACK_RULES.get(o.track, "")
        if rule and rule not in rules:
            rules.append(rule)

    platforms: List[str] = []
    for o in qualifying:
        p = (o.payout_platform or "").strip()
        if p and p != "unknown" and p not in platforms:
            platforms.append(p)

    amounts: List[str] = []
    for o in qualifying:
        a = (o.amount or "").strip()
        if a and a != "unknown" and a not in amounts:
            amounts.append(a)

    # Strongest evidence URL across outcomes; prefer an outcome that carries one.
    url_scores: List[tuple] = []
    for o in qualifying:
        url = o.evidence_url or strongest_evidence_url(o.evidences)
        if url:
            strength = max(
                [EVIDENCE_AUTHORITY_RANK.get(
                    e.evidence_strength.value if hasattr(e.evidence_strength, "value") else str(e.evidence_strength), 0)
                 for e in o.evidences if e.supports_paid_claim] or [0]
            )
            url_scores.append((strength, url, o.track))
    evidence_url = max(url_scores)[1] if url_scores else ""

    roi_summary = next((o.roi_summary for o in qualifying if o.roi_summary), "")

    return {
        "rule": rules[0] if len(rules) == 1 else "+".join(rules),
        "payout_platform": ", ".join(platforms) if platforms else "unknown",
        "bounty_amount": ", ".join(amounts) if amounts else "unknown",
        "evidence_url": evidence_url,
        "roi_summary": roi_summary,
    }


def is_qualifying_money_outcome(outcome: TrackOutcome) -> bool:
    """Single rule used by the Scanner to place a target in `qualified`."""
    return verify_money_track_outcome(outcome)


def is_qualifying_track_outcome(outcome: TrackOutcome) -> bool:
    """DEPRECATED (Phase 4): legacy mixed-goal rule.

    Kept only for backwards-compatible imports; production qualification is
    money-only via `is_qualifying_money_outcome`.
    """
    return is_qualifying_money_outcome(outcome)


def aggregate_track_outcomes(outcomes: Dict[str, TrackOutcome]) -> Dict[str, Any]:
    """Canonical aggregate of independent track outcomes (Phase 3C.1 / 3D).

    Order-independent by construction. Monetary confirmation comes from the
    centralized TRACK_GOALS mapping, so new MONEY tracks (security, grant) are
    handled without touching this function.

    Notable rule: overall status can be VERIFIED while requires_deep_review is
    True — one track is verified and a DIFFERENT independent track needs review.
    """
    if not outcomes:
        return {}

    values = list(outcomes.values())
    statuses = [o.verification_status for o in values]
    if VERIFICATION_VERIFIED in statuses:
        status = VERIFICATION_VERIFIED
    elif VERIFICATION_SUSPECTED in statuses:
        status = VERIFICATION_SUSPECTED
    else:
        status = VERIFICATION_NONE

    opportunity_types: List[OpportunityType] = []
    for o in values:
        for t in o.opportunity_types:
            if t not in opportunity_types:
                opportunity_types.append(t)

    evidences: List[Evidence] = []
    seen = set()
    for o in values:
        for e in o.evidences:
            key = (e.evidence_type, e.source_kind, e.source_url, e.extracted_claim, e.scope)
            if key not in seen:
                seen.add(key)
                evidences.append(e)

    # Friendliness can never be produced or erased by a money track.
    friendliness = max(
        [o.friendliness_score for o in values
         if TRACK_GOALS.get(o.track) == TrackGoal.REPUTATION] or [0]
    )
    legitimacy = max([o.legitimacy_score for o in values] or [0])
    is_confirmed_paid = any(
        o.is_confirmed_paid and TRACK_GOALS.get(o.track) == TrackGoal.MONEY
        for o in values
    )
    requires_deep_review = any(
        o.requires_deep_review or o.verification_status == VERIFICATION_SUSPECTED
        for o in values
    )

    reasoning = " | ".join(
        f"[{o.track}: {o.verification_status}] {o.reasoning}".strip()
        for o in sorted(values, key=lambda x: x.track)
        if o.reasoning or o.verification_status
    )

    return {
        "verification_status": status,
        "opportunity_types": opportunity_types,
        "evidences": evidences,
        "is_confirmed_paid": is_confirmed_paid,
        "friendliness_score": friendliness,
        "legitimacy_score": legitimacy,
        "requires_deep_review": requires_deep_review,
        "reasoning": reasoning,
        "priority_score": "High Priority" if status == VERIFICATION_VERIFIED else "Review Required",
    }


class VerificationResult(BaseModel):
    candidate_id: str
    target_url: str = ""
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
    requires_deep_review: bool = False
    # Phase 6: claimability is reported separately from payment verification.
    claimability_status: str = ClaimabilityStatus.UNKNOWN.value
    claimability_reason: str = ""
    # Phase 7: payment-verification flag, independent of claimability.
    payment_verified: bool = False
    # Phase 8: current payment state + deterministic primary evidence source.
    payment_state: str = ""
    payment_source: str = ""
    # Phase 9: retained canonical winning payment evidence (auditable) + normalized
    # fields derived from it. funding_scale is the canonical amount when known.
    winning_payment_evidence: Optional[Evidence] = None
    payment_evidence_type: str = ""
    payment_actor: str = ""
    payment_timestamp: str = ""
    payment_claim: str = ""
    payment_source_url: str = ""
    # Phase 10: opportunity liveness (paid_issue only).
    freshness_status: FreshnessStatus = FreshnessStatus.UNKNOWN
    freshness_reason: str = ""
    last_relevant_activity_at: str = ""
    freshness_age_days: int = -1
    # Phase 11: semantic review provenance.
    semantic_reviewed: bool = False
    semantic_source: str = ""
    semantic_reconciliation: str = ""
    semantic_reason: str = ""
    semantic_valid_spans: int = 0
    semantic_rejected_spans: int = 0
    # Phase E: Current-state & Actionability classification
    actionability_kind: str = "actionable_task"
    program_active: bool = True
    external_eligible: bool = True
    current_entry_point: str = ""

    @property
    def is_confirmed_paid(self) -> bool:
        """
        Task 5 & 8: True ONLY if VERIFIED, negative policy did not disqualify,
        and allowed positive evidence supports the claim.
        """
        if self.verification_status != VERIFICATION_VERIFIED:
            return False

        # Negative evidence precedence (paid-scoped only; friendly negatives
        # must never invalidate a paid claim)
        has_negative = any(is_paid_disqualifying_negative(e) for e in self.evidences)
        if has_negative:
            return False

        # Positive allowlist & supports_paid_claim requirement
        has_strong_paid_evidence = any(
            e.evidence_type in PAID_EVIDENCE_ALLOWLIST
            and e.supports_paid_claim
            and e.confidence >= 0.70
            for e in self.evidences
        )

        paid_types = {
            OpportunityType.ISSUE_BOUNTY,
            OpportunityType.CONTRIBUTOR_BOUNTY,
            OpportunityType.PAID_PR,
            OpportunityType.DEVELOPER_GRANT,
            OpportunityType.SECURITY_BOUNTY,
        }
        has_paid_type = any(t in paid_types for t in self.opportunity_types)
        return has_paid_type and has_strong_paid_evidence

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
            requires_deep_review=self.requires_deep_review,
            is_confirmed_paid=self.is_confirmed_paid,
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
                    evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
                    supports_paid_claim=False,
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
            requires_deep_review=verdict.requires_deep_review,
        )


class DownstreamHandoffItem(BaseModel):
    """Phase 15 (§40) & §22: Clean, stable handoff contract for downstream agents.

    Downstream schema:
      target_id: Stable canonical identity (e.g. github:issue:<node_id>)
      repo: Repository URL
      issue_url: Issue URL (or repo URL for repository bounties)
      amount: Canonical reward amount (e.g. $500)
      opportunity_type: Canonical opportunity type (paid_issue, paid_repo, security, grant)
      evidence: Winning evidence claim text or source proof URL
      claimability: Work availability state (claimable, unavailable, unknown)
      freshness: Opportunity liveness state (fresh, revived, stale, unknown)
      recommended_next_action: Default downstream agent step (analyze_repository)
    """
    schema_version: str = "2.0"
    target_id: str
    repo: str
    issue_url: str
    amount: str = "unknown"
    opportunity_type: str = "paid_issue"
    evidence: str = ""
    claimability: str = "claimable"
    freshness: str = "fresh"
    recommended_next_action: str = "analyze_repository"
    # Phase E: Current-state separation
    actionability_kind: str = "actionable_task"  # "actionable_task" | "confirmed_program"
    program_active: bool = True
    external_eligible: bool = True
    current_entry_point: str = ""


class TargetEntry(BaseModel):
    entry_type: str = "repo"
    repo_url: str
    target: str = Field(default="", description="Alias for repo_url for backward compatibility")
    canonical_id: str = Field(default="", description="Stable identity: github:issue:<node_id> / github:repo:<node_id>")
    track_outcomes: Dict[str, TrackOutcome] = Field(
        default_factory=dict,
        description="Phase 3C.1: per-track verdicts; scalar fields above are the aggregate",
    )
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
    # Phase 2 & 2.5 domain fields:
    opportunity_types: List[OpportunityType] = Field(default_factory=list)
    evidences: List[Evidence] = Field(default_factory=list)
    requires_deep_review: bool = False
    is_confirmed_paid: bool = False
    # Internal tracking
    legitimacy_score: int = 0
    reasoning: str = ""
    # Phase E: Current-state separation
    actionability_kind: str = "actionable_task"
    program_active: bool = True
    external_eligible: bool = True
    current_entry_point: str = ""

    def model_post_init(self, __context: Any) -> None:
        if self.repo_url and not self.target:
            self.target = self.repo_url
        elif self.target and not self.repo_url:
            self.repo_url = self.target

    def to_downstream_handoff(self) -> Optional[DownstreamHandoffItem]:
        """Phase 15 (§40) & §22: Clean, stable handoff contract for downstream agents.

        Produces an actionable handoff payload for qualified targets holding at least
        one qualifying money track outcome. Returns None if target is not money-qualified.
        """
        qualifying_outcomes = [
            o for o in self.track_outcomes.values()
            if verify_money_track_outcome(o)
        ]
        if not qualifying_outcomes:
            return None

        # Prioritize issue track, then other money tracks in deterministic order
        primary_outcome = min(
            qualifying_outcomes,
            key=lambda o: (0 if o.track == TRACK_PAID_ISSUE else 1, o.track)
        )

        claim = primary_outcome.claimability_status
        claim_val = claim.value if hasattr(claim, "value") else str(claim)

        fresh = primary_outcome.freshness_status
        fresh_val = fresh.value if hasattr(fresh, "value") else str(fresh)

        # Winning evidence / claim text
        evidence_text = primary_outcome.payment_claim or self.evidence_url
        if not evidence_text and primary_outcome.evidences:
            for ev in primary_outcome.evidences:
                if ev.supports_paid_claim and ev.extracted_claim:
                    evidence_text = ev.extracted_claim
                    break

        # Phase E: Distinguish actionable tasks (concrete claimable issues) from confirmed programs
        if primary_outcome.track == TRACK_PAID_ISSUE:
            actionability_kind = "actionable_task"
            next_action = "analyze_repository" if claim_val == ClaimabilityStatus.CLAIMABLE.value else "monitor_task"
        elif primary_outcome.track == TRACK_SECURITY:
            actionability_kind = "confirmed_program"
            next_action = "review_security_policy"
        elif primary_outcome.track == TRACK_GRANT:
            actionability_kind = "confirmed_program"
            next_action = "review_grant_guidelines"
        else:
            actionability_kind = "confirmed_program"
            next_action = "analyze_repository"

        target_id = self.canonical_id or (f"issue:{self.target}" if self.entry_type == "issue" else f"repo:{self.repo_url}")
        issue_url = self.target if self.entry_type == "issue" else self.repo_url

        entry_point = (
            getattr(primary_outcome, "current_entry_point", "")
            or getattr(self, "current_entry_point", "")
            or issue_url
        )

        return DownstreamHandoffItem(
            schema_version="2.0",
            target_id=target_id,
            repo=self.repo_url,
            issue_url=issue_url,
            amount=self.bounty_amount or primary_outcome.amount or "unknown",
            opportunity_type=primary_outcome.track,
            evidence=evidence_text or self.evidence_url or "Verified monetary offer",
            claimability=claim_val,
            freshness=fresh_val,
            recommended_next_action=next_action,
            actionability_kind=actionability_kind,
            program_active=getattr(primary_outcome, "program_active", True),
            external_eligible=getattr(primary_outcome, "external_eligible", True),
            current_entry_point=entry_point,
        )


def target_entry_identity(entry: Union[TargetEntry, Dict[str, Any]]) -> str:
    """Phase 3B.2: primary identity for a sink record (single source of truth).

    Priority:
      1. canonical_id (github:issue:<node_id> / github:repo:<node_id> / ...)
      2. issue entries -> target (issue URL) then repo_url
      3. repo entries   -> repo_url then target
    Legacy issue records (no canonical_id) stay distinct via their issue target URL.
    Returns "" when no identity can be derived (caller must skip such records).
    """
    keys = target_entry_identity_keys(entry)
    return keys[0] if keys else ""


def target_entry_identity_keys(entry: Union[TargetEntry, Dict[str, Any]]) -> List[str]:
    """All identity forms of a record, most-specific first (used for sink merge).

    An issue's `repo_url` is deliberately NOT a matching key when an issue URL is
    known: every issue in a repo shares it, so including it would collapse issues
    into the repository record. This is what lets a legacy record (issue target
    only) merge with a modern one (canonical_id + issue target) on rescan.
    """
    if isinstance(entry, dict):
        get = entry.get
    else:
        def get(key: str, default: Any = None) -> Any:
            return getattr(entry, key, default)

    canonical = (get("canonical_id") or get("target_id") or "").strip()
    entry_type = (get("entry_type") or ("issue" if get("issue_url") else "repo")).strip().lower()
    target = (get("target") or get("issue_url") or "").strip()
    repo_url = (get("repo_url") or get("repo") or "").strip()

    keys: List[str] = []
    if canonical:
        keys.append(canonical)
    if entry_type == "issue":
        if target and target != repo_url:
            keys.append(target)
        if not keys and repo_url:
            keys.append(repo_url)
    else:
        primary = repo_url or target
        if primary:
            keys.append(primary)

    seen: Dict[str, None] = {}
    for k in keys:
        seen.setdefault(k, None)
    return list(seen)


class ScanResult(BaseModel):
    qualified: List[TargetEntry] = Field(default_factory=list)
    total_candidates: int = 0
    survived_hard_filters: int = 0
    analyzed_by_ai: int = 0
    qualified_count: int = 0
    gatekept_count: int = 0
    session_language: str = ""
    star_band: str = ""
    suspected_review: List[TargetEntry] = Field(default_factory=list)
    # Phase 5: lightweight per-track yield metrics (diagnostic, no analytics subsystem).
    track_metrics: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    # Phase 15: downstream agent handoff targets
    handoff_targets: List[DownstreamHandoffItem] = Field(default_factory=list)

