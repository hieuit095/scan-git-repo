"""
Bounty Hunter Radar — GitHub GraphQL API Client

Handles all communication with the GitHub GraphQL API including:
- Paginated issue search (bounty keyword + language + star range + date window)
- Fetching issue body, comments, and timeline items (linked PR detection)
- Humanized inter-request delays with randomized jitter
- Proactive rate limit monitoring (pause at <25% remaining)
- Exponential backoff for HTTP 403/429/502/503 and GraphQL errors
- Full Retry-After / X-RateLimit-Reset / rateLimit.resetAt parsing
"""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

from models import (
    IssueCommentData,
    IssueContext,
    IssueData,
    ScanConfig,
    MacroTargetData,
    RepositoryFundingData,
    FundingLink,
    KNOWN_BOUNTY_BOTS,
)

logger = logging.getLogger("gitscan.github")

GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"

# ── Humanization Constants ────────────────────────────────────────────────────
# Conservative delays tuned to stay well below GitHub rate limits (5000 pts/hr)
# GraphQL search typically costs 1-10 points per query; 2+ seconds between calls
# keeps usage at ~1-2% of rate limit budget per token
HUMAN_DELAY_MIN_S = 5.0
HUMAN_DELAY_MAX_S = 10.0

HUMAN_DELAY_CONTEXT_MIN_S = 3.0
HUMAN_DELAY_CONTEXT_MAX_S = 7.0

# Proactively pause when remaining budget drops below this fraction
RATE_LIMIT_PAUSE_THRESHOLD = 0.25  # 25%

# GitHub default authenticated GraphQL budget
GRAPHQL_RATE_LIMIT_BUDGET = 5000

# ── GraphQL Query: Issue Search ──────────────────────────────────────────────

SEARCH_ISSUES_QUERY = """
query SearchIssues($queryString: String!, $first: Int!, $after: String) {
  rateLimit {
    remaining
    resetAt
    cost
    limit
  }
  search(query: $queryString, type: ISSUE, first: $first, after: $after) {
    issueCount
    pageInfo {
      hasNextPage
      endCursor
    }
    nodes {
      ... on Issue {
        number
        url
        title
        state
        createdAt
        updatedAt
        assignees(first: 1) { totalCount }
        repository {
          url
          nameWithOwner
          stargazerCount
          primaryLanguage { name }
        }
      }
    }
  }
}
"""

# ── GraphQL Query: Issue Context (body + comments + timeline) ────────────────

ISSUE_CONTEXT_QUERY = """
query IssueContext($owner: String!, $name: String!, $number: Int!) {
  rateLimit {
    remaining
    resetAt
    cost
    limit
  }
  repository(owner: $owner, name: $name) {
    hasSponsorshipsEnabled
    fundingLinks {
      platform
      url
    }
    issue(number: $number) {
      body
      updatedAt
      comments(first: 15, orderBy: {field: UPDATED_AT, direction: ASC}) {
        nodes {
          author { login }
          authorAssociation
          body
          createdAt
        }
      }
      timelineItems(last: 50, itemTypes: [CROSS_REFERENCED_EVENT, CONNECTED_EVENT]) {
        nodes {
          __typename
          ... on CrossReferencedEvent {
            source {
              __typename
              ... on PullRequest {
                number
                url
                state
              }
            }
          }
          ... on ConnectedEvent {
            subject {
              __typename
            }
          }
        }
      }
    }
  }
}
}
"""

# ── GraphQL Query: Macro Ecosystem Search ────────────────────────────────────

SEARCH_MACRO_REPOS_QUERY = """
query SearchMacroRepos($queryString: String!, $first: Int!, $after: String) {
  rateLimit {
    remaining
    resetAt
    cost
    limit
  }
  search(query: $queryString, type: REPOSITORY, first: $first, after: $after) {
    pageInfo {
      hasNextPage
      endCursor
    }
    nodes {
      ... on Repository {
        url
        nameWithOwner
        description
        stargazerCount
        updatedAt
        primaryLanguage { name }
        hasSponsorshipsEnabled
        fundingLinks {
          platform
          url
        }
        pullRequests(states: MERGED) { totalCount }
        closed_prs: pullRequests(states: CLOSED) { totalCount }
        readme_md: object(expression: "HEAD:README.md") {
          ... on Blob { text }
        }
        readme_rst: object(expression: "HEAD:README.rst") {
          ... on Blob { text }
        }
        funding_yml: object(expression: "HEAD:.github/FUNDING.yml") {
          ... on Blob { text }
        }
      }
    }
  }
}
"""

class GitHubClientError(Exception):
    """Base exception for GitHub client errors."""
    pass


class GitHubRateLimitError(GitHubClientError):
    """Raised when GitHub rate limit is exhausted and cannot be waited out."""

    def __init__(self, reset_at: Optional[str] = None) -> None:
        self.reset_at = reset_at
        super().__init__(
            f"GitHub rate limit exhausted. Resets at {reset_at or 'unknown'}."
        )


class TokenStatus:
    """Tracks rate limit state for a single GitHub token in the fleet."""
    
    def __init__(self, token: str, index: int) -> None:
        self.token = token
        self.index = index
        self.remaining: Optional[int] = None
        self.total: int = GRAPHQL_RATE_LIMIT_BUDGET
        self.reset_at: Optional[str] = None
    
    @property
    def fraction_remaining(self) -> float:
        """Returns the fraction of rate limit remaining (0.0 to 1.0)."""
        if self.remaining is None:
            return 1.0  # Unknown = assume healthy
        if self.total <= 0:
            return 1.0
        return self.remaining / self.total
    
    @property
    def is_exhausted(self) -> bool:
        """True if this token is below 25% threshold."""
        return self.fraction_remaining < RATE_LIMIT_PAUSE_THRESHOLD
    
    @property
    def display_name(self) -> str:
        """Short name for logging: Token#1, Token#2, etc."""
        return f"Token#{self.index + 1}"


class TokenFleetManager:
    """
    Manages a fleet of GitHub tokens with automatic rotation when rate limits
    drop below the 25% threshold. Ensures the scanner never stops.
    """
    
    def __init__(self, tokens: List[str]) -> None:
        if not tokens:
            raise ValueError("At least one GitHub token is required")
        
        self._tokens = tokens
        self._statuses = [TokenStatus(t, i) for i, t in enumerate(tokens)]
        self._active_index = 0
        self._lock = threading.Lock()
        logger.info(f"🔄 [FLEET] Token Fleet initialized with {len(tokens)} tokens")
    
    @property
    def active_token(self) -> str:
        """Returns the currently active token."""
        return self._tokens[self._active_index]
    
    @property
    def active_status(self) -> TokenStatus:
        """Returns the TokenStatus for the currently active token."""
        return self._statuses[self._active_index]
    
    @property
    def fleet_size(self) -> int:
        """Total number of tokens in the fleet."""
        return len(self._tokens)
    
    @property
    def healthy_count(self) -> int:
        """Number of tokens above the 25% threshold."""
        return sum(1 for s in self._statuses if not s.is_exhausted)
    
    def get_token(self) -> str:
        """
        Returns the currently active token, automatically rotating if needed.
        This method is called before EVERY request.
        """
        with self._lock:
            active = self._statuses[self._active_index]
            
            # Check if current token needs rotation (below 25%)
            if active.is_exhausted:
                self._rotate_to_next_healthy()
            
            return self.active_token
    
    def _rotate_to_next_healthy(self) -> None:
        """
        Find the next healthy token and rotate to it.
        If ALL tokens are exhausted, triggers a fleet-wide pause.
        """
        if self.healthy_count == 0:
            # ALL tokens exhausted - find earliest reset time
            earliest = min((s for s in self._statuses), key=lambda s: s.reset_at or "9999")
            wait_seconds = self._seconds_until_reset(earliest.reset_at)
            logger.warning(
                "🔴 [FLEET] ALL TOKENS EXHAUSTED! Waiting %.0fs for earliest reset "
                "(%s at %s)",
                wait_seconds,
                earliest.display_name,
                earliest.reset_at or "unknown",
            )
            time.sleep(wait_seconds)
            # Reset all tokens after waiting
            for s in self._statuses:
                s.remaining = None
                s.reset_at = None
            return
        
        # Find next healthy token
        original_index = self._active_index
        for _ in range(len(self._statuses)):
            self._active_index = (self._active_index + 1) % len(self._statuses)
            if not self._statuses[self._active_index].is_exhausted:
                old_status = self._statuses[original_index]
                new_status = self._statuses[self._active_index]
                old_pct = old_status.fraction_remaining * 100
                new_pct = new_status.fraction_remaining * 100
                new_rem = new_status.remaining if new_status.remaining is not None else "?"
                new_tot = new_status.total
                logger.info(
                    "🔄 [FLEET] %s exhausted (%.0f%%). Swapping to %s (%.0f%%, %s/%s)",
                    old_status.display_name,
                    old_pct,
                    new_status.display_name,
                    new_pct,
                    new_rem,
                    new_tot,
                )
                return
        
        # Should not reach here, but safety fallback
        self._active_index = 0
    
    def _seconds_until_reset(self, reset_at: Optional[str]) -> float:
        """Calculate seconds until a rate limit reset."""
        if not reset_at:
            return 60.0  # Default 60 seconds
        
        try:
            reset_dt = datetime.fromisoformat(reset_at.replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)
            delta = (reset_dt - now).total_seconds()
            return max(0.1, delta)
        except (ValueError, TypeError):
            return 60.0
    
    def update_token_state(self, token: str, remaining: Optional[int], total: int, reset_at: Optional[str]) -> None:
        """
        Update the rate limit state for a specific token.
        Called after each GraphQL response is parsed.
        """
        with self._lock:
            for status in self._statuses:
                if status.token == token:
                    status.remaining = remaining
                    status.total = total
                    status.reset_at = reset_at
                    
                    pct = status.fraction_remaining
                    if pct < 0.05:
                        logger.critical(f"🔴 [FLEET] {status.display_name} CRITICAL: {remaining}/{total} ({pct*100:.0f}%)")
                    elif pct < RATE_LIMIT_PAUSE_THRESHOLD:
                        logger.warning(f"🟡 [FLEET] {status.display_name} WARNING: {remaining}/{total} ({pct*100:.0f}%)")
                    break
    
    def get_fleet_summary(self) -> str:
        """Returns a human-readable fleet status string."""
        active = self._statuses[self._active_index]
        healthy = self.healthy_count
        total = self.fleet_size
        remaining = active.remaining if active.remaining is not None else "?"
        total_limit = active.total
        return f"Fleet: [{healthy}/{total}] Active: {active.display_name} ({remaining}/{total_limit})"
    
    def get_active_token_suffix(self) -> str:
        """Returns the last 4 characters of the currently active token for display."""
        token = self.active_token
        return token[-4:] if len(token) >= 4 else token
    
    def get_all_token_gauges(self) -> str:
        """
        Returns a compact multi-token gauge string for the TUI dashboard.
        Format: "T1:85% T2:100% T3:62% T4:⚠️EX" for 4 tokens.
        """
        parts = []
        for s in self._statuses:
            if s.remaining is None:
                pct_str = "?"
            else:
                pct = s.fraction_remaining * 100
                pct_str = f"{pct:.0f}%"
            
            if s.index == self._active_index:
                marker = "→"
            elif s.is_exhausted:
                marker = "⚠️"
            else:
                marker = " "
            
            parts.append(f"T{s.index + 1}:{marker}{pct_str}")
        
        return " ".join(parts)


class GitHubClient:
    """
    Production-grade GitHub GraphQL API client with:
    - Humanized inter-request delays
    - Proactive rate limit pausing at <25% remaining
    - Exponential backoff + jitter on errors
    - Full HTTP header and GraphQL rateLimit parsing
    """

    MAX_RETRIES = 7
    BASE_BACKOFF_S = 2.0
    MAX_BACKOFF_S = 180.0
    PAGE_SIZE = 20
    REQUEST_TIMEOUT_S = 30.0

    def __init__(self, config: ScanConfig) -> None:
        self._config = config
        self._fleet = TokenFleetManager(config.github_tokens)
        self._client = httpx.Client(
            headers={
                "Authorization": f"Bearer {self._fleet.active_token}",
                "Content-Type": "application/json",
                "User-Agent": "BountyHunterRadar/1.0",
            },
            timeout=httpx.Timeout(
                connect=10.0,
                read=self.REQUEST_TIMEOUT_S,
                write=10.0,
                pool=10.0,
            ),
            follow_redirects=True,
        )
        # Note: per-token rate limit tracking is now done via fleet manager
    
    @property
    def fleet(self) -> TokenFleetManager:
        """Expose fleet manager for UI/stats access."""
        return self._fleet

    def close(self) -> None:
        """Explicitly close the underlying HTTP client."""
        self._client.close()

    def __enter__(self) -> GitHubClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    # ── Search Operations ──────────────────────────────────────────────────

    def search_macro_ecosystems(
        self,
        language: str,
        star_min: int,
        star_max: int,
        date_start: str,
        date_end: str,
    ) -> List[MacroTargetData]:
        """Search for Macro-Targets (grant programs, ecosystem funds) directly."""
        keywords = 'grant OR bounty OR funding OR "gitcoin" OR "opencollective" OR "algora" OR "retroactive public goods"'
        pages_to_fetch = max(1, self._config.max_search_pages)
        
        all_macros = []
        query_string = (
            f'{keywords} '
            f"in:readme,description "
            f"language:{language} "
            f"stars:{star_min}..{star_max} "
            f"updated:{date_start}..{date_end}"
        )
        logger.info("GitHub macro search query: %s", query_string)
        cursor: Optional[str] = None
        pages_fetched = 0

        while pages_fetched < pages_to_fetch:
            self._proactive_rate_limit_pause()
            variables = {"queryString": query_string, "first": self.PAGE_SIZE, "after": cursor}
            
            data = self._execute_graphql(SEARCH_MACRO_REPOS_QUERY, variables)
            search_data = data.get("search")
            if not search_data: break
            
            self._update_rate_limit_state(data)
            
            for node in search_data.get("nodes", []):
                if not node: continue

                # README: try README.md first, fall back to README.rst
                readme_obj = node.get("readme_md") or node.get("readme_rst") or {}
                readme_text = readme_obj.get("text", "") if isinstance(readme_obj, dict) else ""

                # FUNDING.yml: non-empty text means the file exists and is configured
                funding_yml_obj = node.get("funding_yml") or {}
                funding_yml_text = funding_yml_obj.get("text", "") if isinstance(funding_yml_obj, dict) else ""
                has_funding_yml = bool(funding_yml_text and funding_yml_text.strip())

                lang_obj = node.get("primaryLanguage") or {}
                
                funding = RepositoryFundingData(
                    has_sponsorships=node.get("hasSponsorshipsEnabled", False),
                    funding_links=[FundingLink(platform=l.get("platform", ""), url=l.get("url", "")) 
                                    for l in node.get("fundingLinks", []) if isinstance(l, dict)]
                )
                
                md = MacroTargetData(
                    repo_url=node.get("url", ""),
                    repo_name_with_owner=node.get("nameWithOwner", ""),
                    description=node.get("description") or "",
                    readme=readme_text,
                    language=lang_obj.get("name", "unknown") if lang_obj else "unknown",
                    stars=node.get("stargazerCount", 0),
                    updated_at=node.get("updatedAt", ""),
                    merged_prs=node.get("pullRequests", {}).get("totalCount", 0),
                    closed_prs=node.get("closed_prs", {}).get("totalCount", 0),
                    repo_funding=funding,
                    has_funding_yml=has_funding_yml,
                )
                if has_funding_yml:
                    logger.debug("Macro target %s has FUNDING.yml ✔", md.repo_name_with_owner)
                else:
                    logger.debug("Macro target %s missing FUNDING.yml — score penalized", md.repo_name_with_owner)
                all_macros.append(md)
            
            page_info = search_data.get("pageInfo", {})
            pages_fetched += 1
            if not page_info.get("hasNextPage"):
                break
            cursor = page_info.get("endCursor")
            if not cursor:
                break
            self._humanized_delay("search")
                
        logger.info(
            "RAW COUNT: Macro search complete. Fetched %d ecosystems across %s.",
            len(all_macros),
            language,
        )
        return all_macros

    def search_friendly_repos(
        self,
        language: str,
        star_min: int,
        star_max: int,
        date_start: str,
        date_end: str,
    ) -> List[MacroTargetData]:
        """Search for Friendly Repos (Training grounds) directly."""
        # Vowel bypass: Forces GitHub's text indexer to evaluate the dragnet using
        # common English vowels. Every repository has an 'a', 'e', or 'i' in its
        # name, description, or readme — ensuring the indexer processes the query.
        keywords = '"a" OR "e" OR "i" in:name,description,readme is:public archived:false'
        pages_to_fetch = max(1, self._config.max_search_pages)
        
        all_friendly = []
        query_string = (
            f'{keywords} '
            f"language:{language} "
            f"stars:{star_min}..{star_max}"
        )
        logger.info("GitHub friendly search query: %s", query_string)
        cursor: Optional[str] = None
        pages_fetched = 0

        while pages_fetched < pages_to_fetch:
            self._proactive_rate_limit_pause()
            variables = {"queryString": query_string, "first": self.PAGE_SIZE, "after": cursor}
            
            data = self._execute_graphql(SEARCH_MACRO_REPOS_QUERY, variables)
            search_data = data.get("search")
            if not search_data: break
            
            self._update_rate_limit_state(data)
            
            for node in search_data.get("nodes", []):
                if not node: continue

                readme_obj = node.get("readme_md") or node.get("readme_rst") or {}
                readme_text = readme_obj.get("text", "") if isinstance(readme_obj, dict) else ""
                
                funding_yml_obj = node.get("funding_yml") or {}
                funding_yml_text = funding_yml_obj.get("text", "") if isinstance(funding_yml_obj, dict) else ""
                has_funding_yml = bool(funding_yml_text and funding_yml_text.strip())

                lang_obj = node.get("primaryLanguage") or {}
                
                funding = RepositoryFundingData(
                    has_sponsorships=node.get("hasSponsorshipsEnabled", False),
                    funding_links=[FundingLink(platform=l.get("platform", ""), url=l.get("url", "")) 
                                    for l in node.get("fundingLinks", []) if isinstance(l, dict)]
                )
                
                md = MacroTargetData(
                    repo_url=node.get("url", ""),
                    repo_name_with_owner=node.get("nameWithOwner", ""),
                    description=node.get("description") or "",
                    readme=readme_text,
                    language=lang_obj.get("name", "unknown") if lang_obj else "unknown",
                    stars=node.get("stargazerCount", 0),
                    updated_at=node.get("updatedAt", ""),
                    merged_prs=node.get("pullRequests", {}).get("totalCount", 0),
                    closed_prs=node.get("closed_prs", {}).get("totalCount", 0),
                    repo_funding=funding,
                    has_funding_yml=has_funding_yml,
                )
                all_friendly.append(md)
            
            page_info = search_data.get("pageInfo", {})
            pages_fetched += 1
            if not page_info.get("hasNextPage"):
                break
            cursor = page_info.get("endCursor")
            if not cursor:
                break
            self._humanized_delay("search")
                
        logger.info(
            "RAW COUNT: Friendly search complete. Fetched %d ecosystems across %s.",
            len(all_friendly),
            language,
        )
        return all_friendly

    def search_issues(
        self,
        language: str,
        star_min: int,
        star_max: int,
        date_start: str,
        date_end: str,
    ) -> Tuple[List[IssueData], int]:
        """
        Execute paginated GitHub issue searches for a specific language
        using the bounty keyword, star range, and date window.

        Args:
            language: The target language to search.
            star_min: Minimum star bound for this search iteration.
            star_max: Maximum star bound for this search iteration.
            date_start: Start boundary for issue created/updated date.
            date_end: End boundary for issue created/updated date.

        Returns:
            A tuple of (List of raw IssueData objects, total available count).
        """
        pages_per_lang = max(1, self._config.max_search_pages)
        
        query_string = (
            f'bounty OR "paid issue" OR "algora.io" OR "polar.sh" OR "issuehunt" OR "bountysource" OR "gitcoin.co" '
            f"is:issue is:open no:assignee "
            f"language:{language} "
            f"stars:{star_min}..{star_max} "
            f"updated:{date_start}..{date_end}"
        )
        logger.info("GitHub issue search query: %s", query_string)

        cursor: Optional[str] = None
        pages_fetched = 0
        lang_issues: List[IssueData] = []

        total_count = 0

        while pages_fetched < pages_per_lang:
            self._proactive_rate_limit_pause()

            variables: Dict[str, Any] = {
                "queryString": query_string,
                "first": self.PAGE_SIZE,
                "after": cursor,
            }

            data = self._execute_graphql(SEARCH_ISSUES_QUERY, variables)

            search_data = data.get("search")
            if search_data is None:
                logger.error(
                    "GraphQL response missing 'search' key. Full response: %s",
                    json.dumps(data, indent=2)[:2000],
                )
                raise GitHubClientError(
                    "Malformed GraphQL response: missing 'search' field."
                )

            self._update_rate_limit_state(data)
            
            # Keep track of the total issues available on GitHub matching this query
            total_count = search_data.get("issueCount", total_count)
            logger.info("RAW COUNT: %d matching issues available on GitHub for this shard.", total_count)

            nodes = search_data.get("nodes", [])
            if not nodes:
                logger.info("No more results for %s on page %d.", language, pages_fetched + 1)
                break

            for node in nodes:
                issue = self._parse_issue_search_node(node)
                if issue is not None:
                    lang_issues.append(issue)

            page_info = search_data.get("pageInfo", {})
            pages_fetched += 1
            logger.info(
                "[%s] Page %d/%d fetched — %d issues (total available: %d)",
                language,
                pages_fetched,
                pages_per_lang,
                len(lang_issues),
                total_count,
            )

            if not page_info.get("hasNextPage", False):
                logger.info("No more pages available for %s.", language)
                break

            cursor = page_info.get("endCursor")
            if cursor is None:
                logger.warning("hasNextPage=True but endCursor is None. Stopping.")
                break

            self._humanized_delay("pagination")

        logger.info(
            "RAW COUNT: Issue search complete. Fetched %d issues across %s.",
            len(lang_issues),
            language,
        )
        return lang_issues, total_count

    def fetch_issue_context(self, issue: IssueData) -> IssueContext:
        """
        For a single issue, fetch the full body, last 15 comments, and
        timeline items (to detect linked PRs).

        Includes proactive rate limit checks and humanized delays.
        """
        self._proactive_rate_limit_pause()

        # Parse owner and repo name from repo_name_with_owner ("owner/repo")
        parts = issue.repo_name_with_owner.split("/", 1)
        if len(parts) != 2:
            logger.warning(
                "Cannot parse owner/repo from '%s'. Returning minimal context.",
                issue.repo_name_with_owner,
            )
            return IssueContext(issue=issue)

        owner, repo_name = parts[0], parts[1]

        variables: Dict[str, Any] = {
            "owner": owner,
            "name": repo_name,
            "number": issue.issue_number,
        }

        data = self._execute_graphql(ISSUE_CONTEXT_QUERY, variables)
        self._update_rate_limit_state(data)

        repo_data = data.get("repository")
        if repo_data is None:
            logger.warning(
                "No repository data returned for %s#%d. It may have been deleted.",
                issue.repo_name_with_owner,
                issue.issue_number,
            )
            return IssueContext(issue=issue)

        issue_data = repo_data.get("issue")
        if issue_data is None:
            logger.warning(
                "No issue data returned for %s#%d.",
                issue.repo_name_with_owner,
                issue.issue_number,
            )
            return IssueContext(issue=issue)

        # ── Extract issue body and live timestamp ──
        issue.body = issue_data.get("body") or ""
        live_updated_at = issue_data.get("updatedAt")
        search_updated_at = issue.updated_at
        if live_updated_at and search_updated_at and live_updated_at > search_updated_at:
            logger.info("Freshness sync: %s#%d live updatedAt (%s) is newer than search index (%s)",
                        issue.repo_name_with_owner, issue.issue_number, live_updated_at, search_updated_at)
            issue.updated_at = live_updated_at
        elif live_updated_at:
            issue.updated_at = live_updated_at

        # ── Extract comments ──
        comment_nodes = (
            issue_data.get("comments", {}).get("nodes", [])
            if issue_data.get("comments")
            else []
        )
        comments: List[IssueCommentData] = []
        bot_confirmed = False

        for c in comment_nodes:
            if c is None:
                continue
            author_data = c.get("author")
            author = (
                author_data.get("login", "ghost")
                if author_data and isinstance(author_data, dict)
                else "ghost"
            )
            comment = IssueCommentData(
                author=author,
                author_association=c.get("authorAssociation", "NONE"),
                body=c.get("body", ""),
                created_at=c.get("createdAt"),
            )
            comments.append(comment)

            # Phase 1: Bot confirmation gate
            if comment.is_known_bot and comment.has_bounty_command:
                bot_confirmed = True
                logger.debug(
                    "Bot confirmation detected from @%s for %s#%d",
                    author,
                    issue.repo_name_with_owner,
                    issue.issue_number,
                )

        issue.comments = comments
        issue.bot_confirmed = bot_confirmed

        # ── Detect linked PRs via timelineItems ──
        linked_pr_count = 0
        timeline_data = issue_data.get("timelineItems", {})
        timeline_nodes = (
            timeline_data.get("nodes", []) if isinstance(timeline_data, dict) else []
        )

        for timeline_node in timeline_nodes:
            if timeline_node is None:
                continue

            typename = timeline_node.get("__typename", "")

            if typename == "CrossReferencedEvent":
                source = timeline_node.get("source", {})
                if isinstance(source, dict) and source.get("__typename") == "PullRequest":
                    pr_state = source.get("state", "")
                    pr_url = source.get("url", "")
                    linked_pr_count += 1
                    logger.debug(
                        "  Linked PR detected via CrossReferencedEvent: %s (state=%s)",
                        pr_url,
                        pr_state,
                    )

            elif typename == "ConnectedEvent":
                # ConnectedEvent always links a PR to an issue
                subject = timeline_node.get("subject", {})
                if isinstance(subject, dict) and subject.get("__typename") == "PullRequest":
                    linked_pr_count += 1
                    logger.debug(
                        "  Linked PR detected via ConnectedEvent for %s#%d",
                        issue.repo_name_with_owner,
                        issue.issue_number,
                    )

        issue.linked_pr_count = linked_pr_count

        logger.info(
            "Fetched context for %s#%d: body=%d chars, comments=%d, linked_prs=%d, bot_confirmed=%s",
            issue.repo_name_with_owner,
            issue.issue_number,
            len(issue.body),
            len(comments),
            linked_pr_count,
            issue.bot_confirmed,
        )

        self._humanized_delay("context_fetch")

        return IssueContext(issue=issue)

    # ── Humanization ───────────────────────────────────────────────────────

    def _humanized_delay(self, context: str) -> None:
        """Inject a randomized delay between requests to mimic human browsing."""
        if context == "context_fetch":
            delay = random.uniform(HUMAN_DELAY_CONTEXT_MIN_S, HUMAN_DELAY_CONTEXT_MAX_S)
        else:
            delay = random.uniform(HUMAN_DELAY_MIN_S, HUMAN_DELAY_MAX_S)

        logger.debug(
            "Humanized delay (%.2fs) after %s request.",
            delay,
            context,
        )
        time.sleep(delay)

    # ── Proactive Rate Limit Management ────────────────────────────────────

    def _proactive_rate_limit_pause(self) -> None:
        """
        Check last-known rate limit state BEFORE issuing a request.
        With the fleet, this is now delegated to the fleet manager which
        handles rotation automatically. This method is kept for API compatibility.
        """
        # Fleet manager handles rotation in get_token()
        # This method is now a no-op as rotation happens at token fetch time
        pass

    def _update_rate_limit_state(self, data: Dict[str, Any]) -> None:
        """Extract and store rateLimit fields from a GraphQL response into fleet manager."""
        rate_limit = data.get("rateLimit")
        if not rate_limit or not isinstance(rate_limit, dict):
            return

        remaining = rate_limit.get("remaining")
        reset_at = rate_limit.get("resetAt")
        limit = rate_limit.get("limit")
        cost = rate_limit.get("cost", "?")

        # Get the token that was used for this request
        token_used = self._fleet.active_token

        if isinstance(remaining, int) and isinstance(limit, int) and limit > 0:
            self._fleet.update_token_state(token_used, remaining, limit, reset_at)
        elif isinstance(remaining, int):
            self._fleet.update_token_state(token_used, remaining, GRAPHQL_RATE_LIMIT_BUDGET, reset_at)

        logger.debug(
            "[FLEET] Token %s rate limit: remaining=%s, cost=%s, resets_at=%s",
            self._fleet.active_status.display_name,
            remaining,
            cost,
            reset_at,
        )

    # ── GraphQL Execution with Retry ───────────────────────────────────────

    def _execute_graphql(
        self, query: str, variables: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Execute a GraphQL query with exponential backoff + jitter.
        Handles: HTTP 403/429/502/503, GitHub rate limiting, abuse detection,
        and transient network failures.
        """
        payload = json.dumps({"query": query, "variables": variables})
        attempt = 1
        last_exception: Optional[Exception] = None

        while attempt <= self.MAX_RETRIES:
            try:
                # HOT-SWAP: Get fresh token from fleet (handles rotation if needed)
                current_token = self._fleet.get_token()
                
                # Dynamically update the Authorization header without closing session
                self._client.headers["Authorization"] = f"Bearer {current_token}"
                
                response = self._client.post(
                    GITHUB_GRAPHQL_URL, content=payload
                )

                # HTTP 429: Primary rate limit - rotate token and retry immediately
                if response.status_code == 429:
                    logger.warning(
                        "[FLEET] HTTP 429 received on %s. Rotating token and retrying...",
                        self._fleet.active_status.display_name,
                    )
                    # Mark current token as exhausted to trigger rotation
                    self._fleet.update_token_state(current_token, 0, 5000, None)
                    continue

                # HTTP 403: Secondary rate limit / abuse detection - rotate token
                if response.status_code == 403:
                    logger.warning(
                        "[FLEET] HTTP 403 received on %s. Rotating token and retrying...",
                        self._fleet.active_status.display_name,
                    )
                    # Mark current token as exhausted to trigger rotation
                    self._fleet.update_token_state(current_token, 0, 5000, None)
                    continue

                # Transient server errors
                if response.status_code in (502, 503):
                    backoff = self._calculate_backoff(attempt)
                    logger.warning(
                        "HTTP %d (attempt %d/%d). Retrying in %.1fs.",
                        response.status_code,
                        attempt,
                        self.MAX_RETRIES,
                        backoff,
                    )
                    time.sleep(backoff)
                    attempt += 1
                    continue

                # Other non-2xx responses
                if response.status_code != 200:
                    body_preview = response.text[:500]
                    raise GitHubClientError(
                        f"GitHub API returned HTTP {response.status_code}: "
                        f"{body_preview}"
                    )

                # Parse JSON
                try:
                    body = response.json()
                except (json.JSONDecodeError, ValueError) as exc:
                    raise GitHubClientError(
                        f"Failed to decode GitHub JSON response: {exc}. "
                        f"Raw body (first 500 chars): {response.text[:500]}"
                    ) from exc

                # GraphQL-level errors
                if "errors" in body:
                    errors = body["errors"]
                    error_types = [
                        e.get("type", "UNKNOWN") for e in errors
                    ]
                    error_messages = [
                        e.get("message", "no message") for e in errors
                    ]

                    if "RATE_LIMITED" in error_types:
                        reset_at = self._extract_rate_limit_reset(body)
                        wait_seconds = self._seconds_until_reset(reset_at)
                        logger.warning(
                            "[RATE LIMIT HIT] Sleeping for %.1f seconds... (GraphQL RATE_LIMITED)",
                            wait_seconds,
                        )
                        time.sleep(wait_seconds)
                        continue

                    is_abuse = any(
                        "abuse" in msg.lower()
                        or "secondary rate" in msg.lower()
                        or "has been rate limited" in msg.lower()
                        for msg in error_messages
                    )
                    if is_abuse:
                        backoff = self._calculate_backoff(
                            attempt, multiplier=10.0, floor=120.0
                        )
                        logger.warning(
                            "[RATE LIMIT HIT] Sleeping for %.1f seconds... "
                            "(GraphQL abuse limit, Messages: %s)",
                            backoff,
                            "; ".join(error_messages[:3]),
                        )
                        time.sleep(backoff)
                        continue

                    raise GitHubClientError(
                        f"GraphQL errors: {json.dumps(errors, indent=2)[:1000]}"
                    )

                # Success
                data = body.get("data")
                if data is None:
                    raise GitHubClientError(
                        f"GraphQL response has no 'data' field. Body: "
                        f"{json.dumps(body, indent=2)[:1000]}"
                    )
                return data

            except httpx.TimeoutException as exc:
                last_exception = exc
                backoff = self._calculate_backoff(attempt)
                logger.warning(
                    "Request timeout (attempt %d/%d): %s. Retrying in %.1fs.",
                    attempt, self.MAX_RETRIES, str(exc), backoff,
                )
                time.sleep(backoff)
                attempt += 1
                continue

            except httpx.ConnectError as exc:
                last_exception = exc
                backoff = self._calculate_backoff(attempt)
                logger.warning(
                    "Connection error (attempt %d/%d): %s. Retrying in %.1fs.",
                    attempt, self.MAX_RETRIES, str(exc), backoff,
                )
                time.sleep(backoff)
                attempt += 1
                continue

            except GitHubClientError:
                raise

            except Exception as exc:
                last_exception = exc
                logger.error(
                    "Unexpected error during GraphQL request (attempt %d/%d): "
                    "%s: %s",
                    attempt, self.MAX_RETRIES, type(exc).__name__, str(exc),
                )
                if attempt < self.MAX_RETRIES:
                    backoff = self._calculate_backoff(attempt)
                    time.sleep(backoff)
                    continue
                break

        raise GitHubClientError(
            f"All {self.MAX_RETRIES} retry attempts exhausted. "
            f"Last error: {last_exception!r}"
        )

    # ── Parsing Helpers ────────────────────────────────────────────────────

    def _parse_issue_search_node(
        self, node: Dict[str, Any]
    ) -> Optional[IssueData]:
        """Parse a single issue search result node into an IssueData object."""
        if not node:
            return None

        try:
            url = node.get("url", "")
            number = node.get("number")
            if not url or number is None:
                return None

            state = node.get("state", "OPEN")
            assignees_data = node.get("assignees", {})
            assignees_count = (
                assignees_data.get("totalCount", 0)
                if isinstance(assignees_data, dict)
                else 0
            )

            repo_node = node.get("repository", {}) or {}
            repo_url = repo_node.get("url", "")
            repo_nwo = repo_node.get("nameWithOwner", "")
            stars = repo_node.get("stargazerCount", 0)

            lang_data = repo_node.get("primaryLanguage")
            language = (
                lang_data.get("name")
                if lang_data and isinstance(lang_data, dict)
                else None
            )

            return IssueData(
                issue_number=number,
                issue_url=url,
                title=node.get("title", ""),
                body="",  # populated in fetch_issue_context
                state=state,
                created_at=node.get("createdAt"),
                updated_at=node.get("updatedAt"),
                assignees_count=assignees_count,
                linked_pr_count=0,  # populated in fetch_issue_context
                repo_url=repo_url,
                repo_name_with_owner=repo_nwo,
                language=language,
                stars=stars,
                comments=[],  # populated in fetch_issue_context
            )

        except Exception as exc:
            logger.error(
                "Failed to parse issue search node: %s. Node: %s",
                exc,
                json.dumps(node)[:500],
            )
            return None

    # ── Rate Limit Helpers ─────────────────────────────────────────────────

    def _parse_retry_after(self, response: httpx.Response) -> float:
        """Parse wait duration from HTTP 429 response."""
        retry_after = response.headers.get("Retry-After") or response.headers.get("retry-after")
        if retry_after:
            try:
                return max(float(retry_after), 1.0)
            except (ValueError, TypeError):
                pass

        reset_ts = (
            response.headers.get("X-RateLimit-Reset")
            or response.headers.get("x-ratelimit-reset")
        )
        if reset_ts:
            try:
                reset_time = datetime.fromtimestamp(int(reset_ts), tz=timezone.utc)
                delta = (reset_time - datetime.now(timezone.utc)).total_seconds()
                return max(delta + 5.0, 1.0)
            except (ValueError, TypeError, OSError):
                pass

        return 3600.0

    def _parse_retry_after_for_403(self, response: httpx.Response) -> float:
        """
        Parse wait duration for HTTP 403 (secondary rate limit / abuse).
        Falls back to a conservative 3600s if no header is present.
        """
        retry_after = response.headers.get("Retry-After") or response.headers.get("retry-after")
        if retry_after:
            try:
                return max(float(retry_after), 1.0)
            except (ValueError, TypeError):
                pass

        reset_ts = (
            response.headers.get("X-RateLimit-Reset")
            or response.headers.get("x-ratelimit-reset")
        )
        if reset_ts:
            try:
                reset_time = datetime.fromtimestamp(int(reset_ts), tz=timezone.utc)
                delta = (reset_time - datetime.now(timezone.utc)).total_seconds()
                return max(delta + 5.0, 1.0)
            except (ValueError, TypeError, OSError):
                pass

        logger.warning(
            "HTTP 403 with NO Retry-After or X-RateLimit-Reset header. "
            "Applying aggressive 3600s default wait."
        )
        return 3600.0

    def _extract_rate_limit_reset(
        self, body: Dict[str, Any]
    ) -> Optional[str]:
        """Extract rateLimit.resetAt from a GraphQL response body."""
        rate_limit = body.get("data", {}).get("rateLimit", {})
        if isinstance(rate_limit, dict):
            return rate_limit.get("resetAt")  # type: ignore[return-value]
        return None

    def _seconds_until_reset(self, reset_at: Optional[str]) -> float:
        """Calculate seconds to wait until the rate limit resets."""
        if not reset_at:
            return 60.0

        try:
            reset_time = datetime.fromisoformat(reset_at.replace("Z", "+00:00"))
            delta = (reset_time - datetime.now(timezone.utc)).total_seconds()
            return max(delta + 5.0, 1.0)
        except (ValueError, TypeError):
            return 60.0

    # ── Backoff Helpers ────────────────────────────────────────────────────

    def _calculate_backoff(
        self, attempt: int, multiplier: float = 1.0, floor: float = 0.0
    ) -> float:
        """Exponential backoff with full jitter and optional floor."""
        exp_backoff = min(
            self.BASE_BACKOFF_S * (2 ** (attempt - 1)) * multiplier,
            self.MAX_BACKOFF_S,
        )
        jittered = random.uniform(0.5 * exp_backoff, exp_backoff)
        return round(max(jittered, floor), 2)
