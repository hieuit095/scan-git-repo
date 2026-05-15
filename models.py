"""
Bounty Hunter Radar — Data Models

Pydantic models for configuration, GitHub ecosystem/repo data, AI verdicts,
and the target_repo.json output schema.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import ClassVar, List, Optional, Dict, Any

from pydantic import BaseModel, Field, field_validator

# ── Verification Status Constants ─────────────────────────────────────────────
VERIFICATION_VERIFIED = "VERIFIED"        # Legitimate funding confirmed
VERIFICATION_UNVERIFIED = "UNVERIFIED"    # Funding claimed but unconfirmed
VERIFICATION_SUSPECTED = "SUSPECTED"      # Sketchy or unclear

FREE_MODELS = [
    "google/gemma-4-31b-it:free",
    "nvidia/nemotron-3-super-120b-a12b:free",
    "qwen/qwen3-coder:free",
    "openai/gpt-oss-120b:free"
]


class ScanConfig(BaseModel):
    github_tokens: List[str] = Field(..., min_length=1)
    minimax_api_key: str = Field(default="", validate_default=False)
    openrouter_api_key: str = Field(default="", validate_default=False)
    llm_provider: str = Field(default="openrouter")
    minimax_group_id: Optional[str] = Field(default=None)
    stars_min: int = Field(default=50, ge=0)
    stars_max: int = Field(default=5000, ge=1)
    star_range_min: int = Field(default=50, ge=0)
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
        raw = str(v).strip().strip('"').strip("'")
        if not raw:
            raise ValueError("MINIMAX_API_KEY is empty or whitespace-only")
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
            "llm_provider": os.getenv("LLM_PROVIDER", "openrouter"),
            "minimax_group_id": os.getenv("MINIMAX_GROUP_ID", None),
            "stars_min": int(os.getenv("STARS_MIN", "50")),
            "stars_max": int(os.getenv("STARS_MAX", "5000")),
            "star_range_min": int(os.getenv("STAR_RANGE_MIN", os.getenv("STARS_MIN", "50"))),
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

    # Phase 2: FUNDING.yml presence
    has_funding_yml: bool = Field(
        default=False,
        description="True if .github/FUNDING.yml was found and is non-empty.",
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
        1-10 Value Score. FUNDING.yml presence is a strong positive signal;
        absence is a meaningful negative signal.
        """
        score = 1

        # Funding platform signals
        if self.repo_funding.is_funded:
            score += 3
        if self.has_funding_yml:
            score += 2  # Explicit, maintained funding commitment
        else:
            score -= 1  # Penalize missing FUNDING.yml

        # Merge rate: proxy for maintainer responsiveness
        if self.merge_rate > 0.4:
            score += 2
        elif self.merge_rate > 0.2:
            score += 1

        # README keyword signals
        lower_readme = self.readme.lower()
        if "grant" in lower_readme:
            score += 2
        if "bounty" in lower_readme:
            score += 2
        if "sponsor" in lower_readme:
            score += 1
        if "ecosystem fund" in lower_readme:
            score += 3

        return max(1, min(10, score))

    def passes_hard_filters(self) -> tuple[bool, str]:
        if self.repo_value_score < 2:
            return False, f"Repo value score too low ({self.repo_value_score}/10)"
        # SAFETY CATCH #1: merge_rate guard — dead projects with no PRs are invalid
        if self.merge_rate < 0.20:
            return False, f"Merge rate too low ({self.merge_rate:.1%})"
        return True, "passed"

    def estimate_tokens(self) -> int:
        """Estimate tokens for batching (words * 1.3)"""
        text = f"{self.description} {self.readme}"
        return int(len(text.split()) * 1.3)


class AIVerdict(BaseModel):
    """AI verdict for a single ecosystem target."""
    ref_id: str = ""
    target_url: str = Field(default="", description="The URL of the ecosystem")
    entry_type: str = "repo"   # Always "repo" for ecosystem targets
    verification_status: str = "SUSPECTED"   # "VERIFIED" | "UNVERIFIED" | "SUSPECTED"
    language: str = "unknown"
    funding_scale: str = "unknown"   # E.g., "$50k Grant Pool", "Monthly Stipends"
    legitimacy_score: int = 0         # 1-10: Based on evidence of past payouts
    friendliness_score: int = 0       # 1-10: Based on community welcome and openness
    roi_summary: str = ""             # Brief analysis of effort vs. reward
    reasoning: str = ""              # Deep analysis citing specific proof
    # NEW COGNITIVE FIELDS FOR DOWNSTREAM:
    priority_score: str = "Standard Recon"
    ai_policy: str = "Neutral"
    diamond_target: bool = False
    suggested_rule: str = ""
    repo_summary: str = ""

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
    repo_fund_status: str = "unknown"
    priority_score: str = "Standard Recon"
    roi_summary: str = ""
    friendliness_score: int = 0
    ai_policy: str = "Neutral"
    diamond_target: bool = False
    scanned_at: str = ""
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
