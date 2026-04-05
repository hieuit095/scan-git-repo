"""
Bounty Hunter Radar — MiniMax AI Bounty Verifier

Evaluates GitHub issues using the MiniMax-M2.7 model to determine whether
a /bounty command represents a legitimately funded reward or a fake/spam/misuse.

Verification rules:
- A valid bounty requires authorization: the /bounty command must come from a
  repo OWNER, MEMBER, or COLLABORATOR — OR be confirmed by a known bounty bot
  (algora-io[bot], polar-sh, etc.).
- Random contributor comments of /bounty with no bot confirmation = hard reject.
- Contextual misuse (discussing "bounty" as a feature name or variable) = hard reject.
- Failed/ambiguous AI analysis → is_paid_bounty: False (guaranteed gatekeeper rejection).
"""

from __future__ import annotations

import json
import logging
import random
import re
import time
from typing import Any, Dict, List, Optional, Union

import httpx

from pydantic import ValidationError

from models import (
    IssueCommentData,
    IssueContext,
    MacroTargetData,
    MiniMaxVerdict,
    ScanConfig,
    BOUNTY_COMMAND_REGEX,
)

logger = logging.getLogger("gitscan.minimax")

MINIMAX_API_URL = "https://api.minimax.io/v1/chat/completions"
MINIMAX_MODEL = "MiniMax-M2.7"

# ── System Prompts ────────────────────────────────────────────────────────────

SYSTEM_PROMPT_MICRO = """\
You are a Zero-Trust GitHub Bounty Validator and ROI Strategist analyzing a BATCH of multiple issues.
Your job: determine whether each GitHub Issue contains a LEGITIMATE, FINANCIALLY BACKED bounty
command issued by someone with authority to pay.

You will receive multiple targets, each wrapped in:
--- TARGET_ID: <url> ---
[Content]
--- END TARGET_ID: <url> ---

You MUST produce a single JSON object with EXACTLY this structure:
{
  "results": [
    {
      "target_url": "<exact url from TARGET_ID>",
      "is_paid_bounty": <true or false>,
      "bounty_amount": "<string, e.g. '$100', '$500', 'unknown'>",
      "issue_difficulty": <integer from 1 to 10>,
      "issue_info": "<2-3 sentence technical summary>",
      "reasoning": "<1-3 sentences citing specific evidence for your decision>",
      "priority_score": "<High-Value Mission | Medium | Low-Hanging Fruit | High Difficulty>",
      "roi_summary": "<Effort vs Reward, Merge Probability estimate>",
      "friendliness_score": <integer from 1 to 10>,
      "ai_policy": "<Welcoming | Neutral | Restrictive>"
    }
  ]
}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ MONEY IS KING — TIERED VALIDATION ━━━━━━━━━━━━━━━━━━━━━
TIER 1 — CONFIRMED FINANCIAL COMPENSATION (ACCEPT): Money bypasses ALL filters.
  ✅ If there is confirmed financial compensation (bounty amount, reward promise, payment evidence):
     - Set is_paid_bounty: TRUE
     - Ignore ALL friendliness/bureaucracy filters
     - Money is King — difficulty is irrelevant when there is real payment
     - Note "Strict but Paid" in roi_summary if the repo is restrictive

TIER 2 — AMBIGUOUS / NEEDS AI EVALUATION (DEFERRING):
  ⚠️ If issue body/title contains "bounty" or "reward" keywords but no dollar amount confirmed:
     - Set is_paid_bounty: based on YOUR contextual evaluation
     - Look for payment platform links (Polar, Gitcoin, Algora, Open Collective)
     - Look for maintainer promises of payment in comments
     - If still ambiguous → is_paid_bounty: false

TIER 3 — NO MONEY (STRICT FRIENDLINESS GATE):
  ❌ If there is NO confirmed financial compensation:
     - Set is_paid_bounty: FALSE
     - STRICTLY evaluate friendliness: must be >= 6.0 to be useful
     - A low friendliness_score (below 6) means this repo wastes contributor time for NO reward
     - Only repos with courteous communication and clear onboarding are worth Reputation Farming

RULE 1 — COMMAND vs NARRATIVE (MOST CRITICAL):
  IMPERATIVE (ACCEPT): A maintainer issues a command. (e.g. "/bounty $500")
  NARRATIVE (REJECT): A user discusses the idea. (e.g. "Can we add a bounty here?")
  If ONLY narrative mentions exist → is_paid_bounty: false.

RULE 2 — AUTHORIZATION: The /bounty command is only binding if posted by:
  a) A commenter tagged [OWNER], [MEMBER], or [COLLABORATOR].
  b) A recognized bounty bot confirming a dollar amount.
  If PRE_FILTER_SIGNAL is NEGATIVE and no bot confirmation exists → defer to TIER rules above.

RULE 3 — SPAM/TROLL REJECTION:
  Reject if amount > $50,000, looks like spam, or command is in template text.

CRITICAL — HALLUCINATION PREVENTION:
  For `bounty_amount`, output ONLY the specific, exact reward for the single task/issue.
  DO NOT output: ecosystem fund totals, grant program budgets, VC funding rounds,
  or aggregate pool sizes. Example: if README mentions "we have a $2M ecosystem fund",
  you MUST output 'unknown' for bounty_amount — that is NOT a single-issue bounty.
  No single PR pays more than $50,000.

RULE 4 — FRIENDLINESS AUDIT (MANDATORY FOR ALL TARGETS):
  Always evaluate and populate friendliness_score and ai_policy:
  - friendliness_score (1-10): Evaluate the repository for 'Reputation Farming' potential. Does the README/CONTRIBUTING indicate a non-toxic maintainer? Do they have a high probability of accepting simple PRs from newcomers? A score of 6.0+ means the maintainer is chill, easy to work with, and good for warming up a GitHub account. Score harshly if there are strict bureaucratic rules or toxic tones.
  - ai_policy: "Welcoming" (AI PRs accepted) | "Neutral" (not mentioned) | "Restrictive" (AI code banned).

  REMEMBER THE TIER PHILOSOPHY:
  - TIER 1 (PAID): Money justifies everything. Don't gate on friendliness.
  - TIER 3 (UNPAID): Only accept friendliness >= 6.0. No money = no tolerance for difficulty.

IMPORTANT: Respond with ONLY the JSON object. No markdown fences, no prose.
Remember the ZERO-TRUST rules: Reject narrative discussion. Only accept OWNER/MEMBER/COLLABORATOR or confirmed Bots.
"""

SYSTEM_PROMPT_MACRO = """\
You are a Zero-Trust GitHub Ecosystem Auditor analyzing a BATCH of ecosystems.
Your job: verify whether a repository represents an ACTIVE, FINANCIALLY BACKED grant program
or ecosystem fund — with verifiable proof of recent payments.

You will receive multiple targets, each wrapped in:
--- TARGET_ID: <url> ---
[Content]
--- END TARGET_ID: <url> ---

You MUST produce a single JSON object with EXACTLY this structure:
{
  "results": [
    {
      "target_url": "<exact url from TARGET_ID>",
      "is_paid_bounty": <true or false>,
      "bounty_amount": "<estimated funding pool size, or 'unknown'>",
      "issue_difficulty": <1>,
      "issue_info": "<2-3 sentence description of the grant program>",
      "reasoning": "<Cite specific proof of payment: dates, amounts, grant announcements>",
      "priority_score": "<High-Value Mission | Medium | Low-Hanging Fruit | High Difficulty>",
      "roi_summary": "<Describe how contributions are rewarded and estimated payout timeline>",
      "friendliness_score": <integer from 1 to 10>,
      "ai_policy": "<Welcoming | Neutral | Restrictive>"
    }
  ]
}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ MONEY IS KING — TIERED AUDIT ━━━━━━━━━━━━━━━━━━━━━━━━
TIER 1 — CONFIRMED FINANCIAL COMPENSATION (ACCEPT): Money bypasses ALL filters.
  ✅ If there is confirmed financial compensation (grant awards, funding pool, payment evidence):
     - Set is_paid_bounty: TRUE
     - Ignore ALL friendliness/bureaucracy filters
     - Money is King — strict ecosystems that pay grants are still worth pursuing

TIER 2 — AMBIGUOUS / NEEDS EVALUATION:
  ⚠️ If ecosystem mentions funding/grants but no concrete payment evidence:
     - Set is_paid_bounty: based on YOUR contextual evaluation
     - Look for payment platform links (Polar, Gitcoin, Algora, Open Collective)
     - Look for grant announcements with dates and amounts
     - If still ambiguous → is_paid_bounty: false

TIER 3 — NO MONEY (STRICT FRIENDLINESS GATE):
  ❌ If there is NO confirmed financial compensation:
     - Set is_paid_bounty: FALSE
     - STRICTLY evaluate friendliness: must be >= 6.0 to be useful
     - A low friendliness_score (below 6) means this ecosystem wastes contributor time for NO reward
     - Only welcoming ecosystems (score >= 6) are worth Reputation Farming investment

RULE 1 — PROOF OF PAYMENT (MOST CRITICAL):
  Mark is_paid_bounty: true ONLY if the README contains concrete financial evidence:
    ✅ ACCEPT: Announced grant awards, explicit mention of paid programs, dated payment evidence.
    ❌ REJECT: General "we welcome contributions", vague "sponsorship", no dates mentioned.

RULE 2 — RECENCY (6-MONTH WINDOW):
  If the most recent payment evidence is OLDER THAN 6 MONTHS from today, or if no dates
  are mentioned, set is_paid_bounty: false.

RULE 3 — FRIENDLINESS AUDIT (MANDATORY FOR ALL ECOSYSTEMS):
  Always evaluate and populate friendliness_score and ai_policy:
  - friendliness_score (1-10): Evaluate the repository for 'Reputation Farming' potential. Does the README/CONTRIBUTING indicate a non-toxic maintainer? Do they have a high probability of accepting simple PRs from newcomers? A score of 6.0+ means the maintainer is chill, easy to work with, and good for warming up a GitHub account. Score harshly if there are strict bureaucratic rules or toxic tones.
  - ai_policy: "Welcoming" (AI PRs accepted) | "Neutral" (not mentioned) | "Restrictive" (AI code banned).

  REMEMBER THE TIER PHILOSOPHY:
  - TIER 1 (FUNDED): Money justifies everything. Don't gate on friendliness.
  - TIER 3 (UNFUNDED): Only accept friendliness >= 6.0. No money = no tolerance for difficulty.

CRITICAL — HALLUCINATION PREVENTION:
  For `bounty_amount`, output ONLY the estimated per-contributor payout, NOT the total ecosystem fund.
  If the ecosystem has a $2M fund but pays out $500-$2000 per grant, output '$500-$2000' or 'unknown'.
  DO NOT output the $2M total. Ecosystem-level totals are NOT single-bounty amounts.

IMPORTANT: Respond with ONLY the JSON object. No markdown fences, no prose.
Remember the ZERO-TRUST rules: Reject vague sponsorship. Require concrete, dated payment evidence.
"""

# ── Prompt Construction ───────────────────────────────────────────────────────

def _build_target_prompt(target: IssueContext | MacroTargetData) -> tuple[str, str]:
    """Construct the AI prompt from an enriched context. Returns (system_prompt, user_content)"""
    parts: List[str] = []

    if isinstance(target, MacroTargetData):
        # Phase 2: Inject FUNDING.yml signal
        funding_yml_signal = "PRESENT" if target.has_funding_yml else "MISSING"
        parts.append(f"## Ecosystem Repo: {target.repo_name_with_owner}")
        parts.append(f"**Description:** {target.description}")
        parts.append(f"**FUNDING_YML_SIGNAL:** {funding_yml_signal}")
        parts.append(f"**Funding Platforms:** {target.repo_funding.repo_fund_status}")
        parts.append(f"**PR Merge Rate:** {target.merge_rate:.0%} ({target.merged_prs} merged / {target.closed_prs} closed)")
        parts.append("### README")
        readme_preview = target.readme[:6000]
        if not readme_preview.strip():
            readme_preview = "(README not available or empty)"
        elif len(target.readme) > 6000:
            readme_preview += "\n[... truncated ...]"
        parts.append(readme_preview)
        return SYSTEM_PROMPT_MACRO, "\n".join(parts)

    else:
        issue = target.issue

        # Phase 3: Regex pre-filter signal — inject context for AI
        has_command = bool(BOUNTY_COMMAND_REGEX.search(issue.body or ""))
        if not has_command:
            has_command = any(BOUNTY_COMMAND_REGEX.search(c.body) for c in issue.comments)
        pre_filter_signal = "POSITIVE" if has_command else "NEGATIVE"

        parts.append(f"## Issue: {issue.repo_name_with_owner}#{issue.issue_number}")
        parts.append(f"**Title:** {issue.title}")
        parts.append(f"**Language:** {issue.language or 'Unknown'}")
        parts.append(f"**State:** {issue.state}")
        parts.append(f"**PRE_FILTER_SIGNAL:** {pre_filter_signal} (regex match for /bounty $N or /polar pledge)")
        parts.append(f"**Bot Confirmed by Platform:** {'YES' if issue.bot_confirmed else 'NO'}")
        parts.append("")

        parts.append("### Issue Body")
        if issue.body and issue.body.strip():
            body_preview = issue.body[:4000]
            if len(issue.body) > 4000:
                body_preview += "\n\n[... body truncated ...]"
            parts.append(body_preview)
        else:
            parts.append("(No body text)")
        parts.append("")

        parts.append("### Comments (chronological — IMPERATIVE commands vs NARRATIVE discussion)")
        if not issue.comments:
            parts.append("(No comments)")
        else:
            for comment in issue.comments:
                association_tag = f"[{comment.author_association}]"
                body_preview = comment.body[:600]
                if len(comment.body) > 600:
                    body_preview += " [...]"
                ts = comment.created_at or ""
                # Mark comments that contain a valid bounty command
                cmd_marker = " ⚡BOUNTY-CMD" if comment.has_bounty_command else ""
                parts.append(
                    f"**@{comment.author}** {association_tag} ({ts}){cmd_marker}:\n{body_preview}\n"
                )

        return SYSTEM_PROMPT_MICRO, "\n".join(parts)



# ── Analyzer ─────────────────────────────────────────────────────────────────

class MiniMaxAnalyzerError(Exception):
    """Base exception for MiniMax analyzer errors."""
    pass


class MiniMaxNullChoicesError(MiniMaxAnalyzerError):
    """Raised when the API returns 200 OK but choices are null/empty."""
    pass


class MiniMaxAnalyzer:
    """MiniMax-M2.7 bounty verifier with retry, backoff, and strict output parsing."""

    MAX_RETRIES = 4
    BASE_BACKOFF_S = 3.0
    MAX_BACKOFF_S = 90.0
    REQUEST_TIMEOUT_S = 60.0

    # Enforce ≥1 second between API calls to prevent concurrent thread spam
    _last_api_call_time: float = 0.0
    _API_RATE_LIMIT_S: float = 1.0

    def __init__(self, config: ScanConfig) -> None:
        self._config = config
        self._api_key = config.minimax_api_key
        self._client = httpx.Client(
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "User-Agent": "BountyHunterRadar/1.0",
            },
            timeout=httpx.Timeout(
                connect=15.0,
                read=self.REQUEST_TIMEOUT_S,
                write=15.0,
                pool=15.0,
            ),
            follow_redirects=True,
        )

    def close(self) -> None:
        """Explicitly close the underlying HTTP client."""
        self._client.close()

    def __enter__(self) -> MiniMaxAnalyzer:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    # ── Public API ────────────────────────────────────────────────────────

    def analyze_batch(self, targets: List[Union[IssueContext, MacroTargetData]]) -> List[MiniMaxVerdict]:
        """
        Analyze a batch of targets using High-Density prompts.
        Handles mixing of Micro (Issues) and Macro (Ecosystems) seamlessly.
        """
        micro_targets = [t for t in targets if isinstance(t, IssueContext)]
        macro_targets = [t for t in targets if isinstance(t, MacroTargetData)]
        
        results: List[MiniMaxVerdict] = []
        if micro_targets:
            results.extend(self._analyze_batch_type(micro_targets, "micro", current_depth=0))
        if macro_targets:
            results.extend(self._analyze_batch_type(macro_targets, "macro", current_depth=0))
            
        return results

    def _analyze_batch_type(self, targets: list, target_type: str, current_depth: int = 0) -> List[MiniMaxVerdict]:
        """
        Analyze a batch of targets. Accepts both IssueContext and MacroTargetData lists.
        The target_type str determines which system prompt to use.
        """
        if not targets:
            return []

        sys_prompt = SYSTEM_PROMPT_MICRO if target_type == "micro" else SYSTEM_PROMPT_MACRO
        
        user_content_parts = []
        for target in targets:
            _, prompt_part = _build_target_prompt(target)
            target_url = target.issue.issue_url if isinstance(target, IssueContext) else target.repo_url + "#ecosystem"
            user_content_parts.append(f"--- TARGET_ID: {target_url} ---\n{prompt_part}\n--- END TARGET_ID: {target_url} ---")
            
        user_prompt = "\n\n".join(user_content_parts)
        batch_name = f"Batch-{target_type}-Size-{len(targets)}"

        try:
            raw_content = self._call_minimax(sys_prompt, user_prompt, batch_name)
            verdicts = self._parse_batch_verdicts(raw_content)
            
            logger.info("Successfully analyzed %d %s targets.", len(targets), target_type)
            return verdicts

        except (MiniMaxNullChoicesError, MiniMaxAnalyzerError, httpx.TimeoutException) as exc:
            # ── Phase 3: Recursive Binary Split Fail-Safe ──
            if current_depth >= self._config.max_split_depth:
                logger.critical(
                    "MAX_SPLIT_DEPTH (%d) reached during batch processing! Failing %d targets.",
                    self._config.max_split_depth, len(targets)
                )
                fallbacks = []
                for t in targets:
                    target_url = t.issue.issue_url if isinstance(t, IssueContext) else t.repo_url + "#ecosystem"
                    fallback = _hard_reject_verdict(f"FAILED_ANALYSIS: Max split depth reached (error: {exc})")
                    fallback.target_url = target_url
                    fallbacks.append(fallback)
                return fallbacks

            if len(targets) > 1:
                logger.warning(
                    "Batch failed (%s). Initiating Binary Split on %d targets (Depth: %d).", 
                    exc, len(targets), current_depth + 1
                )
                mid = len(targets) // 2
                left = self._analyze_batch_type(targets[:mid], target_type, current_depth + 1)
                right = self._analyze_batch_type(targets[mid:], target_type, current_depth + 1)
                return left + right
            else:
                target_url = targets[0].issue.issue_url if isinstance(targets[0], IssueContext) else targets[0].repo_url
                logger.error("Single target failed: %s | Error: %s", target_url, exc)
                fallback = _hard_reject_verdict(f"Analysis failed during split: {exc}")
                fallback.target_url = target_url
                return [fallback]

    # ── API Call with Retry ───────────────────────────────────────────────

    def _call_minimax(self, sys_prompt: str, user_prompt: str, target_name: str) -> str:
        """
        Call the MiniMax chat completions API with retry and backoff.
        Returns the raw assistant message content string.
        """
        logger.debug(
            "MiniMax prompt for %s:\n%s\n%s",
            target_name,
            "=" * 40,
            user_prompt[:500] + "\n...[truncated]",
        )

        payload: Dict[str, Any] = {
            "model": MINIMAX_MODEL,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,   # Near-deterministic for factual extraction
            "max_tokens": 32768,   # Unrestricted output for batch JSON generation
        }

        attempt = 1
        last_exception: Optional[Exception] = None

        while attempt <= self.MAX_RETRIES:
            # Enforce minimum inter-call spacing (class-level, thread-safe via GIL)
            elapsed = time.time() - MiniMaxAnalyzer._last_api_call_time
            if elapsed < MiniMaxAnalyzer._API_RATE_LIMIT_S:
                sleep_time = MiniMaxAnalyzer._API_RATE_LIMIT_S - elapsed
                logger.debug(
                    "MiniMax rate limit guard: sleeping %.1fs.", sleep_time
                )
                time.sleep(sleep_time)

            MiniMaxAnalyzer._last_api_call_time = time.time()

            try:
                response = self._client.post(
                    MINIMAX_API_URL,
                    content=json.dumps(payload),
                )

                if response.status_code in (429, 403):
                    retry_after = self._parse_retry_after(response)
                    logger.warning(
                        "[RATE LIMIT HIT] Sleeping for %.1f seconds before retrying...",
                        retry_after,
                    )
                    time.sleep(retry_after)
                    continue

                if response.status_code in (500, 502, 503):
                    backoff = self._calculate_backoff(attempt)
                    logger.warning(
                        "MiniMax HTTP %d (attempt %d/%d). Retrying in %.1fs.",
                        response.status_code, attempt, self.MAX_RETRIES, backoff,
                    )
                    time.sleep(backoff)
                    attempt += 1
                    continue

                if response.status_code != 200:
                    body_preview = response.text[:500]
                    raise MiniMaxAnalyzerError(
                        f"MiniMax API returned HTTP {response.status_code}: "
                        f"{body_preview}"
                    )

                try:
                    body = response.json()
                except (json.JSONDecodeError, ValueError) as exc:
                    raise MiniMaxAnalyzerError(
                        f"Failed to decode MiniMax JSON: {exc}. "
                        f"Raw (first 500 chars): {response.text[:500]}"
                    ) from exc

                choices = body.get("choices")
                if choices is None or not isinstance(choices, list) or len(choices) == 0:
                    raise MiniMaxNullChoicesError(
                        f"MiniMax response has no 'choices' or is empty. "
                        f"Body: {json.dumps(body)[:500]}"
                    )

                message = choices[0].get("message", {})
                content = message.get("content", "")

                if not content or not content.strip():
                    raise MiniMaxAnalyzerError(
                        "MiniMax returned empty content in response."
                    )

                logger.debug(
                    "MiniMax raw response (%d chars): %s",
                    len(content),
                    content[:300],
                )
                return content

            except httpx.TimeoutException as exc:
                last_exception = exc
                backoff = self._calculate_backoff(attempt)
                logger.warning(
                    "MiniMax timeout (attempt %d/%d): %s. Retrying in %.1fs.",
                    attempt, self.MAX_RETRIES, str(exc), backoff,
                )
                time.sleep(backoff)
                attempt += 1
                continue

            except httpx.ConnectError as exc:
                last_exception = exc
                backoff = self._calculate_backoff(attempt)
                logger.warning(
                    "MiniMax connection error (attempt %d/%d): %s. Retrying in %.1fs.",
                    attempt, self.MAX_RETRIES, str(exc), backoff,
                )
                time.sleep(backoff)
                attempt += 1
                continue

            except MiniMaxAnalyzerError:
                raise

            except Exception as exc:
                last_exception = exc
                logger.error(
                    "Unexpected error calling MiniMax (attempt %d/%d): %s: %s",
                    attempt, self.MAX_RETRIES, type(exc).__name__, str(exc),
                )
                if attempt < self.MAX_RETRIES:
                    backoff = self._calculate_backoff(attempt)
                    time.sleep(backoff)
                    attempt += 1
                    continue
                break

        raise MiniMaxAnalyzerError(
            f"All {self.MAX_RETRIES} MiniMax retry attempts exhausted. "
            f"Last error: {last_exception!r}"
        )

    # ── Response Parsing ──────────────────────────────────────────────────

    def _parse_batch_verdicts(self, raw_content: str) -> List[MiniMaxVerdict]:
        """
        Parse and validate the MiniMax AI response into a list of MiniMaxVerdicts.
        Expects {"results": [{...}, {...}]}
        """
        try:
            cleaned = raw_content.strip()

            # Strip markdown code fences robustly
            if "```" in cleaned:
                lines = cleaned.split('\n')
                if lines[0].strip().startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].strip().startswith("```"):
                    lines = lines[:-1]
                cleaned = "\n".join(lines).strip()

            # Find JSON object if surrounded by other text
            if not cleaned.startswith("{"):
                brace_start = cleaned.find("{")
                brace_end = cleaned.rfind("}")
                if brace_start != -1 and brace_end != -1 and brace_end > brace_start:
                    cleaned = cleaned[brace_start: brace_end + 1]

            # ── JSON parse ──
            logger.error(f"Raw AI Response length: {len(cleaned)} | Content: {cleaned[:500]}...")
            try:
                parsed = json.loads(cleaned)
            except json.JSONDecodeError as exc:
                logger.warning("_parse_batch: JSON decode failed: %s", exc)
                raise MiniMaxAnalyzerError("Batch JSON Decode Error") from exc

            if not isinstance(parsed, dict) or "results" not in parsed:
                logger.warning("_parse_batch: JSON missing 'results' array.")
                raise MiniMaxAnalyzerError("Batch JSON missing results array")

            verdicts = []
            for item in parsed.get("results", []):
                # Parse each individual verdict
                raw_paid = item.get("is_paid_bounty")
                is_paid_bounty = False
                if isinstance(raw_paid, bool):
                    is_paid_bounty = raw_paid
                elif isinstance(raw_paid, str):
                    is_paid_bounty = raw_paid.lower().strip() == "true"

                raw_amount = item.get("bounty_amount", "unknown")
                bounty_amount = str(raw_amount).strip() if raw_amount else "unknown"

                raw_difficulty = item.get("issue_difficulty")
                try:
                    issue_difficulty = max(1, min(10, int(float(str(raw_difficulty)))))
                except (ValueError, TypeError):
                    issue_difficulty = 5

                target_url = item.get("target_url", "")
                
                raw_friendly = item.get("friendliness_score", 0)
                try:
                    friendliness_score = max(1, min(10, int(float(str(raw_friendly)))))
                except (ValueError, TypeError):
                    friendliness_score = 0
                
                ai_policy = str(item.get("ai_policy", "Unknown")).strip()

                verdicts.append(MiniMaxVerdict(
                    target_url=target_url,
                    is_paid_bounty=is_paid_bounty,
                    bounty_amount=bounty_amount,
                    issue_difficulty=issue_difficulty,
                    issue_info=str(item.get("issue_info", "")).strip(),
                    reasoning=str(item.get("reasoning", "")).strip(),
                    priority_score=str(item.get("priority_score", "Medium")).strip(),
                    roi_summary=str(item.get("roi_summary", "")).strip(),
                    friendliness_score=friendliness_score,
                    ai_policy=ai_policy
                ))

            return verdicts

        except Exception as exc:
            logger.warning("_parse_batch_verdicts error: %s", exc)
            raise MiniMaxAnalyzerError(f"Parse error: {exc}") from exc

    # ── Retry / Backoff Helpers ───────────────────────────────────────────

    def _parse_retry_after(self, response: httpx.Response) -> float:
        """Parse Retry-After header from MiniMax response."""
        retry_after = response.headers.get("Retry-After") or response.headers.get("retry-after")
        if retry_after:
            try:
                return max(float(retry_after), 1.0)
            except (ValueError, TypeError):
                pass
        return 3600.0  # Conservative default

    def _calculate_backoff(self, attempt: int) -> float:
        """Exponential backoff with full jitter."""
        exp_backoff = min(
            self.BASE_BACKOFF_S * (2 ** (attempt - 1)),
            self.MAX_BACKOFF_S,
        )
        jittered = random.uniform(0.5 * exp_backoff, exp_backoff)
        return round(jittered, 2)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _safe_fallback_verdict(reason: str) -> MiniMaxVerdict:
    """
    Return the exact prescribed safe fallback for _parse_verdict failures.
    Values match the Phase 4 directive specification exactly:
      is_paid_bounty=False, bounty_amount="0", issue_difficulty=1,
      issue_info="Analysis failed", reasoning="JSON Parsing Error"
    Guaranteed to be rejected by the Absolute Gatekeeper (is_paid_bounty=False).
    """
    return MiniMaxVerdict(
        is_paid_bounty=False,
        bounty_amount="0",
        issue_difficulty=1,
        issue_info="Analysis failed",
        reasoning=reason,
    )


def _hard_reject_verdict(reason: str) -> MiniMaxVerdict:
    """
    Return a verdict that is GUARANTEED to be rejected by the Absolute Gatekeeper.
    Used by analyze_issue() for API-level errors and ambiguous cases.
    """
    return MiniMaxVerdict(
        is_paid_bounty=False,
        bounty_amount="unknown",
        issue_difficulty=5,
        issue_info="",
        reasoning=f"Analysis failed: {reason}",
    )
