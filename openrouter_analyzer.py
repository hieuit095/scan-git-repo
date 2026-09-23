"""
Bounty Hunter Radar — OpenRouter AI Ecosystem Due Diligence Analyzer

Evaluates GitHub repositories using OpenRouter models to determine whether
they represent legitimate, active ecosystem funds, foundation grants, or
structured contributor payout programs. Includes automatic rotation across
free tier models.
"""

from __future__ import annotations

import json
import logging
import random
import time
import concurrent.futures
import threading
from typing import Any, Dict, List, Optional

import httpx

from prompts import SYSTEM_PROMPT
from models import (
    MacroTargetData,
    AIVerdict,
    ScanConfig,
    FREE_MODELS,
)

logger = logging.getLogger("gitscan.openrouter")

OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"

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

class OpenRouterAnalyzerError(Exception):
    """Base exception for OpenRouter analyzer errors."""
    pass


class OpenRouterNullChoicesError(OpenRouterAnalyzerError):
    """Raised when the API returns 200 OK but choices are null/empty."""
    pass


class OpenRouterAnalyzer:
    """OpenRouter API analyzer with automatic free tier model rotation."""

    MAX_RETRIES = 4
    BASE_BACKOFF_S = 3.0
    MAX_BACKOFF_S = 90.0
    REQUEST_TIMEOUT_S = 90.0

    _last_api_call_time: float = 0.0
    _API_RATE_LIMIT_S: float = 1.0
    _session_requests: int = 0

    def __init__(self, config: ScanConfig) -> None:
        self._config = config
        self._api_key = config.openrouter_api_key
        self._model_index = 0
        self._models = list(FREE_MODELS)
        self._lock = threading.Lock()
        
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/bounty-hunter",
            "X-Title": "Bounty Hunter Radar",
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

    def __enter__(self) -> OpenRouterAnalyzer:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    # ── Public API ────────────────────────────────────────────────────────

    def analyze_batch(self, targets: List[MacroTargetData]) -> List[AIVerdict]:
        """
        Analyze a batch of macro ecosystem targets concurrently using single-target micro-batching.
        """
        if not targets:
            return []

        logger.info("⚡ Starting concurrent analysis for %d targets (max concurrency: 5)...", len(targets))

        verdicts: List[AIVerdict] = []
        max_workers = min(5, len(targets))

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_target = {executor.submit(self._analyze_single, t): t for t in targets}
            for future in concurrent.futures.as_completed(future_to_target):
                t = future_to_target[future]
                try:
                    verdict = future.result()
                    if verdict:
                        verdicts.append(verdict)
                except Exception as exc:
                    logger.error("Thread execution failed for target %s: %s", t.repo_url, exc)
                    fallback = _hard_reject_verdict(f"Concurrency thread failure: {exc}")
                    fallback.target_url = t.repo_url
                    fallback.ref_id = t.ref_id
                    verdicts.append(fallback)

        logger.info("✅ Concurrency run complete. Collected %d verdicts.", len(verdicts))
        return verdicts

    def _analyze_single(self, target: MacroTargetData) -> AIVerdict:
        """Analyze a single target repository with isolated prompt and error boundary."""
        sys_prompt = SYSTEM_PROMPT
        user_prompt = _build_target_prompt(target)
        target_name = f"Single-Target-{target.repo_name_with_owner}"

        try:
            raw_content = self._call_openrouter(sys_prompt, user_prompt, target_name)
            verdict = self._parse_single_verdict(raw_content, target)
            return verdict
        except Exception as exc:
            logger.error("Failed single evaluation of %s: %s", target.repo_url, exc)
            fallback = _hard_reject_verdict(f"Single target evaluation failure: {exc}")
            fallback.target_url = target.repo_url
            fallback.ref_id = target.ref_id
            return fallback

    # ── API Call with Retry ───────────────────────────────────────────────

    def call_with_prompt(self, sys_prompt: str, user_prompt: str, target_name: str,
                         model: Optional[str] = None, max_tokens: Optional[int] = None,
                         allow_model_rotation: bool = True) -> str:
        """Phase 11: raw chat call for the semantic escalation layer.

        Phase 11.1 §14–§15: the semantic path always passes ONE explicit model and
        never rotates — a missing/unavailable explicit model fails immediately so a
        scan can never block for minutes in the rotating free fleet.
        """
        return self._call_openrouter(sys_prompt, user_prompt, target_name,
                                     model=model, max_tokens=max_tokens,
                                     allow_model_rotation=allow_model_rotation)

    def _call_openrouter(self, sys_prompt: str, user_prompt: str, target_name: str,
                         model: Optional[str] = None,
                         max_tokens: Optional[int] = None,
                         allow_model_rotation: bool = True) -> str:
        """
        Call the OpenRouter chat completions API with model rotation, retry and backoff.
        Returns the raw assistant message content string.

        Phase 11.1 §14–§15: when an explicit model is pinned (semantic path), the
        fleet is NOT rotated — a 429/402/404 on the configured model raises
        immediately instead of wandering through minutes of free-model retries.
        """
        logger.debug(
            "OpenRouter prompt for %s:\n%s\n%s",
            target_name,
            "=" * 40,
            user_prompt[:500] + "\n...[truncated]",
        )

        attempt = 1
        last_exception: Optional[Exception] = None
        models_tried_this_request = 0
        pinned = bool(model and str(model).strip())

        while attempt <= self.MAX_RETRIES:
            current_model = model or self._models[self._model_index]

            payload: Dict[str, Any] = {
                "model": current_model,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.1,
                "response_format": {"type": "json_object"}
            }
            if max_tokens:
                payload["max_tokens"] = max_tokens

            # Enforce minimum inter-call spacing in a thread-safe manner
            with self._lock:
                elapsed = time.time() - OpenRouterAnalyzer._last_api_call_time
                if elapsed < OpenRouterAnalyzer._API_RATE_LIMIT_S:
                    sleep_time = OpenRouterAnalyzer._API_RATE_LIMIT_S - elapsed
                    logger.debug("Rate limit guard: thread sleeping for %.2fs.", sleep_time)
                    time.sleep(sleep_time)
                OpenRouterAnalyzer._last_api_call_time = time.time()
                OpenRouterAnalyzer._session_requests += 1
                session_reqs = OpenRouterAnalyzer._session_requests

            if session_reqs >= 950:
                logger.warning("WARNING: OpenRouter session requests reached 950. Applying 60s throttle pause.")
                time.sleep(60.0)
                with self._lock:
                    OpenRouterAnalyzer._session_requests = 0

            try:
                response = self._client.post(
                    OPENROUTER_API_URL,
                    content=json.dumps(payload),
                )

                # Check for rate limit, free limit hit, or model retired/unavailable (404)
                if response.status_code in (429, 402, 404):
                    if pinned and not allow_model_rotation:
                        raise OpenRouterAnalyzerError(
                            f"Configured model {current_model} returned HTTP "
                            f"{response.status_code}: {response.text[:200]}")
                    models_tried_this_request += 1
                    next_model_index = (self._model_index + 1) % len(self._models)
                    next_model = self._models[next_model_index]
                    
                    logger.info(f"🔄 [ROTATION] Model {current_model} returned {response.status_code}. Rotating to {next_model}...")
                    
                    if models_tried_this_request >= len(self._models):
                        logger.warning("All models in the fleet exhausted. Waiting 60 seconds before resetting.")
                        time.sleep(60.0)
                        models_tried_this_request = 0
                    
                    self._model_index = next_model_index
                    continue

                if response.status_code in (500, 502, 503):
                    backoff = self._calculate_backoff(attempt)
                    logger.warning(
                        "OpenRouter HTTP %d (attempt %d/%d). Retrying in %.1fs.",
                        response.status_code, attempt, self.MAX_RETRIES, backoff,
                    )
                    time.sleep(backoff)
                    attempt += 1
                    continue

                if response.status_code != 200:
                    body_preview = response.text[:500]
                    raise OpenRouterAnalyzerError(
                        f"OpenRouter API returned HTTP {response.status_code}: {body_preview}"
                    )

                try:
                    body = response.json()
                except (json.JSONDecodeError, ValueError) as exc:
                    raise OpenRouterAnalyzerError(
                        f"Failed to decode JSON: {exc}. Raw (first 500 chars): {response.text[:500]}"
                    ) from exc

                choices = body.get("choices")
                if choices is None or not isinstance(choices, list) or len(choices) == 0:
                    raise OpenRouterNullChoicesError(
                        f"OpenRouter response has no 'choices' or is empty. Body: {json.dumps(body)[:500]}"
                    )

                message = choices[0].get("message", {})
                content = message.get("content", "")

                if not content or not content.strip():
                    raise OpenRouterAnalyzerError("OpenRouter returned empty content in response.")

                logger.debug("OpenRouter raw response (%d chars): %s", len(content), content[:300])
                return content

            except httpx.TimeoutException as exc:
                last_exception = exc
                backoff = self._calculate_backoff(attempt)
                logger.warning(
                    "OpenRouter timeout (attempt %d/%d): %s. Retrying in %.1fs.",
                    attempt, self.MAX_RETRIES, str(exc), backoff,
                )
                time.sleep(backoff)
                attempt += 1
                continue

            except httpx.ConnectError as exc:
                last_exception = exc
                backoff = self._calculate_backoff(attempt)
                logger.warning(
                    "OpenRouter connection error (attempt %d/%d): %s. Retrying in %.1fs.",
                    attempt, self.MAX_RETRIES, str(exc), backoff,
                )
                time.sleep(backoff)
                attempt += 1
                continue

            except OpenRouterAnalyzerError:
                raise

            except Exception as exc:
                last_exception = exc
                logger.error(
                    "Unexpected error calling OpenRouter (attempt %d/%d): %s: %s",
                    attempt, self.MAX_RETRIES, type(exc).__name__, str(exc),
                )
                if attempt < self.MAX_RETRIES:
                    backoff = self._calculate_backoff(attempt)
                    time.sleep(backoff)
                    attempt += 1
                    continue
                break

        raise OpenRouterAnalyzerError(
            f"All {self.MAX_RETRIES} OpenRouter retry attempts exhausted. Last error: {last_exception!r}"
        )

    # ── Response Parsing ──────────────────────────────────────────────────

    def _parse_single_verdict(self, raw_content: str, target: MacroTargetData) -> AIVerdict:
        """
        Parse and validate the single AI response into an AIVerdict.
        Expects a flat JSON object.
        """
        try:
            cleaned = raw_content.strip()

            if "```" in cleaned:
                lines = cleaned.split('\n')
                if lines[0].strip().startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].strip().startswith("```"):
                    lines = lines[:-1]
                cleaned = "\n".join(lines).strip()

            if not cleaned.startswith("{"):
                brace_start = cleaned.find("{")
                brace_end = cleaned.rfind("}")
                if brace_start != -1 and brace_end != -1 and brace_end > brace_start:
                    cleaned = cleaned[brace_start: brace_end + 1]

            logger.debug("Raw AI Response length: %d | Content: %s...", len(cleaned), cleaned[:500])
            try:
                item = json.loads(cleaned)
            except json.JSONDecodeError as exc:
                logger.warning("_parse_single: JSON decode failed: %s", exc)
                raise OpenRouterAnalyzerError("Single JSON Decode Error") from exc

            if not isinstance(item, dict):
                raise OpenRouterAnalyzerError("AI response is not a JSON object")

            ref_id = str(item.get("ref_id", "")).strip()
            if not ref_id or ref_id == "REF_XX" or ref_id.upper().startswith("REF_X"):
                ref_id = target.ref_id
            target_url = str(item.get("target", target.repo_url)).strip()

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

            priority_score = str(item.get("priority_score", "Standard Recon")).strip()
            ai_policy = str(item.get("ai_policy", "Neutral")).strip()
            diamond_target = bool(item.get("diamond_target", False))
            suggested_rule = str(item.get("suggested_rule", "")).strip()
            repo_summary = str(item.get("repo_summary", "")).strip()

            return AIVerdict(
                ref_id=ref_id,
                target_url=target_url,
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
            )

        except Exception as exc:
            logger.warning("_parse_single_verdict error: %s", exc)
            raise OpenRouterAnalyzerError(f"Parse error: {exc}") from exc

    # ── Retry / Backoff Helpers ───────────────────────────────────────────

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
