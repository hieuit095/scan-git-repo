"""
Bounty Hunter Radar — Data Models

Pydantic models for configuration, GitHub issue/repo data, AI verdicts,
and the target.json output schema.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import ClassVar, List, Optional, Dict, Any

from pydantic import BaseModel, Field, PrivateAttr, field_validator

# ── Known Bounty Bots ──────────────────────────────────────────────────────────
# Any comment author whose login matches these is treated as platform confirmation.
KNOWN_BOUNTY_BOTS: frozenset[str] = frozenset({
    "algora-io[bot]",
    "algora[bot]",
    "polar-sh[bot]",
    "polar[bot]",
    "opencollective-bot[bot]",
    "opencollective[bot]",
    "bountysource[bot]",
    "bountysource-salt[bot]",
    "gitcoin-bot[bot]",
    "drip-bot[bot]",
    "drife-bot",
    "drife-bot[bot]",
    "gitcoin-passport",
    "gitcoin-passport[bot]",
    "scaffold-eth-bot",
    "scaffold-eth-bot[bot]",
})

# ── Authority Associations (who can legitimately post a /bounty command) ───────
AUTHORITY_ASSOCIATIONS: frozenset[str] = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})

# ── Regex: Valid Bounty Command Patterns ───────────────────────────────────────
# Matches: /bounty $500  /bounty $1,000  /polar pledge $200  /algora bounty $100
# Regex updated: Start-of-line anchor removed for inline command detection
BOUNTY_COMMAND_REGEX = re.compile(
    r"(?:/bounty\s+\$[\d,]+|/polar\s+pledge|/algora\s+bounty\s+\$[\d,]+)",
    re.IGNORECASE | re.MULTILINE,
)


class ScanConfig(BaseModel):
    github_tokens: List[str] = Field(..., min_length=1)
    minimax_api_key: str = Field(..., min_length=1)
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
    target_issue_file: str = Field(default="target_issue.json")
    target_repo_file: str = Field(default="target_repo.json")
    target_friendly_file: str = Field(default="target_friendly.json")
    min_friendly_score: float = Field(default=6.0, ge=1.0, le=10.0)
    dry_run: bool = Field(default=False)
    verbose: bool = Field(default=False)
    daemon_mode: bool = Field(default=False)
    daemon_sleep_minutes: int = Field(default=15, ge=1)
    continuous_mode: bool = Field(default=False)
    max_split_depth: int = Field(default=3, ge=1)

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
    def resolved_issue_path(self) -> str:
        from pathlib import Path
        return str(Path(self.output_dir) / self.target_issue_file)

    @property
    def resolved_repo_path(self) -> str:
        from pathlib import Path
        return str(Path(self.output_dir) / self.target_repo_file)

    @property
    def resolved_friendly_path(self) -> str:
        from pathlib import Path
        return str(Path(self.output_dir) / self.target_friendly_file)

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
            "stars_min": int(os.getenv("STARS_MIN", "50")),
            "stars_max": int(os.getenv("STARS_MAX", "5000")),
            "star_range_min": int(os.getenv("STAR_RANGE_MIN", os.getenv("STARS_MIN", "50"))),
            "star_range_max": int(os.getenv("STAR_RANGE_MAX", os.getenv("STARS_MAX", "5000"))),
            "target_languages": raw_languages,
            "min_qualified_repos": int(os.getenv("MIN_QUALIFIED_REPOS", "10")),
            "ai_batch_size": int(os.getenv("AI_BATCH_SIZE", "10")),
            "ai_max_tokens": int(os.getenv("AI_MAX_TOKENS", "20000")),
            "output_dir": os.getenv("SCAN_OUTPUT_DIR", "."),
            "target_issue_file": os.getenv("TARGET_ISSUE_FILE", "target_issue.json"),
            "target_repo_file": os.getenv("TARGET_REPO_FILE", "target_repo.json"),
            "target_friendly_file": os.getenv("TARGET_FRIENDLY_FILE", "target_friendly.json"),
            "min_friendly_score": float(os.getenv("MIN_FRIENDLY_SCORE", "6.0")),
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


class IssueCommentData(BaseModel):
    author: str = "ghost"
    author_association: str = Field(
        default="NONE",
        description="OWNER | MEMBER | COLLABORATOR | CONTRIBUTOR | NONE",
    )
    body: str = ""
    created_at: Optional[str] = None

    @property
    def is_authority(self) -> bool:
        """True if commenter has power to post binding bounty commands."""
        return self.author_association in AUTHORITY_ASSOCIATIONS

    @property
    def is_known_bot(self) -> bool:
        """True if commenter is a recognized bounty platform bot."""
        return self.author.lower() in KNOWN_BOUNTY_BOTS

    @property
    def has_bounty_command(self) -> bool:
        """True if this comment contains a valid bounty command pattern."""
        return bool(BOUNTY_COMMAND_REGEX.search(self.body))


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


class IssueData(BaseModel):
    issue_number: int
    issue_url: str
    title: str = ""
    body: str = ""
    state: str = "OPEN"
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    assignees_count: int = 0
    linked_pr_count: int = 0
    repo_url: str = ""
    repo_name_with_owner: str = ""
    language: Optional[str] = None
    stars: int = 0
    repo_funding: RepositoryFundingData = Field(default_factory=RepositoryFundingData)
    comments: List[IssueCommentData] = Field(default_factory=list)

    # ── Friendliness ──
    friendliness_score: int = 0
    ai_policy: str = "Unknown"
    contributor_readiness: str = "Unknown"

    # ── Phase 1: Zero-Trust fields ──
    bot_confirmed: bool = Field(
        default=False,
        description="True if a known bounty bot confirmed the reward in a comment.",
    )
    # Private attribute for scanner-internal use (not serialized to JSON)
    _force_paid_eval: bool = PrivateAttr(default=False)

    def passes_hard_filters(self) -> tuple[bool, str]:
        """
        Structural hard filters — no API calls required.
        These run BEFORE context fetch (pre-flight) and AGAIN after (post-context).
        """
        if self.state != "OPEN":
            return False, f"Issue is not open ({self.state})"
        if self.assignees_count > 0:
            return False, "Issue has assignee"
        if self.linked_pr_count > 0:
            return False, "Issue has linked PR"
        return True, "passed"

    def passes_authority_filters(self) -> tuple[bool, str]:
        """
        Phase 1 authority gate — runs POST-CONTEXT only (requires comments).

        Checks that at least one comment with a valid bounty command came from
        an authority figure (OWNER/MEMBER/COLLABORATOR) OR that a recognized
        bounty bot has confirmed the reward.

        Also validates the command itself against BOUNTY_COMMAND_REGEX to
        reject narrative discussions ("we should have a bounty here") vs.
        imperative commands ("/bounty $500").
        """
        if not self.comments:
            # No comments fetched yet — cannot verify authority; defer to AI
            return True, "no comments to check"

        has_authority_command = False
        has_bot_confirmation = False
        has_any_command = False

        for comment in self.comments:
            if comment.has_bounty_command:
                has_any_command = True
                if comment.is_authority:
                    has_authority_command = True
                if comment.is_known_bot:
                    has_bot_confirmation = True

        # Also check issue body for maintainer-posted bounty command
        if BOUNTY_COMMAND_REGEX.search(self.body):
            has_any_command = True
            # Body is posted by issue author — not necessarily an authority.
            # We can't know their association from body alone; rely on comments.

        if not has_any_command:
            return False, "No valid bounty command pattern found (narrative-only match)"

        if not has_authority_command and not has_bot_confirmation:
            return False, (
                "Bounty command posted only by CONTRIBUTOR/NONE with no bot confirmation"
            )

        # Update bot_confirmed in place for downstream use
        self.bot_confirmed = has_bot_confirmation

        return True, "authority confirmed"

    def determine_verification_status(self) -> str:
        """
        VERIFIED  — Authority command + bot confirmation
        UNVERIFIED — Authority command only (no bot)
        SUSPECTED  — No authority command but bot confirmed
        """
        has_authority_command = any(
            c.has_bounty_command and c.is_authority for c in self.comments
        )
        if has_authority_command and self.bot_confirmed:
            return "VERIFIED"
        if has_authority_command:
            return "UNVERIFIED"
        return "SUSPECTED"


class MacroTargetData(BaseModel):
    """Data for Ecosystem Macro-Targets finding grant programs & sponsorships."""
    repo_url: str
    repo_name_with_owner: str
    description: str = ""
    readme: str = ""
    language: Optional[str] = None
    stars: int = 0
    updated_at: Optional[str] = None
    merged_prs: int = 0
    closed_prs: int = 0
    repo_funding: RepositoryFundingData = Field(default_factory=RepositoryFundingData)

    # ── Friendliness ──
    friendliness_score: int = 0
    ai_policy: str = "Unknown"
    contributor_readiness: str = "Unknown"

    # Phase 2: FUNDING.yml presence
    has_funding_yml: bool = Field(
        default=False,
        description="True if .github/FUNDING.yml was found and is non-empty.",
    )

    @property
    def merge_rate(self) -> float:
        total = self.merged_prs + self.closed_prs
        return self.merged_prs / total if total > 0 else 0.0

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
        # NOTE: Financial targets (found via macro search with grant/bounty/funding keywords)
        # bypass merge_rate check. Money is King — if they have funding keywords,
        # we don't care about their merge speed. The AI will evaluate the money.
        # Only strict Dragnet/Friendly targets (if any) would have merge_rate enforced.
        return True, "passed"

    def estimate_tokens(self) -> int:
        """Estimate tokens for batching (words * 1.3)"""
        text = f"{self.description} {self.readme}"
        return int(len(text.split()) * 1.3)


class IssueContext(BaseModel):
    issue: IssueData

    def estimate_tokens(self) -> int:
        """Estimate tokens for batching (words * 1.3)"""
        text_parts = [self.issue.title, self.issue.body]
        for c in self.issue.comments:
            text_parts.append(c.body)
        full_text = " ".join(text_parts)
        return int(len(full_text.split()) * 1.3)


class MiniMaxVerdict(BaseModel):
    target_url: str = Field(default="", description="The URL of the target this verdict applies to")
    is_paid_bounty: bool = False
    bounty_amount: str = "unknown"
    issue_difficulty: int = 5
    issue_info: str = ""
    reasoning: str = ""
    priority_score: str = "Medium"
    roi_summary: str = ""
    friendliness_score: int = 0
    ai_policy: str = "Unknown"

    @field_validator("bounty_amount", mode="before")
    @classmethod
    def validate_bounty_amount(cls, v: object) -> str:
        """Cast all types to string safely; reject hallucinations > $50k."""
        if v is None:
            return "unknown"
        raw = str(v).strip()
        if not raw or raw.lower() in ("unknown", "none", "", "null"):
            return "unknown"
        cleaned = (
            raw.lower()
            .replace("$", "")
            .replace(",", "")
            .replace("usd", "")
            .strip()
        )
        try:
            value = float(cleaned)
        except (ValueError, TypeError):
            return "unknown"
        if value > 50_000.0 or value < 0:
            return "unknown"
        return raw  # preserve original formatting if valid


# ── Verification Status Constants ─────────────────────────────────────────────
VERIFICATION_VERIFIED = "VERIFIED"        # Maintainer command + bot confirmation
VERIFICATION_UNVERIFIED = "UNVERIFIED"    # Maintainer command only, no bot
VERIFICATION_SUSPECTED = "SUSPECTED"      # AI flagged; neither authority nor bot clear


class TargetEntry(BaseModel):
    entry_type: str = Field(default="issue", description="issue, repo, or friendly")
    issue_url: str
    repo_url: str
    # V4.2: Legacy alias for repo_url (execution scripts expect .target)
    target: str = Field(default="", description="Alias for repo_url for backward compatibility with git_pr_loop.ps1")
    language: str = "unknown"
    stars: int = 0
    bounty_amount: str = "unknown"
    repo_fund_status: str = "unknown"
    priority_score: str = "Medium"
    roi_summary: str = ""
    issue_difficulty: int = 5
    issue_info: str = ""
    friendliness_score: int = 0
    ai_policy: str = "Unknown"
    diamond_target: bool = False
    # Phase 4: Zero-Trust verification matrix
    verification_status: str = Field(
        default=VERIFICATION_SUSPECTED,
        description="VERIFIED | UNVERIFIED | SUSPECTED",
    )
    scanned_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    # ── Bounty Amount Hard-Cap Validator ───────────────────────────────────────
    # Prevents AI hallucination crashes: ecosystem funds ($2M) mistakenly
    # returned as single-issue bounties. No single PR pays > $50,000.
    BOUNTY_HARD_CAP: ClassVar[float] = 50000.0

    @field_validator("bounty_amount", mode="before")
    @classmethod
    def validate_bounty_amount(cls, v: object) -> str:
        """Safely parse bounty_amount, cap hallucinations at $50k, reject garbage."""
        if v is None:
            return "unknown"

        raw = str(v).strip()
        if not raw or raw.lower() in ("unknown", "none", "", "null"):
            return "unknown"

        # Strip currency symbols and commas
        cleaned = (
            raw.lower()
            .replace("$", "")
            .replace(",", "")
            .replace("usd", "")
            .replace("usd", "")
            .strip()
        )

        try:
            value = float(cleaned)
        except (ValueError, TypeError):
            return "unknown"

        # Hard-cap: > $50,000 is a hallucination (no single PR pays this)
        if value > cls.BOUNTY_HARD_CAP:
            return "unknown"

        if value < 0:
            return "unknown"

        # Return original formatting if small enough, otherwise the cleaned numeric
        return raw

    @field_validator("language", mode="before")
    @classmethod
    def validate_language(cls, v: object) -> str:
        """V4.2: Force language to lowercase for validator compatibility."""
        if v is None:
            return "unknown"
        return str(v).lower()

    def model_post_dump(self) -> None:
        """Ensure target is always synced with repo_url after any modifications."""
        if self.repo_url and not self.target:
            self.target = self.repo_url
        elif self.target and not self.repo_url:
            self.repo_url = self.target

    def model_dump(self, **kwargs) -> Dict[str, Any]:
        """Override dump to ensure target is always present when repo_url is."""
        data = super().model_dump(**kwargs)
        # Ensure target mirrors repo_url for backward compatibility
        if data.get("repo_url") and not data.get("target"):
            data["target"] = data["repo_url"]
        elif data.get("target") and not data.get("repo_url"):
            data["repo_url"] = data["target"]
        return data


class ScanResult(BaseModel):
    qualified: List[TargetEntry] = Field(default_factory=list)
    total_candidates: int = 0
    survived_hard_filters: int = 0
    analyzed_by_ai: int = 0
    qualified_count: int = 0
    gatekept_count: int = 0
    session_language: str = ""
    star_band: str = ""
