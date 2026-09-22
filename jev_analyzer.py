"""
Bounty Hunter Radar — TypeSafe: Jev Ecosystem Due Diligence Analyzer

Utilizes TypeSafe's specialized "System One" decision model (via OpenRouter Decisions API)
to perform fast, deterministic, calibrated evaluations of repositories for contributor bounties
and developer grants.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import re
import threading
import time
from typing import Any, Dict, List, Optional

import httpx

from models import (
    MacroTargetData,
    AIVerdict,
    ScanConfig,
)

logger = logging.getLogger("gitscan.jev")

OPENROUTER_DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
DEFAULT_JEV_MODEL = "~typesafe/jev-latest"
FALLBACK_JEV_MODEL = "typesafe/jev-1.13"


def _extract_evidence_url(text: str, platform: str) -> str:
    """Deterministically extracts concrete evidence URLs from the repository text."""
    platform_lower = platform.lower()

    patterns = {
        "algora": [
            r"https?://(?:console\.)?algora\.io/[^\s\)\"\'>]+",
        ],
        "polar": [
            r"https?://polar\.sh/[^\s\)\"\'>]+",
        ],
        "immunefi": [
            r"https?://immunefi\.com/bounty/[^\s\)\"\'>]+",
            r"https?://immunefi\.com/[^\s\)\"\'>]+",
        ],
        "hackerone": [
            r"https?://hackerone\.com/[^\s\)\"\'>]+",
        ],
        "bugcrowd": [
            r"https?://bugcrowd\.com/[^\s\)\"\'>]+",
        ],
        "opencollective": [
            r"https?://opencollective\.com/[^\s\)\"\'>]+",
        ],
        "gitcoin": [
            r"https?://[^\s\)\"\'>]*gitcoin[^\s\)\"\'>]*",
        ],
    }

    # First check platform-specific regex
    if platform_lower in patterns:
        for pat in patterns[platform_lower]:
            match = re.search(pat, text, re.IGNORECASE)
            if match:
                return match.group(0).rstrip(".,;")

    # Generic check across all known bounty/grant platforms
    all_patterns = [
        r"https?://(?:console\.)?algora\.io/[^\s\)\"\'>]+",
        r"https?://polar\.sh/[^\s\)\"\'>]+",
        r"https?://immunefi\.com/[^\s\)\"\'>]+",
        r"https?://hackerone\.com/[^\s\)\"\'>]+",
        r"https?://bugcrowd\.com/[^\s\)\"\'>]+",
        r"https?://opencollective\.com/[^\s\)\"\'>]+",
        r"https?://[^\s\)\"\'>]*gitcoin[^\s\)\"\'>]*",
    ]
    for pat in all_patterns:
        match = re.search(pat, text, re.IGNORECASE)
        if match:
            return match.group(0).rstrip(".,;")

    if "bounty.md" in text.lower():
        return "BOUNTY.md"
    if "security.md" in text.lower():
        return "SECURITY.md"

    return ""


def _build_target_state(target: MacroTargetData) -> str:
    """Builds the unstructured state context for Jev evaluation."""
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
        bounty_preview = "(BOUNTY.md not present)"

    security_preview = pruned["security_policy"]
    if not security_preview.strip():
        security_preview = "(SECURITY.md not present)"

    parts = [
        f"**Repository ID:** {target.ref_id}",
        f"## Ecosystem Repo: {target.repo_name_with_owner}",
        f"**URL:** {target.repo_url}",
        f"**Language:** {target.language or 'unknown'}",
        f"**Description:** {pruned['description']}",
        f"**FUNDING_YML_SIGNAL:** {funding_yml_signal}",
        f"**BOUNTY_MD_SIGNAL:** {bounty_md_signal}",
        f"**SECURITY_MD_SIGNAL:** {security_md_signal}",
        f"**Funding Platforms:** {target.repo_funding.repo_fund_status}",
        f"**PR Vitality:** {target.merge_rate:.0%} merge rate ({target.merged_prs} merged / {target.closed_prs} closed)",
        "### README",
        readme_preview,
        "### BOUNTY POLICY (BOUNTY.md)",
        bounty_preview,
        "### SECURITY POLICY (SECURITY.md)",
        security_preview,
    ]

    return "\n".join(parts)


def _get_decision_questions() -> Dict[str, Any]:
    """Defines the structured decision rubric conforming to OpenRouter Decisions API schema."""
    return {
        "has_active_bounty": {
            "type": "noul",
            "instructions": "Does this repository offer real financial bounties, paid pull requests, or developer grants for contributors or security researchers?",
            "criteria": {
                "true": "Explicit mentions of active cash bounties, Algora, Polar, Gitcoin, OpenCollective, Immunefi, HackerOne, or developer grant pools",
                "false": "No financial reward mentions, unpaid volunteer only, swag/points only, or dead/deprecated program",
            },
        },
        "payout_platform": {
            "type": "choice",
            "instructions": "What is the primary payout or bounty platform used?",
            "criteria": {
                "Algora": "Uses Algora bounty bot for automated PR rewards",
                "Polar": "Uses Polar.sh for developer rewards and issue pledges",
                "Gitcoin": "Active Gitcoin grants program",
                "OpenCollective": "OpenCollective contributor payouts and expense funding",
                "Immunefi": "Immunefi bug bounty program",
                "HackerOne": "HackerOne bug bounty program",
                "Bugcrowd": "Bugcrowd bounty program",
                "GitHub Sponsors": "Direct sponsorship payouts",
                "Direct/Grants": "Direct crypto or foundation developer grants",
                "None": "No bounty platform",
            },
        },
        "legitimacy_score": {
            "type": "score",
            "instructions": "Score the legitimacy and proof of payouts from 1 (unproven/scam) to 10 (fully verified with live platform or active maintainer payouts)",
            "criteria": [
                "1-3: No proof, inactive, or defunct program",
                "4-7: Likely program but lacks verified payout history or live link",
                "8-10: Fully verified live bounty program with concrete evidence URL and recent payouts",
            ],
        },
        "friendliness_score": {
            "type": "score",
            "instructions": "Score how welcoming and open the repository is to external contributors from 1 to 10",
            "criteria": [
                "1-3: Closed or hostile to external contributors",
                "4-7: Standard open source repo with normal PR reviews",
                "8-10: Highly welcoming with contribution guide, mentorship, and active PR merges",
            ],
        },
        "funding_tier": {
            "type": "choice",
            "instructions": "What is the approximate funding or bounty scale?",
            "criteria": {
                "Per-Issue": "Micro rewards $50-$500 per issue",
                "Medium Grants": "Grant awards between $1,000 and $10,000",
                "Large Pool": "Major pool over $10,000",
                "Security Bounty": "Security bug bounty tier",
                "Unknown": "Unknown or unspecified scale",
            },
        },
        "ai_policy": {
            "type": "choice",
            "instructions": "What is the policy regarding AI-assisted pull requests or contributions?",
            "criteria": {
                "Welcoming": "Explicitly permits AI-assisted contributions",
                "Strict": "Prohibits AI generated code",
                "Neutral": "No explicit policy",
            },
        },
        "suggested_rule": {
            "type": "choice",
            "instructions": "Select the primary technical security/quality scan rule category for this repository",
            "criteria": {
                "memory-safety": "Buffer overflow, use-after-free, memory leaks",
                "dependency-audit": "Outdated or vulnerable dependencies",
                "access-control": "Authentication and authorization bypass",
                "sql-injection": "SQL and query injections",
                "concurrency-leak": "Race conditions and concurrency bugs",
                "general-security": "General code quality and security vulnerabilities",
            },
        },
    }


class JevAnalyzerError(Exception):
    """Base exception for Jev analyzer failures."""
    pass


class JevAnalyzer:
    """
    TypeSafe: Jev Decision Analyzer via OpenRouter Decisions API.
    Provides sub-second, calibrated, typed decisions without text hallucination.
    """

    MAX_RETRIES = 4
    BASE_BACKOFF_S = 2.0
    MAX_BACKOFF_S = 60.0
    REQUEST_TIMEOUT_S = 45.0

    _last_api_call_time: float = 0.0
    _API_RATE_LIMIT_S: float = 0.5  # Jev can comfortably handle 2 requests/sec

    def __init__(self, config: ScanConfig) -> None:
        self._config = config
        self._api_key = config.openrouter_api_key
        self._model = getattr(config, "jev_model", DEFAULT_JEV_MODEL)
        self._lock = threading.Lock()

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/bounty-hunter",
            "X-Title": "Bounty Hunter Radar - JEV Decision Engine",
        }
        self._client = httpx.Client(
            headers=headers,
            timeout=httpx.Timeout(
                connect=10.0,
                read=self.REQUEST_TIMEOUT_S,
                write=10.0,
                pool=10.0,
            ),
            follow_redirects=True,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> JevAnalyzer:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def analyze_batch(self, targets: List[MacroTargetData]) -> List[AIVerdict]:
        """Analyze a batch of macro targets concurrently using Jev decisions."""
        if not targets:
            return []

        logger.info("⚡ [JEV] Starting high-speed decision audit for %d targets...", len(targets))
        verdicts: List[AIVerdict] = []
        errors: List[Exception] = []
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
                    logger.error("Jev decision thread failed for %s: %s", t.repo_url, exc)
                    errors.append(exc)
                    verdicts.append(self._fallback_verdict(t, str(exc)))

        # If all requests failed due to insufficient credits or auth, raise to trigger orchestrator failover
        if errors and len(errors) == len(targets):
            raise errors[0]

        logger.info("✅ [JEV] Audit complete. Collected %d calibrated verdicts.", len(verdicts))
        return verdicts

    def _analyze_single(self, target: MacroTargetData) -> AIVerdict:
        """Call TypeSafe Jev Decisions API for a single repository."""
        state_text = _build_target_state(target)
        questions = _get_decision_questions()

        payload = {
            "model": self._model,
            "state": state_text,
            "questions": questions,
        }

        attempt = 1
        last_exc: Optional[Exception] = None
        current_model = self._model

        while attempt <= self.MAX_RETRIES:
            # Enforce minimal spacing
            with self._lock:
                elapsed = time.time() - JevAnalyzer._last_api_call_time
                if elapsed < JevAnalyzer._API_RATE_LIMIT_S:
                    time.sleep(JevAnalyzer._API_RATE_LIMIT_S - elapsed)
                JevAnalyzer._last_api_call_time = time.time()

            try:
                payload["model"] = current_model
                resp = self._client.post(OPENROUTER_DECISIONS_URL, json=payload)

                # If alias fails, fall back to pinned version
                if resp.status_code == 404 and current_model != FALLBACK_JEV_MODEL:
                    logger.warning("Jev model %s 404, trying fallback %s...", current_model, FALLBACK_JEV_MODEL)
                    current_model = FALLBACK_JEV_MODEL
                    continue

                if resp.status_code == 402:
                    # Insufficient credits: fail immediately to allow orchestrator fallback
                    raise JevAnalyzerError("Insufficient OpenRouter credits (HTTP 402) for Jev")

                if resp.status_code == 429:
                    backoff = self._calculate_backoff(attempt)
                    logger.warning("Jev rate limited (429). Retrying in %.1fs...", backoff)
                    time.sleep(backoff)
                    attempt += 1
                    continue

                if resp.status_code in (500, 502, 503):
                    backoff = self._calculate_backoff(attempt)
                    logger.warning("Jev server error (%d). Retrying in %.1fs...", resp.status_code, backoff)
                    time.sleep(backoff)
                    attempt += 1
                    continue

                if resp.status_code != 200:
                    raise JevAnalyzerError(f"Jev API returned HTTP {resp.status_code}: {resp.text[:300]}")

                data = resp.json()
                return self._parse_jev_response(data, target, state_text)

            except httpx.TimeoutException as exc:
                last_exc = exc
                backoff = self._calculate_backoff(attempt)
                logger.warning("Jev timeout on %s. Retrying in %.1fs...", target.repo_name_with_owner, backoff)
                time.sleep(backoff)
                attempt += 1
            except JevAnalyzerError:
                raise
            except Exception as exc:
                last_exc = exc
                logger.error("Jev unexpected error: %s", exc)
                attempt += 1

        logger.error("All retries exhausted for %s: %s", target.repo_url, last_exc)
        return self._fallback_verdict(target, str(last_exc))

    def _build_questions(self) -> Dict[str, Any]:
        """Returns the structured decision rubric."""
        return _get_decision_questions()

    def _extract_evidence_url(self, text: str, platform: str = "") -> str:
        """Helper to extract concrete evidence URL."""
        return _extract_evidence_url(text, platform)

    def _parse_jev_response(self, arg1: Any, arg2: Any, state_text: str = "") -> AIVerdict:
        """
        Parses Jev's structured decisions response into an AIVerdict.
        Supports both (data, target, state_text) and (target, data) signatures,
        and parses both {'answers': {...}} and {'decisions': [...]} schemas.
        """
        if isinstance(arg1, MacroTargetData):
            target = arg1
            data = arg2
        else:
            data = arg1
            target = arg2

        answers: Dict[str, Any] = {}
        if isinstance(data, dict):
            if "answers" in data and isinstance(data["answers"], dict):
                answers = data["answers"]
            elif "decisions" in data and isinstance(data["decisions"], list):
                for item in data["decisions"]:
                    q = item.get("question")
                    res = item.get("result", {})
                    if q:
                        answers[q] = res
            else:
                answers = data

        # Question 1: has_active_bounty (noul)
        bounty_ans = answers.get("has_active_bounty", {})
        if isinstance(bounty_ans, dict):
            choice_str = str(bounty_ans.get("choice", "")).lower()
            confidence = float(bounty_ans.get("confidence", 0.0))
            true_prob = float(bounty_ans.get("true_prob", 0.0))
            is_bounty_verified = (
                (choice_str == "true" and confidence >= 0.70)
                or (true_prob >= 0.70)
            )
            bounty_confidence = max(confidence, true_prob)
        else:
            is_bounty_verified = bool(bounty_ans)
            bounty_confidence = 1.0 if is_bounty_verified else 0.0

        # Question 2: payout_platform / bounty_platform (choice)
        platform_ans = answers.get("payout_platform", answers.get("bounty_platform", {}))
        if isinstance(platform_ans, dict):
            payout_platform = str(platform_ans.get("choice", "None")).strip()
        else:
            payout_platform = str(platform_ans).strip()

        if payout_platform in ("None", "None / Unspecified") and is_bounty_verified:
            payout_platform = "Direct/Grants"
        elif payout_platform in ("None", "None / Unspecified"):
            is_bounty_verified = False

        # Question 3: legitimacy_score (score)
        legit_ans = answers.get("legitimacy_score", {})
        if isinstance(legit_ans, dict):
            val = legit_ans.get("score", legit_ans.get("choice", 1))
        else:
            val = legit_ans
        try:
            legitimacy_score = int(float(val))
            legitimacy_score = max(1, min(10, legitimacy_score))
        except (ValueError, TypeError):
            legitimacy_score = 1

        # Question 4: friendliness_score / developer_friendliness (score)
        friend_ans = answers.get("friendliness_score", answers.get("developer_friendliness", {}))
        if isinstance(friend_ans, dict):
            val = friend_ans.get("score", friend_ans.get("choice", 5))
        else:
            val = friend_ans
        try:
            friendliness_score = int(float(val))
            friendliness_score = max(1, min(10, friendliness_score))
        except (ValueError, TypeError):
            friendliness_score = 5

        # Question 5: funding_tier / funding_scale (choice)
        tier_ans = answers.get("funding_tier", answers.get("funding_scale", {}))
        if isinstance(tier_ans, dict):
            raw_scale = str(tier_ans.get("choice", "unknown")).lower()
        else:
            raw_scale = str(tier_ans).lower()

        if "medium" in raw_scale or "1,000" in raw_scale:
            funding_scale = "medium"
        elif "large" in raw_scale or "10,000" in raw_scale:
            funding_scale = "large"
        elif "per-issue" in raw_scale or "50" in raw_scale or "micro" in raw_scale:
            funding_scale = "micro"
        elif "security" in raw_scale:
            funding_scale = "security"
        else:
            funding_scale = "unknown"

        # Question 6: ai_policy (choice)
        ai_policy = str(answers.get("ai_policy", {}).get("choice", "Neutral")).strip()

        # Question 7: suggested_rule (choice)
        suggested_rule = str(answers.get("suggested_rule", {}).get("choice", "general-security")).strip()

        # Deterministic evidence URL extraction from state_text or target readme
        extract_source = state_text or target.readme or target.bounty_policy or ""
        evidence_url = _extract_evidence_url(extract_source, payout_platform)

        # Build status: strictly gate VERIFIED to high legitimacy and verified bounty
        if is_bounty_verified and legitimacy_score >= 6:
            verification_status = "VERIFIED"
        elif legitimacy_score >= 4 or is_bounty_verified:
            verification_status = "SUSPECTED"
        else:
            verification_status = "NONE"

        if verification_status == "VERIFIED":
            reasoning = (
                f"Verified {payout_platform} bounty program (Jev confidence: {bounty_confidence*100:.0f}%, "
                f"legitimacy: {legitimacy_score}/10) with {target.merged_prs} merged PRs ({target.merge_rate:.0%} vitality). "
                f"Proof: {evidence_url or 'Context document'}"
            )
            roi_summary = f"High ROI: {funding_scale} via {payout_platform}"
            priority_score = "High-Value Mission"
            diamond_target = (legitimacy_score >= 8 and friendliness_score >= 8 and bool(evidence_url))
        elif verification_status == "SUSPECTED":
            reasoning = (
                f"Suspected/Unconfirmed (Jev confidence: {bounty_confidence*100:.0f}%, legitimacy: {legitimacy_score}/10). "
                f"Merge vitality: {target.merge_rate:.0%} across {target.merged_prs} PRs."
            )
            roi_summary = "Low/Uncertain ROI"
            priority_score = "Standard Recon"
            diamond_target = False
        else:
            reasoning = "No verifiable bounty or developer grant program detected."
            roi_summary = "Zero ROI"
            priority_score = "Low Priority"
            diamond_target = False

        repo_summary = target.description or f"{target.repo_name_with_owner} open-source project"

        return AIVerdict(
            ref_id=target.ref_id,
            target_url=target.repo_url,
            entry_type="repo",
            verification_status=verification_status,
            language=target.language or "unknown",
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

    def _fallback_verdict(self, target: MacroTargetData, err_msg: str) -> AIVerdict:
        return AIVerdict(
            ref_id=target.ref_id,
            target_url=target.repo_url,
            entry_type="repo",
            verification_status="SUSPECTED",
            language=target.language or "unknown",
            funding_scale="unknown",
            payout_platform="unknown",
            evidence_url="",
            legitimacy_score=1,
            friendliness_score=5,
            roi_summary="Error",
            reasoning=f"Jev decision evaluation failed: {err_msg}",
            priority_score="Low Priority",
        )

    def _calculate_backoff(self, attempt: int) -> float:
        return round(min(self.BASE_BACKOFF_S * (2 ** (attempt - 1)), self.MAX_BACKOFF_S), 2)
