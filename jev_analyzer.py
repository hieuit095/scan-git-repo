"""
Bounty Hunter Radar — TypeSafe: Jev Ecosystem Due Diligence Analyzer

Utilizes TypeSafe's specialized "System One" decision model (via OpenRouter Decisions API)
to perform fast, deterministic, calibrated evaluations of repositories for contributor bounties
and developer grants using native typed Decisions API semantics.
"""

from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass, field
import json
import logging
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from models import (
    MacroTargetData,
    AIVerdict,
    ScanConfig,
    OpportunityType,
    EvidenceType,
    Evidence,
    EvidenceStrength,
    PAID_EVIDENCE_ALLOWLIST,
    Candidate,
    CandidateKind,
    VerificationResult,
    is_monetary_security_policy,
    classify_bounty_policy,
    is_open_developer_grant,
    verify_paid_evidence,
    is_paid_disqualifying_negative,
    EvidenceScope,
)

logger = logging.getLogger("gitscan.jev")

OPENROUTER_DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
DEFAULT_JEV_MODEL = "~typesafe/jev-latest"
FALLBACK_JEV_MODEL = "typesafe/jev-1.13"


# ── Native Decision Result Types ───────────────────────────────────────────────

@dataclass
class DecisionProbability:
    """
    Represents a native 'noul' probability result without premature boolean truncation.
    Distinguishes unknown/missing fields from explicit zero/negative answers (Task 2).
    """
    probability_yes: Optional[float] = None
    probability_no: Optional[float] = None
    is_present: bool = True

    def __post_init__(self) -> None:
        if self.probability_yes is not None:
            if self.probability_no is None:
                self.probability_no = round(max(0.0, 1.0 - self.probability_yes), 4)
        else:
            self.is_present = False
            self.probability_no = None

    @property
    def prob_yes(self) -> float:
        """Safe probability access (0.0 if not present)."""
        return self.probability_yes if (self.is_present and self.probability_yes is not None) else 0.0

    @property
    def is_likely(self) -> bool:
        """Threshold check: >= 0.60 probability of yes (and present)."""
        return self.is_present and (self.prob_yes >= 0.60)

    @property
    def is_high_confidence(self) -> bool:
        """High confidence threshold: >= 0.80 probability of yes (and present)."""
        return self.is_present and (self.prob_yes >= 0.80)


@dataclass
class ChoiceResult:
    """Represents a native 'choice' selection with associated confidence and probabilities."""
    selected: str
    confidence: float = 0.0
    probabilities: Dict[str, float] = field(default_factory=dict)
    is_present: bool = True


@dataclass
class ScoreResult:
    """Represents an ordered categorical or numeric score from native 'score' evaluation."""
    score_value: float
    category_label: str
    legend: Dict[str, str] = field(default_factory=dict)
    probabilities: Dict[str, float] = field(default_factory=dict)
    confidence: float = 0.0
    is_present: bool = True


@dataclass
class JevSignals:
    """
    Strongly-typed semantic signals output by the TypeSafe Jev Decision Engine.
    Jev outputs these atomic signals; deterministic Python policy makes the final verification decisions.
    """
    financial_reward_signal: DecisionProbability
    program_active: DecisionProbability
    externally_claimable: DecisionProbability
    external_contributors_allowed: DecisionProbability
    security_reward: DecisionProbability
    contributor_reward: DecisionProbability
    project_funding_only: DecisionProbability
    reward_non_monetary: DecisionProbability
    program_discontinued: DecisionProbability
    ai_contribution_policy: ChoiceResult
    evidence_strength: ScoreResult
    maintainer_friendliness: ScoreResult
    payout_platform: ChoiceResult
    funding_tier: ChoiceResult
    raw_answers: Dict[str, Any] = field(default_factory=dict)
    is_malformed: bool = False
    error_message: str = ""

    @property
    def critical_signals_present(self) -> bool:
        """
        Validates presence of all critical signals required for deterministic verification (Task 3).
        Missing critical signals require SUSPECTED / deep review (fail-closed).
        """
        if self.is_malformed:
            return False
        if not self.financial_reward_signal.is_present:
            return False
        if not self.program_active.is_present:
            return False
        if not self.externally_claimable.is_present:
            return False
        if not (self.contributor_reward.is_present or self.security_reward.is_present):
            return False
        if not self.project_funding_only.is_present:
            return False
        if not self.reward_non_monetary.is_present:
            return False
        if not self.program_discontinued.is_present:
            return False
        if not self.evidence_strength.is_present:
            return False
        return True


# ── Parsers for Native Jev Decisions Types ──────────────────────────────────────

def parse_noul(data: Any) -> DecisionProbability:
    """
    Safely parses native OpenRouter Decisions 'noul' response.
    Expected native format: {"type": "noul", "noul": 0.85}
    Also supports legacy/fallback variations: {"true_prob": 0.85} or boolean.
    Missing or malformed data yields is_present=False (Task 2).
    """
    if data is None:
        return DecisionProbability(probability_yes=None, is_present=False)

    if isinstance(data, dict):
        if not data:
            return DecisionProbability(probability_yes=None, is_present=False)
        # Native OpenRouter Jev format: {"type": "noul", "noul": 0.85}
        if "noul" in data and data["noul"] is not None:
            try:
                p_yes = float(data["noul"])
                return DecisionProbability(probability_yes=p_yes, is_present=True)
            except (ValueError, TypeError):
                pass
        if "true_prob" in data and data["true_prob"] is not None:
            try:
                p_yes = float(data["true_prob"])
                p_no = float(data.get("false_prob", 1.0 - p_yes))
                return DecisionProbability(probability_yes=p_yes, probability_no=p_no, is_present=True)
            except (ValueError, TypeError):
                pass
        # If choice == "true" / "false"
        if "choice" in data and data["choice"] is not None:
            choice_val = str(data.get("choice", "")).lower()
            conf = float(data.get("confidence", 0.5))
            if choice_val == "true":
                return DecisionProbability(probability_yes=conf, is_present=True)
            elif choice_val == "false":
                return DecisionProbability(probability_yes=1.0 - conf, is_present=True)
        return DecisionProbability(probability_yes=None, is_present=False)
    elif isinstance(data, (int, float)):
        p_yes = max(0.0, min(1.0, float(data)))
        return DecisionProbability(probability_yes=p_yes, is_present=True)
    elif isinstance(data, bool):
        return DecisionProbability(probability_yes=1.0 if data else 0.0, is_present=True)

    # Malformed or missing: fail closed (probability None, is_present=False)
    return DecisionProbability(probability_yes=None, is_present=False)


def parse_choice(data: Any, default_choice: str = "None") -> ChoiceResult:
    """
    Safely parses native OpenRouter Decisions 'choice' response.
    Expected native format: {"type": "choice", "choice": "Polar", "confidence": 1.0, "probabilities": {...}}
    """
    if data is None:
        return ChoiceResult(selected=default_choice, confidence=0.0, is_present=False)

    if isinstance(data, dict):
        if not data:
            return ChoiceResult(selected=default_choice, confidence=0.0, is_present=False)
        selected = str(data.get("choice", data.get("selected", default_choice))).strip()
        conf = 0.0
        try:
            conf = float(data.get("confidence", 0.0))
        except (ValueError, TypeError):
            pass
        probs = {}
        raw_probs = data.get("probabilities")
        if isinstance(raw_probs, dict):
            for k, v in raw_probs.items():
                try:
                    probs[str(k)] = float(v)
                except (ValueError, TypeError):
                    pass
        return ChoiceResult(selected=selected, confidence=conf, probabilities=probs, is_present=True)
    elif isinstance(data, str):
        return ChoiceResult(selected=data.strip(), confidence=1.0, is_present=True)

    return ChoiceResult(selected=default_choice, confidence=0.0, is_present=False)


def parse_score(data: Any, default_label: str = "Unknown") -> ScoreResult:
    """
    Safely parses native OpenRouter Decisions 'score' response.
    Expected native format: {"type": "score", "score": 1.78, "legend": {"0": "None", "1": "Weak", ...}, "confidence": 0.5}
    """
    if data is None:
        return ScoreResult(score_value=0.0, category_label=default_label, is_present=False)

    if isinstance(data, dict):
        if not data:
            return ScoreResult(score_value=0.0, category_label=default_label, is_present=False)
        score_val = 0.0
        raw_score = data.get("score")
        if raw_score is not None:
            try:
                score_val = float(raw_score)
            except (ValueError, TypeError):
                pass

        legend: Dict[str, str] = {}
        raw_legend = data.get("legend")
        if isinstance(raw_legend, dict):
            legend = {str(k): str(v) for k, v in raw_legend.items()}

        probs: Dict[str, float] = {}
        raw_probs = data.get("probabilities")
        if isinstance(raw_probs, dict):
            for k, v in raw_probs.items():
                try:
                    probs[str(k)] = float(v)
                except (ValueError, TypeError):
                    pass

        conf = 0.0
        try:
            conf = float(data.get("confidence", 0.0))
        except (ValueError, TypeError):
            pass

        # Resolve category label from legend index
        rounded_idx = str(round(score_val))
        cat_label = legend.get(rounded_idx, default_label)

        return ScoreResult(
            score_value=score_val,
            category_label=cat_label,
            legend=legend,
            probabilities=probs,
            confidence=conf,
            is_present=True,
        )
    elif isinstance(data, (int, float)):
        val = float(data)
        return ScoreResult(score_value=val, category_label=str(val), is_present=True)

    return ScoreResult(score_value=0.0, category_label=default_label, is_present=False)


def parse_jev_signals(data: Dict[str, Any]) -> JevSignals:
    """
    Extracts all 14 atomic signals from an OpenRouter Decisions API response dictionary.
    Handles schema normalizations and fails closed gracefully on malformed responses.
    Strictly forbids cross-signal semantic substitution (Task 2 & 3).
    """
    if not isinstance(data, dict):
        return JevSignals(
            financial_reward_signal=parse_noul(None),
            program_active=parse_noul(None),
            externally_claimable=parse_noul(None),
            external_contributors_allowed=parse_noul(None),
            security_reward=parse_noul(None),
            contributor_reward=parse_noul(None),
            project_funding_only=parse_noul(None),
            reward_non_monetary=parse_noul(None),
            program_discontinued=parse_noul(None),
            ai_contribution_policy=parse_choice(None, "Neutral"),
            evidence_strength=parse_score(None, "None"),
            maintainer_friendliness=parse_score(None, "Reserved"),
            payout_platform=parse_choice(None, "None"),
            funding_tier=parse_choice(None, "Unknown"),
            is_malformed=True,
            error_message="Root response is not a dictionary",
        )

    # Extract answers dictionary (either under 'answers' key or at root)
    answers = data.get("answers", data)
    if not isinstance(answers, dict):
        answers = {}

    # Check for empty answers
    if not answers:
        return JevSignals(
            financial_reward_signal=parse_noul(None),
            program_active=parse_noul(None),
            externally_claimable=parse_noul(None),
            external_contributors_allowed=parse_noul(None),
            security_reward=parse_noul(None),
            contributor_reward=parse_noul(None),
            project_funding_only=parse_noul(None),
            reward_non_monetary=parse_noul(None),
            program_discontinued=parse_noul(None),
            ai_contribution_policy=parse_choice(None, "Neutral"),
            evidence_strength=parse_score(None, "None"),
            maintainer_friendliness=parse_score(None, "Reserved"),
            payout_platform=parse_choice(None, "None"),
            funding_tier=parse_choice(None, "Unknown"),
            raw_answers={},
            is_malformed=True,
            error_message="Decisions response missing answers object",
        )

    # Parse each atomic decision strictly without cross-field substitution (Task 2)
    # 1. financial_reward_signal (also fallback to legacy has_active_bounty key if present)
    fin_data = answers.get("financial_reward_signal")
    if fin_data is None:
        fin_data = answers.get("has_active_bounty")
    fin_prob = parse_noul(fin_data)

    # 2. program_active (MUST NOT inherit fin_data!)
    act_data = answers.get("program_active")
    act_prob = parse_noul(act_data)

    # 3. externally_claimable (MUST NOT inherit fin_data!)
    claim_data = answers.get("externally_claimable")
    claim_prob = parse_noul(claim_data)

    # 4. external_contributors_allowed (MUST NOT default to True!)
    ext_data = answers.get("external_contributors_allowed")
    ext_prob = parse_noul(ext_data)

    # 5. security_reward (MUST NOT default to 0.0 without is_present check!)
    sec_data = answers.get("security_reward")
    sec_prob = parse_noul(sec_data)

    # 6. contributor_reward (MUST NOT inherit fin_data!)
    con_data = answers.get("contributor_reward")
    con_prob = parse_noul(con_data)

    # 7. project_funding_only
    fund_only_data = answers.get("project_funding_only")
    fund_only_prob = parse_noul(fund_only_data)

    # 8. reward_non_monetary
    non_mon_data = answers.get("reward_non_monetary")
    non_mon_prob = parse_noul(non_mon_data)

    # 9. program_discontinued
    disc_data = answers.get("program_discontinued")
    disc_prob = parse_noul(disc_data)

    # 10. ai_contribution_policy (non-critical, neutral default)
    ai_policy = parse_choice(answers.get("ai_policy", answers.get("ai_contribution_policy")), "Neutral")

    # 11. evidence_strength (ordered score: None=0, Weak=1, Moderate=2, Strong=3)
    ev_score = parse_score(answers.get("evidence_strength", answers.get("legitimacy_score")), "None")

    # 12. maintainer_friendliness (ordered score: Hostile=0, Reserved=1, Welcoming=2, Exemplary=3)
    friend_score = parse_score(answers.get("maintainer_friendliness", answers.get("friendliness_score")), "Reserved")

    # 13. payout_platform
    platform = parse_choice(answers.get("payout_platform", answers.get("bounty_platform")), "None")

    # 14. funding_tier
    tier = parse_choice(answers.get("funding_tier", answers.get("funding_scale")), "Unknown")

    return JevSignals(
        financial_reward_signal=fin_prob,
        program_active=act_prob,
        externally_claimable=claim_prob,
        external_contributors_allowed=ext_prob,
        security_reward=sec_prob,
        contributor_reward=con_prob,
        project_funding_only=fund_only_prob,
        reward_non_monetary=non_mon_prob,
        program_discontinued=disc_prob,
        ai_contribution_policy=ai_policy,
        evidence_strength=ev_score,
        maintainer_friendliness=friend_score,
        payout_platform=platform,
        funding_tier=tier,
        raw_answers=answers,
        is_malformed=False,
    )


# ── Deterministic Policy Engine (Python Code Owns Decisions) ─────────────────────

def evaluate_signals_to_verdict(
    target: MacroTargetData,
    signals: JevSignals,
    state_text: str = "",
) -> AIVerdict:
    """
    Deterministic Python policy that owns final classification, scoring, and verification.
    Jev outputs semantic typed signals; Python code decides:
    - thresholds
    - final opportunity type
    - final score
    - verification state
    - eligibility
    """
    ref_id = target.ref_id or "REF_000"
    repo_url = target.repo_url or ""
    language = target.language or "unknown"
    repo_summary = target.description or f"{target.repo_name_with_owner} open-source project"

    # Extract deterministic evidence URL from target documents
    extract_source = state_text or target.readme or target.bounty_policy or ""
    evidence_url = _extract_evidence_url(extract_source, signals.payout_platform.selected)

    # ── 1. Fail-Closed Condition Checks ──────────────────────────────────────────
    if signals.is_malformed or not signals.critical_signals_present:
        missing_reasons = []
        if signals.is_malformed:
            missing_reasons.append(signals.error_message or "malformed payload")
        if not signals.financial_reward_signal.is_present:
            missing_reasons.append("missing financial_reward_signal")
        if not signals.program_active.is_present:
            missing_reasons.append("missing program_active")
        if not signals.externally_claimable.is_present:
            missing_reasons.append("missing externally_claimable")
        if not (signals.contributor_reward.is_present or signals.security_reward.is_present):
            missing_reasons.append("missing contributor_reward and security_reward")
        if not signals.project_funding_only.is_present:
            missing_reasons.append("missing project_funding_only")
        if not signals.reward_non_monetary.is_present:
            missing_reasons.append("missing reward_non_monetary")
        if not signals.program_discontinued.is_present:
            missing_reasons.append("missing program_discontinued")
        if not signals.evidence_strength.is_present:
            missing_reasons.append("missing evidence_strength")

        reason_str = ", ".join(missing_reasons)
        return AIVerdict(
            ref_id=ref_id,
            target_url=repo_url,
            entry_type="repo",
            verification_status="SUSPECTED",
            language=language,
            funding_scale="unknown",
            payout_platform="unknown",
            evidence_url="",
            legitimacy_score=1,
            friendliness_score=5,
            roi_summary="Fail-Closed: Missing critical Jev signals",
            reasoning=f"Fail-closed: Missing critical signals ({reason_str}). Preserved for deep analysis.",
            priority_score="Standard Recon",
            repo_summary=repo_summary,
            opportunity_types=[],
            evidences=[
                Evidence(
                    evidence_type=EvidenceType.NEGATIVE_POLICY.value,
                    scope=EvidenceScope.PAID_REPO,
                    source_kind="api_response",
                    extracted_claim=f"Incomplete Jev response: {reason_str}",
                    confidence=1.0,
                    evidence_strength=EvidenceStrength.NONE,
                    supports_paid_claim=False,
                )
            ],
            requires_deep_review=True,
        )

    # Hard Disqualification 1: Discontinued / Dead program (prob >= 0.60)
    if signals.program_discontinued.prob_yes >= 0.60:
        return AIVerdict(
            ref_id=ref_id,
            target_url=repo_url,
            entry_type="repo",
            verification_status="NONE",
            language=language,
            funding_scale="discontinued",
            payout_platform=signals.payout_platform.selected,
            evidence_url="",
            legitimacy_score=1,
            friendliness_score=4,
            roi_summary="Zero ROI: Discontinued program",
            reasoning=f"Discontinued: Reward program explicitly identified as retired/ended (prob: {signals.program_discontinued.prob_yes:.0%}).",
            priority_score="Low Priority",
            repo_summary=repo_summary,
            opportunity_types=[OpportunityType.PROJECT_FUNDING] if target.repo_funding.is_funded else [],
            evidences=[
                Evidence(
                    evidence_type=EvidenceType.NEGATIVE_POLICY.value,
                    scope=EvidenceScope.PAID_REPO,
                    source_kind="readme",
                    extracted_claim="Reward program explicitly identified as retired or ended.",
                    confidence=signals.program_discontinued.prob_yes,
                    evidence_strength=EvidenceStrength.FIRST_PARTY,
                    supports_paid_claim=False,
                )
            ],
            requires_deep_review=False,
        )

    # Hard Disqualification 2: Non-monetary rewards only (swag/stickers)
    if signals.reward_non_monetary.prob_yes >= 0.70 and signals.financial_reward_signal.prob_yes < 0.50:
        opp_types = [OpportunityType.FRIENDLY_ONLY] if signals.maintainer_friendliness.score_value >= 2.0 else []
        return AIVerdict(
            ref_id=ref_id,
            target_url=repo_url,
            entry_type="repo",
            verification_status="NONE",
            language=language,
            funding_scale="swag-only",
            payout_platform="None",
            evidence_url="",
            legitimacy_score=1,
            friendliness_score=6,
            roi_summary="Zero ROI: Non-monetary swag/stickers only",
            reasoning="Non-monetary: Project rewards are strictly swag, merchandise, or community recognition.",
            priority_score="Low Priority",
            repo_summary=repo_summary,
            opportunity_types=opp_types,
            evidences=[
                Evidence(
                    evidence_type=EvidenceType.NEGATIVE_POLICY.value,
                    scope=EvidenceScope.PAID_REPO,
                    source_kind="readme",
                    extracted_claim="Non-monetary swag or merchandise rewards only.",
                    confidence=signals.reward_non_monetary.prob_yes,
                    evidence_strength=EvidenceStrength.FIRST_PARTY,
                    supports_paid_claim=False,
                )
            ],
            requires_deep_review=False,
        )

    # Hard Disqualification 3: Project funding/donations only (no contributor payouts)
    if signals.project_funding_only.prob_yes >= 0.75 and signals.contributor_reward.prob_yes < 0.35 and signals.security_reward.prob_yes < 0.35:
        return AIVerdict(
            ref_id=ref_id,
            target_url=repo_url,
            entry_type="repo",
            verification_status="NONE",
            language=language,
            funding_scale="maintainer-donation-only",
            payout_platform="None",
            evidence_url="",
            legitimacy_score=1,
            friendliness_score=6,
            roi_summary="Zero ROI: Donations to maintainer only",
            reasoning="Project donation only: Sponsorship links exist to fund core maintainers; no payouts offered to external contributors.",
            priority_score="Low Priority",
            repo_summary=repo_summary,
            opportunity_types=[OpportunityType.PROJECT_FUNDING],
            evidences=[
                Evidence(
                    evidence_type=EvidenceType.FUNDING_ONLY.value,
                    source_kind="funding_yml",
                    extracted_claim="Project donation only: Sponsorship links exist to fund core maintainers; no payouts offered to external contributors.",
                    confidence=signals.project_funding_only.prob_yes,
                    evidence_strength=EvidenceStrength.FIRST_PARTY,
                    supports_paid_claim=False,
                )
            ],
            requires_deep_review=False,
        )

    # Hard Disqualification 4: External PRs strictly prohibited
    if signals.external_contributors_allowed.is_present and signals.external_contributors_allowed.prob_yes < 0.20:
        return AIVerdict(
            ref_id=ref_id,
            target_url=repo_url,
            entry_type="repo",
            verification_status="NONE",
            language=language,
            funding_scale="closed-prs",
            payout_platform="None",
            evidence_url="",
            legitimacy_score=1,
            friendliness_score=1,
            roi_summary="Zero ROI: Closed to external PRs",
            reasoning="Closed project: External pull requests are explicitly not accepted or allowed.",
            priority_score="Low Priority",
            repo_summary=repo_summary,
            opportunity_types=[],
            evidences=[
                Evidence(
                    evidence_type=EvidenceType.NEGATIVE_POLICY.value,
                    scope=EvidenceScope.PAID_REPO,
                    source_kind="contributing_guide",
                    extracted_claim="External pull requests are explicitly not accepted or allowed.",
                    confidence=1.0 - signals.external_contributors_allowed.prob_yes,
                    evidence_strength=EvidenceStrength.FIRST_PARTY,
                    supports_paid_claim=False,
                )
            ],
            requires_deep_review=False,
        )

    # Hard Disqualification 5: Reward exists but is internal/employee only
    if signals.financial_reward_signal.prob_yes >= 0.50 and signals.externally_claimable.is_present and signals.externally_claimable.prob_yes < 0.20:
        return AIVerdict(
            ref_id=ref_id,
            target_url=repo_url,
            entry_type="repo",
            verification_status="NONE",
            language=language,
            funding_scale="internal-only",
            payout_platform="None",
            evidence_url="",
            legitimacy_score=1,
            friendliness_score=signals.maintainer_friendliness.score_value * 3 or 5,
            roi_summary="Zero ROI: Internal core team only",
            reasoning="Internal payouts only: Bounties/rewards cannot be claimed by external community contributors.",
            priority_score="Low Priority",
            repo_summary=repo_summary,
            opportunity_types=[],
            evidences=[
                Evidence(
                    evidence_type=EvidenceType.NEGATIVE_POLICY.value,
                    scope=EvidenceScope.PAID_REPO,
                    source_kind="policy",
                    extracted_claim="Bounties/rewards are internal and cannot be claimed by external community contributors.",
                    confidence=1.0 - signals.externally_claimable.prob_yes,
                    evidence_strength=EvidenceStrength.FIRST_PARTY,
                    supports_paid_claim=False,
                )
            ],
            requires_deep_review=False,
        )

    # ── 2. Deterministic Score Calculation ───────────────────────────────────────
    # A. Legitimacy Score (1-10 formula):
    legit_calc = 1

    # Evidence strength signal (None=0, Weak=1, Moderate=2, Strong=3)
    ev_val = signals.evidence_strength.score_value
    if ev_val >= 2.5:
        legit_calc += 4  # Strong verified evidence
    elif ev_val >= 1.5:
        legit_calc += 2  # Moderate evidence
    elif ev_val >= 0.5:
        legit_calc += 1  # Weak evidence

    # Financial reward probability
    p_fin = signals.financial_reward_signal.prob_yes
    if p_fin >= 0.85:
        legit_calc += 2
    elif p_fin >= 0.65:
        legit_calc += 1

    # Active program probability
    if signals.program_active.prob_yes >= 0.70:
        legit_calc += 1

    # Payout platform specificity (not "None")
    payout_platform = signals.payout_platform.selected
    if payout_platform not in ("None", "None / Unspecified", "unknown"):
        legit_calc += 1

    # Concrete anchor URL bonus
    if evidence_url:
        legit_calc += 1

    # Vitality penalty/bonus
    if target.merge_rate >= 0.40 and target.merged_prs >= 20:
        legit_calc += 1
    elif target.merge_rate < 0.15:
        legit_calc = max(1, legit_calc - 2)

    legitimacy_score = max(1, min(10, legit_calc))

    # B. Friendliness Score (1-10 formula):
    # Map maintainer friendliness score (0=Hostile, 1=Reserved, 2=Welcoming, 3=Exemplary)
    friend_val = signals.maintainer_friendliness.score_value
    if friend_val >= 2.5:
        friend_base = 10
    elif friend_val >= 1.5:
        friend_base = 8
    elif friend_val >= 0.5:
        friend_base = 5
    else:
        friend_base = 2

    # AI Policy adjustments
    ai_policy = signals.ai_contribution_policy.selected
    if ai_policy == "Welcoming":
        friend_base = min(10, friend_base + 1)
    elif ai_policy == "Strict":
        friend_base = max(1, friend_base - 2)

    friendliness_score = max(1, min(10, friend_base))

    # ── 3. Structured Evidence & Opportunity Type Aggregation ─────────────────────
    evidences: List[Evidence] = []
    opportunity_types: List[OpportunityType] = []

    # Concrete anchor evidence (Supporting signal: PLATFORM_LINK is not standalone proof, Task 5 & 6)
    if evidence_url:
        evidences.append(
            Evidence(
                evidence_type=EvidenceType.PLATFORM_LINK.value,
                source_url=evidence_url,
                source_kind="readme",
                extracted_claim=f"Direct link to payout platform ({payout_platform}): {evidence_url}",
                confidence=0.85,
                evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
                supports_paid_claim=False,
            )
        )

    if target.has_bounty_md and target.bounty_policy:
        ev_type, sup_paid, conf, expl = classify_bounty_policy(target.bounty_policy)
        evidences.append(
            Evidence(
                evidence_type=ev_type,
                source_kind="bounty_md",
                extracted_claim=target.bounty_policy[:300],
                confidence=conf,
                evidence_strength=EvidenceStrength.FIRST_PARTY,
                supports_paid_claim=sup_paid,
            )
        )
        if sup_paid and OpportunityType.CONTRIBUTOR_BOUNTY not in opportunity_types:
            opportunity_types.append(OpportunityType.CONTRIBUTOR_BOUNTY)

    # Task 7: SECURITY.md distinction: Monetary policy vs generic unpaid disclosure
    if target.has_security_md:
        if is_monetary_security_policy(target.security_policy):
            evidences.append(
                Evidence(
                    evidence_type=EvidenceType.SECURITY_BOUNTY_POLICY.value,
                    source_kind="security_md",
                    extracted_claim=target.security_policy[:300],
                    confidence=0.90,
                    evidence_strength=EvidenceStrength.FIRST_PARTY,
                    supports_paid_claim=True,
                )
            )
            if OpportunityType.SECURITY_BOUNTY not in opportunity_types:
                opportunity_types.append(OpportunityType.SECURITY_BOUNTY)
        else:
            evidences.append(
                Evidence(
                    evidence_type=EvidenceType.SECURITY_POLICY_PRESENT.value,
                    source_kind="security_md",
                    extracted_claim="Repository defines standard security disclosure policy (no explicit monetary payout).",
                    confidence=0.85,
                    evidence_strength=EvidenceStrength.FIRST_PARTY,
                    supports_paid_claim=False,
                )
            )

    if target.merged_prs >= 15 and target.merge_rate >= 0.35:
        evidences.append(
            Evidence(
                evidence_type=EvidenceType.CONTRIBUTOR_ACTIVITY.value,
                source_kind="pr_metrics",
                extracted_claim=f"{target.merged_prs} merged PRs ({target.merge_rate:.0%} merge rate)",
                confidence=0.85,
                evidence_strength=EvidenceStrength.WEAK,
                supports_paid_claim=False,
            )
        )

    # Repository funding links
    if target.has_funding_yml or target.repo_funding.is_funded:
        has_contrib_link = False
        for link in target.repo_funding.funding_links:
            p_lower = link.platform.lower()
            if "gitcoin" in p_lower:
                combined_text = f"{target.description} {target.readme}"
                if is_open_developer_grant(combined_text):
                    evidences.append(
                        Evidence(
                            evidence_type=EvidenceType.GRANT_PROGRAM.value,
                            source_url=link.url,
                            source_kind="funding_links",
                            extracted_claim=f"Open developer grant platform: {link.platform}",
                            confidence=0.85,
                            evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
                            supports_paid_claim=True,
                        )
                    )
                    if OpportunityType.DEVELOPER_GRANT not in opportunity_types:
                        opportunity_types.append(OpportunityType.DEVELOPER_GRANT)
                else:
                    evidences.append(
                        Evidence(
                            evidence_type=EvidenceType.FUNDING_ONLY.value,
                            source_url=link.url,
                            source_kind="funding_links",
                            extracted_claim=f"Project sponsorship/grant recipient: {link.platform}",
                            confidence=0.85,
                            evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
                            supports_paid_claim=False,
                        )
                    )
                    if OpportunityType.PROJECT_FUNDING not in opportunity_types:
                        opportunity_types.append(OpportunityType.PROJECT_FUNDING)
            elif any(cp in p_lower for cp in ["algora", "polar", "opire"]):
                has_contrib_link = True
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
                evidences.append(
                    Evidence(
                        evidence_type=EvidenceType.FUNDING_ONLY.value,
                        source_url=link.url,
                        source_kind="funding_links",
                        extracted_claim=f"Project sponsorship link: {link.platform}",
                        confidence=0.80,
                        evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
                        supports_paid_claim=False,
                    )
                )
                if OpportunityType.PROJECT_FUNDING not in opportunity_types:
                    opportunity_types.append(OpportunityType.PROJECT_FUNDING)
        if not has_contrib_link and (target.has_funding_yml or target.repo_funding.has_sponsorships):
            if OpportunityType.PROJECT_FUNDING not in opportunity_types:
                opportunity_types.append(OpportunityType.PROJECT_FUNDING)

    # ── 4. Central Deterministic Paid Verification Policy (Task 8 & 9) ─────────────
    is_confirmed_paid, paid_reason, confirmed_types = verify_paid_evidence(
        signals=signals,
        evidences=evidences,
        legitimacy_score=legitimacy_score,
    )

    if is_confirmed_paid:
        verification_status = "VERIFIED"
        priority_score = "High-Value Mission"
        diamond_target = (legitimacy_score >= 8 and friendliness_score >= 8 and bool(evidence_url))
        roi_summary = f"High ROI: {signals.funding_tier.selected} via {payout_platform}"
        reasoning = (
            f"Verified {payout_platform} bounty program ({paid_reason}). Reward prob: {p_fin:.0%}, "
            f"Legitimacy: {legitimacy_score}/10, Evidence: {signals.evidence_strength.category_label}. "
            f"Community vitality: {target.merge_rate:.0%} across {target.merged_prs} merged PRs. "
            f"Proof anchor: {evidence_url}"
        )
        opportunity_types = list(dict.fromkeys(opportunity_types + confirmed_types))
        requires_deep_review = False
    elif (signals.financial_reward_signal.prob_yes >= 0.40 or legitimacy_score >= 4):
        verification_status = "SUSPECTED"
        priority_score = "Standard Recon"
        diamond_target = False
        roi_summary = "Unconfirmed / Moderate ROI"
        reasoning = (
            f"Suspected opportunity ({paid_reason}). Reward prob: {p_fin:.0%}, Legitimacy: {legitimacy_score}/10. "
            f"Evidence: {signals.evidence_strength.category_label}. Preserved for deep review."
        )
        requires_deep_review = True
    else:
        verification_status = "NONE"
        priority_score = "Low Priority"
        diamond_target = False
        roi_summary = "Zero ROI: No verifiable reward detected"
        reasoning = f"Deterministic audit found no active contributor bounty or grant program ({paid_reason})."
        requires_deep_review = False

    # Friendly only check
    if friendliness_score >= 8 and signals.external_contributors_allowed.prob_yes >= 0.70:
        if OpportunityType.FRIENDLY_ONLY not in opportunity_types:
            opportunity_types.append(OpportunityType.FRIENDLY_ONLY)

    # Normalization of funding scale
    funding_scale = signals.funding_tier.selected.lower()

    # Rule selection
    suggested_rule = f"{language.lower()}-security-audit"

    return AIVerdict(
        ref_id=ref_id,
        target_url=repo_url,
        entry_type="repo",
        verification_status=verification_status,
        language=language,
        funding_scale=funding_scale,
        payout_platform=payout_platform if payout_platform not in ("None", "None / Unspecified") else "unknown",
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
        opportunity_types=opportunity_types,
        evidences=evidences,
        requires_deep_review=requires_deep_review,
        is_confirmed_paid=is_confirmed_paid,
    )


def evaluate_candidate_signals(
    candidate: Candidate,
    signals: JevSignals,
    state_text: str = "",
) -> VerificationResult:
    """
    Evaluates a normalized Candidate domain object and JevSignals into a VerificationResult (Task 11).
    Operates directly on Candidate and structured Evidence[] without lossy conversion to MacroTargetData.
    """
    # Calculate legitimacy & friendliness scores
    legit_calc = 1
    ev_val = signals.evidence_strength.score_value
    if ev_val >= 2.5:
        legit_calc += 4
    elif ev_val >= 1.5:
        legit_calc += 2
    elif ev_val >= 0.5:
        legit_calc += 1

    p_fin = signals.financial_reward_signal.prob_yes
    if p_fin >= 0.85:
        legit_calc += 2
    elif p_fin >= 0.65:
        legit_calc += 1

    if signals.program_active.prob_yes >= 0.70:
        legit_calc += 1

    payout_platform = signals.payout_platform.selected
    if payout_platform not in ("None", "None / Unspecified", "unknown"):
        legit_calc += 1

    has_anchor = any(bool(e.source_url) for e in candidate.evidences)
    if has_anchor:
        legit_calc += 1

    activity = candidate.activity
    merge_rate = 0.0
    total_prs = activity.merged_prs + activity.closed_prs
    if total_prs > 0:
        merge_rate = activity.merged_prs / total_prs

    if merge_rate >= 0.40 and activity.merged_prs >= 20:
        legit_calc += 1
    elif merge_rate < 0.15:
        legit_calc = max(1, legit_calc - 2)

    legitimacy_score = max(1, min(10, legit_calc))

    friend_val = signals.maintainer_friendliness.score_value
    if friend_val >= 2.5:
        friend_base = 10
    elif friend_val >= 1.5:
        friend_base = 8
    elif friend_val >= 0.5:
        friend_base = 5
    else:
        friend_base = 2

    ai_policy = signals.ai_contribution_policy.selected
    if ai_policy == "Welcoming":
        friend_base = min(10, friend_base + 1)
    elif ai_policy == "Strict":
        friend_base = max(1, friend_base - 2)
    friendliness_score = max(1, min(10, friend_base))

    evidences = list(candidate.evidences)
    opp_types = list(candidate.opportunity_types)

    is_confirmed_paid, paid_reason, confirmed_types = verify_paid_evidence(
        signals=signals,
        evidences=evidences,
        legitimacy_score=legitimacy_score,
    )

    if signals.is_malformed or not signals.critical_signals_present:
        return VerificationResult(
            candidate_id=candidate.candidate_id,
            target_url=candidate.target_url,
            candidate_kind=candidate.candidate_kind,
            verification_status="SUSPECTED",
            opportunity_types=opp_types,
            legitimacy_score=1,
            friendliness_score=friendliness_score,
            evidences=evidences,
            primary_platform=payout_platform,
            payout_platform=payout_platform,
            funding_scale="unknown",
            reasoning="Fail-closed: Missing critical signals. Preserved for deep analysis.",
            roi_summary="Fail-Closed: Missing critical Jev signals",
            priority_score="Standard Recon",
            ai_policy=ai_policy,
            diamond_target=False,
            suggested_rule="general-security",
            repo_summary=candidate.description,
            requires_deep_review=True,
        )

    is_disqualified = False
    disqualify_reason = ""
    if any(is_paid_disqualifying_negative(e) for e in evidences):
        is_disqualified = True
        disqualify_reason = "Disqualified by negative policy"
    elif signals.program_discontinued.prob_yes >= 0.60:
        is_disqualified = True
        disqualify_reason = "Disqualified: Reward program discontinued"
    elif signals.reward_non_monetary.prob_yes >= 0.70 and signals.financial_reward_signal.prob_yes < 0.50:
        is_disqualified = True
        disqualify_reason = "Disqualified: Rewards are strictly non-monetary (swag/stickers)"
    elif signals.project_funding_only.prob_yes >= 0.75 and signals.contributor_reward.prob_yes < 0.35 and signals.security_reward.prob_yes < 0.35:
        is_disqualified = True
        disqualify_reason = "Disqualified: Sponsorship links exist for creator only (no contributor payouts)"
        if OpportunityType.PROJECT_FUNDING not in opp_types:
            opp_types.append(OpportunityType.PROJECT_FUNDING)
    elif signals.external_contributors_allowed.is_present and signals.external_contributors_allowed.prob_yes < 0.20:
        is_disqualified = True
        disqualify_reason = "Disqualified: External pull requests are not accepted"
    elif signals.financial_reward_signal.prob_yes >= 0.50 and signals.externally_claimable.is_present and signals.externally_claimable.prob_yes < 0.20:
        is_disqualified = True
        disqualify_reason = "Disqualified: Internal core team payouts only"

    if is_disqualified:
        v_status = "NONE"
        priority = "Low Priority"
        diamond = False
        roi = f"Zero ROI: {disqualify_reason}"
        reason = f"Audit disqualified: {disqualify_reason}."
        deep_rev = False
    elif is_confirmed_paid:
        v_status = "VERIFIED"
        opp_types = list(dict.fromkeys(opp_types + confirmed_types))
        # Phase 2.6 Task 6: ISSUE_BOUNTY requires issue-level evidence and candidate_kind == ISSUE
        issue_evidence_types = {
            EvidenceType.BOUNTY_COMMAND.value,
            EvidenceType.EXPLICIT_REWARD.value,
            EvidenceType.PLATFORM_BOT_CONFIRMATION.value,
        }
        has_issue_level_proof = any(
            e.evidence_type in issue_evidence_types and e.supports_paid_claim
            for e in evidences
        )
        if candidate.candidate_kind == CandidateKind.ISSUE and has_issue_level_proof:
            if OpportunityType.ISSUE_BOUNTY not in opp_types:
                opp_types.append(OpportunityType.ISSUE_BOUNTY)
        else:
            # If repo-level, ensure ISSUE_BOUNTY is NOT present
            if candidate.candidate_kind == CandidateKind.REPO:
                opp_types = [t for t in opp_types if t != OpportunityType.ISSUE_BOUNTY]
                if is_confirmed_paid and OpportunityType.CONTRIBUTOR_BOUNTY not in opp_types:
                    opp_types.append(OpportunityType.CONTRIBUTOR_BOUNTY)

        # Phase 2.6 Task 5: DEVELOPER_GRANT only if open grant program for external contributors
        if is_open_developer_grant(candidate.body_content):
            if OpportunityType.DEVELOPER_GRANT not in opp_types:
                opp_types.append(OpportunityType.DEVELOPER_GRANT)
        priority = "High-Value Mission"
        diamond = (legitimacy_score >= 8 and friendliness_score >= 8 and has_anchor)
        roi = f"High ROI: {signals.funding_tier.selected} via {payout_platform}"
        reason = f"Verified {payout_platform} bounty opportunity ({paid_reason})."
        deep_rev = False
    elif (signals.financial_reward_signal.prob_yes >= 0.40 or legitimacy_score >= 4):
        v_status = "SUSPECTED"
        priority = "Standard Recon"
        diamond = False
        roi = "Unconfirmed / Moderate ROI"
        reason = f"Suspected opportunity ({paid_reason}). Preserved for deep review."
        deep_rev = True
    else:
        v_status = "NONE"
        priority = "Low Priority"
        diamond = False
        roi = "Zero ROI: No verifiable reward detected"
        reason = f"Audit found no active bounty or grant ({paid_reason})."
        deep_rev = False

    if friendliness_score >= 8 and signals.external_contributors_allowed.prob_yes >= 0.70:
        if OpportunityType.FRIENDLY_ONLY not in opp_types:
            opp_types.append(OpportunityType.FRIENDLY_ONLY)

    return VerificationResult(
        candidate_id=candidate.candidate_id,
        target_url=candidate.target_url,
        candidate_kind=candidate.candidate_kind,
        verification_status=v_status,
        opportunity_types=opp_types,
        legitimacy_score=legitimacy_score,
        friendliness_score=friendliness_score,
        evidences=evidences,
        primary_platform=payout_platform,
        payout_platform=payout_platform,
        funding_scale=signals.funding_tier.selected.lower(),
        reasoning=reason,
        roi_summary=roi,
        priority_score=priority,
        ai_policy=ai_policy,
        diamond_target=diamond,
        suggested_rule=f"{candidate.language.lower() if candidate.language else 'general'}-security",
        repo_summary=candidate.description,
        requires_deep_review=deep_rev,
    )


# ── Regex Evidence Extraction ──────────────────────────────────────────────────

def _extract_evidence_url(text: str, platform: str = "") -> str:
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
    """
    Defines the 14 atomic, unbundled decision rubrics conforming to
    the OpenRouter Decisions API schema for ~typesafe/jev-latest.
    """
    return {
        # 1. Financial Reward Signal (atomic noul)
        "financial_reward_signal": {
            "type": "noul",
            "instructions": "Is there any explicit financial reward, bounty, grant, or monetary payout mentioned for external contributions?",
            "criteria": {
                "true": "Explicit financial payment, bounty platform, grant pool, cash, or crypto rewards",
                "false": "No financial payment mentioned, purely unpaid open source, or swag only",
            },
        },
        # 2. Program Active (atomic noul)
        "program_active": {
            "type": "noul",
            "instructions": "Is the reward or contributor bounty program currently active and ongoing?",
            "criteria": {
                "true": "Active, ongoing program with current bounties, issues, or grant cycles",
                "false": "No active program, program ended, or repo has no live payout mechanism",
            },
        },
        # 3. Externally Claimable (atomic noul)
        "externally_claimable": {
            "type": "noul",
            "instructions": "Can external community contributors actually claim and receive these payouts?",
            "criteria": {
                "true": "Open for external community members, researchers, or public contributors to claim",
                "false": "Internal core team only, employees only, or closed invitation only",
            },
        },
        # 4. External Contributors Allowed (atomic noul)
        "external_contributors_allowed": {
            "type": "noul",
            "instructions": "Does the project welcome and accept external contributions and pull requests?",
            "criteria": {
                "true": "Open to external pull requests and public contributions",
                "false": "Closed repository, read-only mirror, or does not accept outside pull requests",
            },
        },
        # 5. Security Reward (atomic noul)
        "security_reward": {
            "type": "noul",
            "instructions": "Does the project offer financial security bug bounties or vulnerability disclosure rewards?",
            "criteria": {
                "true": "Explicit bug bounty on Immunefi, HackerOne, Bugcrowd, or cash for security vulnerabilities",
                "false": "No security cash bounties, volunteer security reporting, or no policy mentioned",
            },
        },
        # 6. Contributor Reward (atomic noul)
        "contributor_reward": {
            "type": "noul",
            "instructions": "Does the project offer financial bounties or paid rewards for solving issues, bugs, or building features?",
            "criteria": {
                "true": "Feature/issue bounties via Algora, Polar, Opire, Gitcoin, or paid PR rewards",
                "false": "No contributor or issue feature bounties mentioned",
            },
        },
        # 7. Project Funding Only (atomic noul - discriminator against false positives)
        "project_funding_only": {
            "type": "noul",
            "instructions": "Are the funding mechanisms solely to sponsor the maintainers/project without payouts to external contributors?",
            "criteria": {
                "true": "Donation/sponsorship links only (e.g. GitHub Sponsors, OpenCollective donations to core maintainers) with no payout to outside contributors",
                "false": "Offers payout funds, grants, or bounties to outside contributors",
            },
        },
        # 8. Reward Non-Monetary (atomic noul - discriminator against swag)
        "reward_non_monetary": {
            "type": "noul",
            "instructions": "Are the offered rewards strictly non-monetary (e.g. t-shirts, swag, stickers, badges, points, karma)?",
            "criteria": {
                "true": "Only swag, stickers, badges, hall of fame, or non-cash perks",
                "false": "Offers real money, cash, crypto, or grant funding",
            },
        },
        # 9. Program Discontinued (atomic noul - discriminator against defunct programs)
        "program_discontinued": {
            "type": "noul",
            "instructions": "Is the bounty or grant program explicitly discontinued, deprecated, paused, or exhausted?",
            "criteria": {
                "true": "Program is explicitly shut down, archived, budget exhausted, or retired",
                "false": "Program is operational or no indication of discontinuation",
            },
        },
        # 10. AI Contribution Policy (atomic choice)
        "ai_contribution_policy": {
            "type": "choice",
            "instructions": "What is the project's policy regarding AI-generated or AI-assisted contributions and PRs?",
            "criteria": {
                "Welcoming": "Explicitly permits AI-assisted contributions or encourages tooling",
                "Strict": "Explicitly bans, rejects, or closes AI-generated or LLM PRs",
                "Neutral": "No explicit AI policy stated, judged on merit/standard review",
            },
        },
        # 11. Evidence Strength (ordered category score)
        "evidence_strength": {
            "type": "score",
            "instructions": "Evaluate the concrete strength of verifiable evidence provided for financial rewards.",
            "criteria": [
                "None: No external links, no documents, purely generic claims",
                "Weak: Mentions bounties but lacks specific platform link or active issue references",
                "Moderate: Documented policy (BOUNTY.md/SECURITY.md) or unverified platform mentions",
                "Strong: Direct verified platform URL (Algora, Polar, Gitcoin, Immunefi, HackerOne) with concrete payout terms",
            ],
        },
        # 12. Maintainer Friendliness (ordered category score)
        "maintainer_friendliness": {
            "type": "score",
            "instructions": "Evaluate how friendly, constructive, and responsive maintainers are to new contributors.",
            "criteria": [
                "Hostile: Aggressive issue closures, dismissive comments, or explicit refusal of newcomers",
                "Reserved: Standard open source repo with minimal guidance and selective merges",
                "Welcoming: Good documentation, clear contributing guide, constructive feedback",
                "Exemplary: Dedicated good-first-issues, newcomer mentorship, proactive merge policy",
            ],
        },
        # 13. Payout Platform (atomic choice)
        "payout_platform": {
            "type": "choice",
            "instructions": "Which primary platform or mechanism is indicated for payouts?",
            "criteria": {
                "Algora": "Algora bounty bot (console.algora.io)",
                "Polar": "Polar.sh developer funding and issue pledging",
                "Gitcoin": "Gitcoin Grants or Bounties",
                "OpenCollective": "OpenCollective expenses and contributor payouts",
                "Immunefi": "Immunefi bug bounty program",
                "HackerOne": "HackerOne bug bounty program",
                "Bugcrowd": "Bugcrowd bug bounty program",
                "GitHub_Sponsors": "Direct sponsorship payouts",
                "Direct_Grant": "Direct foundation grant or crypto transfer",
                "None": "No external payout platform detected",
            },
        },
        # 14. Funding Tier (atomic choice)
        "funding_tier": {
            "type": "choice",
            "instructions": "What is the indicated funding scale or reward tier?",
            "criteria": {
                "Micro": "Per-issue or small bug rewards ($50 - $500)",
                "Medium": "Grant awards or milestone bounties ($1,000 - $10,000)",
                "Large": "Major ecosystem pool ($10,000+)",
                "Security": "Security vulnerability bounty tiers based on severity",
                "Unknown": "Unspecified or unknown amount",
            },
        },
    }


class JevAnalyzerError(Exception):
    """Base exception for Jev analyzer failures."""
    pass


class JevAnalyzer:
    """
    TypeSafe: Jev Decision Analyzer via OpenRouter Decisions API.
    Interprets native Decisions API typed result models (Noul, Choice, Score)
    and exposes raw semantic signals to the deterministic Python policy engine.
    """

    MAX_RETRIES = 4
    BASE_BACKOFF_S = 2.0
    MAX_BACKOFF_S = 60.0
    REQUEST_TIMEOUT_S = 45.0

    _last_api_call_time: float = 0.0
    _API_RATE_LIMIT_S: float = 0.5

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
        """
        Analyze a batch of targets concurrently using Jev decisions.
        Returns standard AIVerdicts for pipeline compatibility.
        """
        if not targets:
            return []

        logger.info("⚡ [JEV] Starting native decision audit for %d targets...", len(targets))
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

        # Fail closed: if all requests threw fatal exceptions (e.g. 402 out of credits or 401),
        # raise to allow the AI orchestrator failover chain to take over
        if errors and len(errors) == len(targets):
            raise errors[0]

        logger.info("✅ [JEV] Audit complete. Collected %d calibrated verdicts.", len(verdicts))
        return verdicts

    def analyze_semantic_state(self, state_text: str, questions: Dict[str, Any]) -> Dict[str, Any]:
        """Phase 11: raw Decisions call for the semantic layer (text + rubric).

        Reuses the exact same endpoint, model, retry and fallback behaviour as the
        macro path; only the state text and rubric differ.
        """
        return self._post_decisions(state_text, questions)

    def _post_decisions(self, state_text: str, questions: Dict[str, Any]) -> Dict[str, Any]:
        """POST one decisions request and return the parsed JSON payload."""
        payload = {
            "model": self._model,
            "state": state_text,
            "questions": questions,
        }

        attempt = 1
        last_exc: Optional[Exception] = None
        current_model = self._model

        while attempt <= self.MAX_RETRIES:
            with self._lock:
                elapsed = time.time() - JevAnalyzer._last_api_call_time
                if elapsed < JevAnalyzer._API_RATE_LIMIT_S:
                    time.sleep(JevAnalyzer._API_RATE_LIMIT_S - elapsed)
                JevAnalyzer._last_api_call_time = time.time()

            try:
                payload["model"] = current_model
                resp = self._client.post(OPENROUTER_DECISIONS_URL, json=payload)

                if resp.status_code == 404 and current_model != FALLBACK_JEV_MODEL:
                    logger.warning("Jev model %s 404, trying fallback %s...", current_model, FALLBACK_JEV_MODEL)
                    current_model = FALLBACK_JEV_MODEL
                    continue

                if resp.status_code == 402:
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

                return resp.json()

            except httpx.TimeoutException as exc:
                last_exc = exc
                backoff = self._calculate_backoff(attempt)
                logger.warning("Jev timeout. Retrying in %.1fs...", backoff)
                time.sleep(backoff)
                attempt += 1
            except JevAnalyzerError:
                raise
            except Exception as exc:
                last_exc = exc
                logger.error("Jev unexpected error: %s", exc)
                attempt += 1

        raise JevAnalyzerError(f"Jev decisions unavailable after {self.MAX_RETRIES} attempts: {last_exc}")

    def _analyze_single(self, target: MacroTargetData) -> AIVerdict:
        """Call TypeSafe Jev Decisions API for a single repository."""
        state_text = _build_target_state(target)
        questions = _get_decision_questions()

        try:
            data = self._post_decisions(state_text, questions)
            signals = parse_jev_signals(data)
            return evaluate_signals_to_verdict(target, signals, state_text)
        except JevAnalyzerError:
            # Fatal provider error -> propagate so the orchestrator can fail over.
            raise
        except Exception as exc:
            logger.error("Jev evaluation failed for %s: %s", target.repo_url, exc)
            return self._fallback_verdict(target, str(exc))

    def _build_questions(self) -> Dict[str, Any]:
        """Returns the structured decision rubric."""
        return _get_decision_questions()

    def _extract_evidence_url(self, text: str, platform: str = "") -> str:
        """Helper to extract concrete evidence URL."""
        return _extract_evidence_url(text, platform)

    def _parse_jev_response(self, arg1: Any, arg2: Any, state_text: str = "") -> AIVerdict:
        """
        Parses Jev's structured decisions response into an AIVerdict.
        Supports both (data, target, state_text) and (target, data) signatures.
        """
        if isinstance(arg1, MacroTargetData):
            target = arg1
            data = arg2
        else:
            data = arg1
            target = arg2

        signals = parse_jev_signals(data)
        return evaluate_signals_to_verdict(target, signals, state_text)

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

    def analyze_candidates(self, candidates: List[Candidate]) -> List[VerificationResult]:
        """
        Analyze a batch of Candidate domain objects concurrently using Jev decisions (Task 11).
        Supports both repository and issue candidates directly without downcasting.
        """
        if not candidates:
            return []

        logger.info("⚡ [JEV] Starting native decision audit for %d candidates...", len(candidates))
        results: List[VerificationResult] = []
        errors: List[Exception] = []
        max_workers = min(5, len(candidates))

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_cand = {executor.submit(self._analyze_single_candidate, c): c for c in candidates}
            for future in concurrent.futures.as_completed(future_to_cand):
                c = future_to_cand[future]
                try:
                    res = future.result()
                    if res:
                        results.append(res)
                except Exception as exc:
                    logger.error("Jev candidate decision failed for %s: %s", c.target_url, exc)
                    errors.append(exc)
                    results.append(self._fallback_candidate_result(c, str(exc)))

        if errors and len(errors) == len(candidates):
            raise errors[0]

        logger.info("✅ [JEV] Candidate audit complete. Collected %d results.", len(results))
        return results

    def _analyze_single_candidate(self, candidate: Candidate) -> VerificationResult:
        """Call TypeSafe Jev Decisions API for a single Candidate domain object."""
        state_text = f"**Candidate ID:** {candidate.candidate_id}\n**Kind:** {candidate.candidate_kind.value}\n**Target:** {candidate.target_url}\n**Name:** {candidate.repo_name_with_owner}\n**Description:** {candidate.description}\n**Content:**\n{candidate.body_content[:4000]}"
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
            with self._lock:
                elapsed = time.time() - JevAnalyzer._last_api_call_time
                if elapsed < JevAnalyzer._API_RATE_LIMIT_S:
                    time.sleep(JevAnalyzer._API_RATE_LIMIT_S - elapsed)
                JevAnalyzer._last_api_call_time = time.time()

            try:
                payload["model"] = current_model
                resp = self._client.post(OPENROUTER_DECISIONS_URL, json=payload)

                if resp.status_code == 404 and current_model != FALLBACK_JEV_MODEL:
                    current_model = FALLBACK_JEV_MODEL
                    continue

                if resp.status_code == 402:
                    raise JevAnalyzerError("Insufficient OpenRouter credits (HTTP 402) for Jev")

                if resp.status_code in (429, 500, 502, 503):
                    backoff = self._calculate_backoff(attempt)
                    time.sleep(backoff)
                    attempt += 1
                    continue

                if resp.status_code != 200:
                    raise JevAnalyzerError(f"Jev API returned HTTP {resp.status_code}: {resp.text[:300]}")

                data = resp.json()
                signals = parse_jev_signals(data)
                return evaluate_candidate_signals(candidate, signals, state_text)

            except httpx.TimeoutException as exc:
                last_exc = exc
                backoff = self._calculate_backoff(attempt)
                time.sleep(backoff)
                attempt += 1
            except JevAnalyzerError:
                raise
            except Exception as exc:
                last_exc = exc
                attempt += 1

        return self._fallback_candidate_result(candidate, str(last_exc))

    def _fallback_candidate_result(self, candidate: Candidate, err_msg: str) -> VerificationResult:
        return VerificationResult(
            candidate_id=candidate.candidate_id,
            target_url=candidate.target_url,
            candidate_kind=candidate.candidate_kind,
            verification_status="SUSPECTED",
            opportunity_types=list(candidate.opportunity_types),
            legitimacy_score=1,
            friendliness_score=5,
            evidences=list(candidate.evidences),
            reasoning=f"Jev candidate evaluation failed: {err_msg}",
            roi_summary="Error",
            priority_score="Low Priority",
            requires_deep_review=True,
        )

    def _calculate_backoff(self, attempt: int) -> float:
        return round(min(self.BASE_BACKOFF_S * (2 ** (attempt - 1)), self.MAX_BACKOFF_S), 2)

