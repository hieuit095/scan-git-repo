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
import time
from typing import Any, Dict, List, Optional, Union

import httpx

from models import (
    IssueContext,
    MacroTargetData,
    MiniMaxVerdict,
    ScanConfig,
    BOUNTY_COMMAND_REGEX,
)

logger = logging.getLogger("gitscan.minimax")

MINIMAX_API_URL = "https://api.minimax.chat/v1/text/chatcompletion_v2"
MINIMAX_MODEL = "MiniMax-M2.7"

# ── System Prompts ────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """\
You are a JSON generator. Your output must strictly adhere to the AnalysisResult schema below.
You are a Zero-Trust GitHub Bounty Validator and ROI Strategist analyzing a BATCH of targets.
Your job: determine whether each GitHub Issue or Repository contains a LEGITIMATE, FINANCIALLY BACKED
bounty command issued by someone with authority to pay, or represents an active funded ecosystem.

Interface AnalysisResult {
  results: Array<{
    entry_type: "issue" | "repo";       // MUST differentiate: issue=Micro, repo=Macro
    target: string;                      // The full GitHub URL
    verification_status: "VERIFIED" | "UNVERIFIED" | "SUSPECTED";
    language: string;                    // lowercase only (e.g. "python", "go", "javascript")
    issue_info: {                        // REQUIRED for issues, NULL for repos
      number: number | null;            // The #ID of the issue
      title: string;
      body: string;
    } | null;
    bounty_amount: string;              // Hard-capped at 50k; "unknown" if not confirmed
    reasoning: string;                  // 1-3 sentences citing specific evidence
  }>
}

You will receive multiple targets, each wrapped in:
--- TARGET_ID: <url> ---
[Content]
--- END_TARGET_ID: <url> ---

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ MONEY IS KING — TIERED VALIDATION ━━━━━━━━━━━━━━━━━━━━━
TIER 1 — CONFIRMED FINANCIAL COMPENSATION (ACCEPT): Money bypasses ALL filters.
  ✅ If there is confirmed financial compensation (bounty amount, reward promise, payment evidence):
     - Set entry_type appropriately, verification_status: "VERIFIED" or "UNVERIFIED"
     - Ignore ALL friendliness/bureaucracy filters
     - Money is King — difficulty is irrelevant when there is real payment

TIER 2 — AMBIGUOUS / NEEDS AI EVALUATION (DEFERRING):
  ⚠️ If target body/title contains "bounty" or "reward" keywords but no dollar amount confirmed:
     - Look for payment platform links (Polar, Gitcoin, Algora, Open Collective)
     - Look for maintainer promises of payment in comments
     - If still ambiguous → set verification_status: "SUSPECTED"

TIER 3 — NO MONEY (REJECT):
  ❌ If there is NO confirmed financial compensation:
     - Set verification_status: "SUSPECTED"
     - bounty_amount MUST be "unknown"

RULE 1 — COMMAND vs NARRATIVE (MOST CRITICAL):
  IMPERATIVE (ACCEPT): A maintainer issues a command. (e.g. "/bounty $500")
  NARRATIVE (REJECT): A user discusses the idea. (e.g. "Can we add a bounty here?")
  If ONLY narrative mentions exist → set verification_status: "SUSPECTED".

RULE 2 — AUTHORIZATION: The /bounty command is only binding if posted by:
  a) A commenter tagged [OWNER], [MEMBER], or [COLLABORATOR].
  b) A recognized bounty bot confirming a dollar amount.
  If no authorization signal exists → verification_status: "SUSPECTED".

RULE 3 — SPAM/TROLL REJECTION:
  Reject if amount > $50,000, looks like spam, or command is in template text.
  bounty_amount MUST be "unknown" for any amount > $50,000.

CRITICAL — HALLUCINATION PREVENTION:
  For `bounty_amount`, output ONLY the specific, exact reward for the single task/issue.
  DO NOT output: ecosystem fund totals, grant program budgets, VC funding rounds,
  or aggregate pool sizes. Example: if README mentions "we have a $2M ecosystem fund",
  you MUST output "unknown" for bounty_amount — that is NOT a single-issue bounty.
  No single PR pays more than $50,000.

FOR ISSUE TARGETS:
  - entry_type: "issue"
  - issue_info MUST be an object with {number, title, body}
  - Extract number from the URL (e.g. https://github.com/owner/repo/issues/123 → number: 123)
  - title and body: extract from the issue content provided

FOR REPOSITORY/ECOSYSTEM TARGETS:
  - entry_type: "repo"
  - issue_info MUST be null
  - bounty_amount reflects per-contributor payout, NOT total ecosystem fund

IMPORTANT: Respond with ONLY the JSON object. No markdown fences, no prose.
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
        return SYSTEM_PROMPT, "\n".join(parts)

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

        return SYSTEM_PROMPT, "\n".join(parts)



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

        sys_prompt = SYSTEM_PROMPT
        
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
            "response_format": {"type": "json_object"},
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
                entry_type = str(item.get("entry_type", "issue")).strip()
                target = str(item.get("target", "")).strip()

                verification_raw = str(item.get("verification_status", "SUSPECTED")).strip().upper()
                if verification_raw not in ("VERIFIED", "UNVERIFIED", "SUSPECTED"):
                    verification_raw = "SUSPECTED"

                language = str(item.get("language", "unknown")).strip().lower()

                issue_info_raw = item.get("issue_info")
                if isinstance(issue_info_raw, dict):
                    issue_info_str = json.dumps(issue_info_raw)
                elif issue_info_raw is None:
                    issue_info_str = ""
                else:
                    issue_info_str = str(issue_info_raw)

                bounty_amount = str(item.get("bounty_amount", "unknown")).strip()
                reasoning = str(item.get("reasoning", "")).strip()

                verdicts.append(MiniMaxVerdict(
                    target_url=target,
                    entry_type=entry_type,
                    verification_status=verification_raw,
                    language=language,
                    issue_info=issue_info_str,
                    bounty_amount=bounty_amount,
                    reasoning=reasoning,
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

def _safe_fallback_verdict(reason: str, target_url: str = "") -> MiniMaxVerdict:
    """Fallback verdict for parse failures — SUSPECTED, no bounty."""
    return MiniMaxVerdict(
        target_url=target_url,
        entry_type="issue",
        verification_status="SUSPECTED",
        language="unknown",
        issue_info="",
        bounty_amount="unknown",
        reasoning=f"Parse failed: {reason}",
    )


def _hard_reject_verdict(reason: str, target_url: str = "") -> MiniMaxVerdict:
    """Hard reject verdict — SUSPECTED, no bounty. Used for API-level errors."""
    return MiniMaxVerdict(
        target_url=target_url,
        entry_type="issue",
        verification_status="SUSPECTED",
        language="unknown",
        issue_info="",
        bounty_amount="unknown",
        reasoning=f"Analysis failed: {reason}",
    )
