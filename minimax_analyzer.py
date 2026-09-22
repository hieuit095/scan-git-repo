"""
Bounty Hunter Radar — MiniMax AI Ecosystem Due Diligence Analyzer

Evaluates GitHub repositories using the MiniMax-M2.7 model to determine whether
they represent legitimate, active ecosystem funds, foundation grants, or
structured contributor payout programs.

Due Diligence Directives:
- Legitimacy Check: Look for concrete evidence of past payouts, active grant
  committees, or transparent funding mechanics in README/Funding data.
- Activity Correlation: Consider PR merge rate as a signal of active
  maintenance. A dead project with a grant promise is a scam.
- ROI Scoring: Assess "Return on Investment" — are the grants worth the
  complexity of the codebase?
"""

from __future__ import annotations

import json
import logging
import random
import time
from typing import Any, Dict, List, Optional

import httpx

from prompts import SYSTEM_PROMPT
from models import (
    MacroTargetData,
    AIVerdict,
    ScanConfig,
)

logger = logging.getLogger("gitscan.minimax")

MINIMAX_API_URL = "https://api.minimax.io/v1/chat/completions"
MINIMAX_MODEL = "MiniMax-M2.7"

# ── System Prompts ────────────────────────────────────────────────────────────


# ── Prompt Construction ───────────────────────────────────────────────────────

def _build_target_prompt(target: MacroTargetData) -> str:
    """Construct the AI prompt from a macro ecosystem target. Returns user_content"""
    funding_yml_signal = "PRESENT" if target.has_funding_yml else "MISSING"
    bounty_md_signal = "PRESENT" if target.has_bounty_md else "MISSING"
    security_md_signal = "PRESENT" if target.has_security_md else "MISSING"
    
    pruned = target.get_pruned_payload()
    readme_preview = pruned["readme"]
    if not readme_preview.strip():
        readme_preview = "(README not available or empty)"
    elif len(target.readme) > 4000:
        readme_preview += "\n[... truncated ...]"

    bounty_preview = pruned["bounty_policy"]
    if not bounty_preview.strip():
        bounty_preview = "(BOUNTY.md not available or empty)"

    security_preview = pruned["security_policy"]
    if not security_preview.strip():
        security_preview = "(SECURITY.md not available or empty)"

    parts = [
        f"**Repository ID:** {target.ref_id}",
        f"## Ecosystem Repo: {target.repo_name_with_owner}",
        f"**Description:** {pruned['description']}",
        f"**FUNDING_YML_SIGNAL:** {funding_yml_signal}",
        f"**BOUNTY_MD_SIGNAL:** {bounty_md_signal}",
        f"**SECURITY_MD_SIGNAL:** {security_md_signal}",
        f"**Funding Platforms:** {target.repo_funding.repo_fund_status}",
        f"**PR Merge Rate:** {target.merge_rate:.0%} ({target.merged_prs} merged / {target.closed_prs} closed)",
        "### README",
        readme_preview,
        "### BOUNTY POLICY (BOUNTY.md)",
        bounty_preview,
        "### SECURITY POLICY (SECURITY.md)",
        security_preview,
    ]

    return "\n".join(parts)


# ── Analyzer ─────────────────────────────────────────────────────────────────

class MiniMaxAnalyzerError(Exception):
    """Base exception for MiniMax analyzer errors."""
    pass


class MiniMaxNullChoicesError(MiniMaxAnalyzerError):
    """Raised when the API returns 200 OK but choices are null/empty."""
    pass


class MiniMaxAnalyzer:
    """MiniMax-M2.7 ecosystem due diligence analyzer with retry, backoff, and strict output parsing."""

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
        self._group_id = config.minimax_group_id
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "User-Agent": "BountyHunterRadar/1.0",
        }
        self._client = httpx.Client(
            headers=headers,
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

    def analyze_batch(self, targets: List[MacroTargetData]) -> List[AIVerdict]:
        """
        Analyze a batch of macro ecosystem targets using high-density prompts.
        """
        if not targets:
            return []

        results = self._analyze_batch_type(targets, current_depth=0)
        return results

    def _analyze_batch_type(self, targets: list, current_depth: int = 0) -> List[AIVerdict]:
        """Analyze a batch of MacroTargetData targets recursively."""
        if not targets:
            return []

        sys_prompt = SYSTEM_PROMPT

        user_content_parts = []
        for target in targets:
            prompt_part = _build_target_prompt(target)
            user_content_parts.append(f'<repository_id="{target.ref_id}">\n{prompt_part}\n</repository_id>')

        user_prompt = "\n\n".join(user_content_parts)
        batch_name = f"Batch-Ecosystem-Size-{len(targets)}"

        try:
            raw_content = self._call_minimax(sys_prompt, user_prompt, batch_name)
            verdicts = self._parse_batch_verdicts(raw_content)

            logger.info("Successfully analyzed %d ecosystem targets.", len(targets))
            return verdicts

        except (MiniMaxNullChoicesError, MiniMaxAnalyzerError, httpx.TimeoutException) as exc:
            err_str = str(exc)
            if any(x in err_str for x in ["401", "402", "429", "500", "502", "503"]):
                raise  # Bubble up to Orchestrator for failover

            if current_depth >= self._config.max_split_depth:
                logger.critical(
                    "MAX_SPLIT_DEPTH (%d) reached during batch processing! Failing %d targets.",
                    self._config.max_split_depth, len(targets)
                )
                fallbacks = []
                for t in targets:
                    fallback = _hard_reject_verdict(f"FAILED_ANALYSIS: Max split depth reached (error: {exc})")
                    fallback.target_url = t.repo_url
                    fallbacks.append(fallback)
                return fallbacks

            if len(targets) > 1:
                logger.warning(
                    "Batch failed (%s). Initiating Binary Split on %d targets (Depth: %d).",
                    exc, len(targets), current_depth + 1
                )
                mid = len(targets) // 2
                left = self._analyze_batch_type(targets[:mid], current_depth + 1)
                right = self._analyze_batch_type(targets[mid:], current_depth + 1)
                return left + right
            else:
                target_url = targets[0].repo_url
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
            "temperature": 0.1,
            "max_tokens": 32768,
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

            # ── Auth Debug Log (first/last 3 chars only — never print full key) ──
            auth_header_value = f"Bearer {self._api_key}"
            key_len = len(self._api_key)
            logger.debug(
                "[MiniMax API] Sending request | Key length: %d | Bearer prefix: '%.3s...' | Suffix: '...%s' | GroupId present: %s",
                key_len,
                auth_header_value,
                self._api_key[-3:] if self._api_key else "",
                str(self._group_id is not None),
            )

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

    def _parse_batch_verdicts(self, raw_content: str) -> List[AIVerdict]:
        """
        Parse and validate the MiniMax AI response into a list of AIVerdicts.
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
            logger.debug("Raw AI Response length: %d | Content: %s...", len(cleaned), cleaned[:500])
            try:
                parsed = json.loads(cleaned)
            except json.JSONDecodeError as exc:
                logger.warning("_parse_batch: JSON decode failed: %s", exc)
                raise MiniMaxAnalyzerError("Batch JSON Decode Error") from exc

            items_raw = []
            if isinstance(parsed, dict):
                if "results" in parsed and isinstance(parsed["results"], list):
                    items_raw = parsed["results"]
                else:
                    items_raw = [parsed]
            elif isinstance(parsed, list):
                items_raw = parsed
            else:
                logger.warning("_parse_batch: parsed JSON is neither dict nor list.")
                raise MiniMaxAnalyzerError("Invalid JSON structure")

            verdicts = []
            for item in items_raw:
                if not isinstance(item, dict):
                    continue
                try:
                    target = str(item.get("target", "")).strip()
                    ref_id = str(item.get("ref_id", "")).strip()

                    verification_raw = str(item.get("verification_status", "SUSPECTED")).strip().upper()
                    if verification_raw not in ("VERIFIED", "SUSPECTED"):
                        verification_raw = "SUSPECTED"

                    funding_scale = str(item.get("funding_scale", "unknown")).strip()
                    payout_platform = str(item.get("payout_platform", "unknown")).strip()
                    evidence_url = str(item.get("evidence_url", "")).strip()

                    legitimacy_raw = item.get("legitimacy_score", 0)
                    try:
                        legitimacy_score = int(legitimacy_raw)
                        legitimacy_score = max(0, min(10, legitimacy_score))
                    except (ValueError, TypeError):
                        legitimacy_score = 0

                    friendliness_raw = item.get("friendliness_score", 0)
                    try:
                        friendliness_score = int(friendliness_raw)
                        friendliness_score = max(0, min(10, friendliness_score))
                    except (ValueError, TypeError):
                        friendliness_score = 0

                    roi_summary = str(item.get("roi_summary", "")).strip()
                    reasoning = str(item.get("reasoning", "")).strip()

                    priority_score = str(item.get("priority_score", "")).strip()
                    ai_policy = str(item.get("ai_policy", "")).strip()
                    diamond_target = bool(item.get("diamond_target", False))
                    suggested_rule = str(item.get("suggested_rule", "")).strip()
                    repo_summary = str(item.get("repo_summary", "")).strip()

                    verdicts.append(AIVerdict(
                        ref_id=ref_id,
                        target_url=target,
                        entry_type="repo",
                        verification_status=verification_raw,
                        language="unknown",
                        funding_scale=funding_scale,
                        payout_platform=payout_platform,
                        evidence_url=evidence_url,
                        legitimacy_score=legitimacy_score,
                        friendliness_score=friendliness_score,
                        roi_summary=roi_summary,
                        reasoning=reasoning,
                        priority_score=priority_score,
                        ai_policy=ai_policy,
                        diamond_target=diamond_target,
                        suggested_rule=suggested_rule,
                        repo_summary=repo_summary,
                    ))
                except Exception as e:
                    logger.error(f"Skipping malformed item: {e}")
                    continue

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

def _hard_reject_verdict(reason: str, target_url: str = "") -> AIVerdict:
    """Hard reject verdict — SUSPECTED, no funding. Used for API-level errors."""
    return AIVerdict(
        target_url=target_url,
        entry_type="repo",
        verification_status="SUSPECTED",
        language="unknown",
        funding_scale="unknown",
        legitimacy_score=0,
        friendliness_score=0,
        roi_summary="",
        reasoning=f"Analysis failed: {reason}",
    )
