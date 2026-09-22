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
    Candidate,
    VerificationResult,
)

logger = logging.getLogger("gitscan.jev")

OPENROUTER_DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
DEFAULT_JEV_MODEL = "~typesafe/jev-latest"
FALLBACK_JEV_MODEL = "typesafe/jev-1.13"


# ── Native Decision Result Types ───────────────────────────────────────────────

@dataclass
class DecisionProbability:
    """Represents a native 'noul' probability result without premature boolean truncation."""
    probability_yes: float
    probability_no: Optional[float] = None

    def __post_init__(self) -> None:
        if self.probability_no is None:
            self.probability_no = round(max(0.0, 1.0 - self.probability_yes), 4)

    @property
    def is_likely(self) -> bool:
        """Threshold check: >= 0.60 probability of yes."""
        return self.probability_yes >= 0.60

    @property
    def is_high_confidence(self) -> bool:
        """High confidence threshold: >= 0.80 probability of yes."""
        return self.probability_yes >= 0.80


@dataclass
class ChoiceResult:
    """Represents a native 'choice' selection with associated confidence and probabilities."""
    selected: str
    confidence: float = 0.0
    probabilities: Dict[str, float] = field(default_factory=dict)


@dataclass
class ScoreResult:
    """Represents an ordered categorical or numeric score from native 'score' evaluation."""
    score_value: float
    category_label: str
    legend: Dict[str, str] = field(default_factory=dict)
    probabilities: Dict[str, float] = field(default_factory=dict)
    confidence: float = 0.0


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


# ── Parsers for Native Jev Decisions Types ──────────────────────────────────────

def parse_noul(data: Any) -> DecisionProbability:
    """
    Safely parses native OpenRouter Decisions 'noul' response.
    Expected native format: {"type": "noul", "noul": 0.85}
    Also supports legacy/fallback variations: {"true_prob": 0.85} or boolean.
    """
    if isinstance(data, dict):
        # Native OpenRouter Jev format: {"type": "noul", "noul": 0.85}
        if "noul" in data:
            try:
                p_yes = float(data["noul"])
                return DecisionProbability(probability_yes=p_yes)
            except (ValueError, TypeError):
                pass
        if "true_prob" in data:
            try:
                p_yes = float(data["true_prob"])
                p_no = float(data.get("false_prob", 1.0 - p_yes))
                return DecisionProbability(probability_yes=p_yes, probability_no=p_no)
            except (ValueError, TypeError):
                pass
        # If choice == "true"
        choice_val = str(data.get("choice", "")).lower()
        conf = float(data.get("confidence", 0.5))
        if choice_val == "true":
            return DecisionProbability(probability_yes=conf)
        elif choice_val == "false":
            return DecisionProbability(probability_yes=1.0 - conf)
    elif isinstance(data, (int, float)):
        p_yes = max(0.0, min(1.0, float(data)))
        return DecisionProbability(probability_yes=p_yes)
    elif isinstance(data, bool):
        return DecisionProbability(probability_yes=1.0 if data else 0.0)

    # Malformed or missing: fail closed (probability 0.0)
    return DecisionProbability(probability_yes=0.0, probability_no=1.0)


def parse_choice(data: Any, default_choice: str = "None") -> ChoiceResult:
    """
    Safely parses native OpenRouter Decisions 'choice' response.
    Expected native format: {"type": "choice", "choice": "Polar", "confidence": 1.0, "probabilities": {...}}
    """
    if isinstance(data, dict):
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
        return ChoiceResult(selected=selected, confidence=conf, probabilities=probs)
    elif isinstance(data, str):
        return ChoiceResult(selected=data.strip(), confidence=1.0)

    return ChoiceResult(selected=default_choice, confidence=0.0)


def parse_score(data: Any, default_label: str = "Unknown") -> ScoreResult:
    """
    Safely parses native OpenRouter Decisions 'score' response.
    Expected native format: {"type": "score", "score": 1.78, "legend": {"0": "None", "1": "Weak", ...}, "confidence": 0.5}
    """
    if isinstance(data, dict):
        score_val = 0.0
        try:
            score_val = float(data.get("score", 0.0))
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
        )
    elif isinstance(data, (int, float)):
        val = float(data)
        return ScoreResult(score_value=val, category_label=str(val))

    return ScoreResult(score_value=0.0, category_label=default_label)


def parse_jev_signals(data: Dict[str, Any]) -> JevSignals:
    """
    Extracts all 14 atomic signals from an OpenRouter Decisions API response dictionary.
    Handles schema normalizations and fails closed gracefully on malformed responses.
    """
    if not isinstance(data, dict):
        return JevSignals(
            financial_reward_signal=DecisionProbability(0.0),
            program_active=DecisionProbability(0.0),
            externally_claimable=DecisionProbability(0.0),
            external_contributors_allowed=DecisionProbability(0.0),
            security_reward=DecisionProbability(0.0),
            contributor_reward=DecisionProbability(0.0),
            project_funding_only=DecisionProbability(1.0),
            reward_non_monetary=DecisionProbability(0.0),
            program_discontinued=DecisionProbability(0.0),
            ai_contribution_policy=ChoiceResult("Neutral"),
            evidence_strength=ScoreResult(0.0, "None"),
            maintainer_friendliness=ScoreResult(1.0, "Reserved"),
            payout_platform=ChoiceResult("None"),
            funding_tier=ChoiceResult("Unknown"),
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
            financial_reward_signal=DecisionProbability(0.0),
            program_active=DecisionProbability(0.0),
            externally_claimable=DecisionProbability(0.0),
            external_contributors_allowed=DecisionProbability(0.0),
            security_reward=DecisionProbability(0.0),
            contributor_reward=DecisionProbability(0.0),
            project_funding_only=DecisionProbability(0.0),
            reward_non_monetary=DecisionProbability(0.0),
            program_discontinued=DecisionProbability(0.0),
            ai_contribution_policy=ChoiceResult("Neutral"),
            evidence_strength=ScoreResult(0.0, "None"),
            maintainer_friendliness=ScoreResult(1.0, "Reserved"),
            payout_platform=ChoiceResult("None"),
            funding_tier=ChoiceResult("Unknown"),
            raw_answers={},
            is_malformed=True,
            error_message="Decisions response missing answers object",
        )

    # Parse each atomic decision
    # 1. financial_reward_signal (also fallback to legacy has_active_bounty)
    fin_data = answers.get("financial_reward_signal", answers.get("has_active_bounty"))
    fin_prob = parse_noul(fin_data)

    # 2. program_active
    act_data = answers.get("program_active", fin_data)
    act_prob = parse_noul(act_data)

    # 3. externally_claimable
    claim_data = answers.get("externally_claimable", fin_data)
    claim_prob = parse_noul(claim_data)

    # 4. external_contributors_allowed
    ext_data = answers.get("external_contributors_allowed", True)
    ext_prob = parse_noul(ext_data)

    # 5. security_reward
    sec_data = answers.get("security_reward", 0.0)
    sec_prob = parse_noul(sec_data)

    # 6. contributor_reward
    con_data = answers.get("contributor_reward", fin_data)
    con_prob = parse_noul(con_data)

    # 7. project_funding_only
    fund_only_data = answers.get("project_funding_only", 0.0)
    fund_only_prob = parse_noul(fund_only_data)

    # 8. reward_non_monetary
    non_mon_data = answers.get("reward_non_monetary", 0.0)
    non_mon_prob = parse_noul(non_mon_data)

    # 9. program_discontinued
    disc_data = answers.get("program_discontinued", 0.0)
    disc_prob = parse_noul(disc_data)

    # 10. ai_contribution_policy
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
    if signals.is_malformed:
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
            roi_summary="Fail-Closed: Malformed Jev response",
            reasoning=f"Fail-closed: Response schema malformed ({signals.error_message}). Preserved for deep analysis.",
            priority_score="Standard Recon",
            repo_summary=repo_summary,
            opportunity_types=[],
            evidences=[
                Evidence(
                    evidence_type=EvidenceType.NEGATIVE_POLICY.value,
                    source_kind="api_response",
                    extracted_claim=f"Malformed response schema: {signals.error_message}",
                    confidence=1.0,
                )
            ],
        )

    # Hard Disqualification 1: Discontinued / Dead program
    if signals.program_discontinued.probability_yes >= 0.60:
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
            reasoning=f"Discontinued: Reward program explicitly identified as retired/ended (prob: {signals.program_discontinued.probability_yes:.0%}).",
            priority_score="Low Priority",
            repo_summary=repo_summary,
            opportunity_types=[OpportunityType.PROJECT_FUNDING] if target.repo_funding.is_funded else [],
            evidences=[
                Evidence(
                    evidence_type=EvidenceType.NEGATIVE_POLICY.value,
                    source_kind="readme",
                    extracted_claim="Reward program explicitly identified as retired or ended.",
                    confidence=signals.program_discontinued.probability_yes,
                )
            ],
        )

    # Hard Disqualification 2: Non-monetary rewards only (swag/stickers)
    if signals.reward_non_monetary.probability_yes >= 0.70 and signals.financial_reward_signal.probability_yes < 0.50:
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
                    source_kind="readme",
                    extracted_claim="Non-monetary swag or merchandise rewards only.",
                    confidence=signals.reward_non_monetary.probability_yes,
                )
            ],
        )

    # Hard Disqualification 3: Project funding/donations only (no contributor payouts)
    if signals.project_funding_only.probability_yes >= 0.75 and signals.contributor_reward.probability_yes < 0.35 and signals.security_reward.probability_yes < 0.35:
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
                    confidence=signals.project_funding_only.probability_yes,
                )
            ],
        )

    # Hard Disqualification 4: External PRs strictly prohibited
    if signals.external_contributors_allowed.probability_yes < 0.20:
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
                    source_kind="contributing_guide",
                    extracted_claim="External pull requests are explicitly not accepted or allowed.",
                    confidence=1.0 - signals.external_contributors_allowed.probability_yes,
                )
            ],
        )

    # Hard Disqualification 5: Reward exists but is internal/employee only
    if signals.financial_reward_signal.probability_yes >= 0.50 and signals.externally_claimable.probability_yes < 0.20:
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
                    source_kind="policy",
                    extracted_claim="Bounties/rewards are internal and cannot be claimed by external community contributors.",
                    confidence=1.0 - signals.externally_claimable.probability_yes,
                )
            ],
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
    p_fin = signals.financial_reward_signal.probability_yes
    if p_fin >= 0.85:
        legit_calc += 2
    elif p_fin >= 0.65:
        legit_calc += 1

    # Active program probability
    if signals.program_active.probability_yes >= 0.70:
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

    # ── 3. Deterministic Verification Gate ───────────────────────────────────────
    # Rule 4: An AI/Jev answer MUST NEVER itself count as proof of a bounty.
    # Deterministic code MUST anchor the claim to at least one concrete evidence source.
    has_deterministic_anchor = bool(evidence_url)

    is_confirmed_paid = (
        has_deterministic_anchor
        and signals.financial_reward_signal.probability_yes >= 0.65
        and signals.program_active.probability_yes >= 0.55
        and signals.externally_claimable.probability_yes >= 0.45
        and (signals.contributor_reward.probability_yes >= 0.45 or signals.security_reward.probability_yes >= 0.45)
        and legitimacy_score >= 6
    )

    is_suspected_opportunity = (
        signals.financial_reward_signal.probability_yes >= 0.40
        or legitimacy_score >= 4
    )

    # ── 4. Structured Evidence & Opportunity Type Aggregation ─────────────────────
    evidences: List[Evidence] = []
    opportunity_types: List[OpportunityType] = []

    # Concrete anchor evidence
    if evidence_url:
        evidences.append(
            Evidence(
                evidence_type=EvidenceType.PLATFORM_LINK.value,
                source_url=evidence_url,
                source_kind="readme",
                extracted_claim=f"Direct link to payout platform ({payout_platform}): {evidence_url}",
                confidence=0.95 if is_confirmed_paid else 0.70,
            )
        )

    if target.has_bounty_md and target.bounty_policy:
        evidences.append(
            Evidence(
                evidence_type=EvidenceType.PAYOUT_POLICY.value,
                source_kind="bounty_md",
                extracted_claim=target.bounty_policy[:300],
                confidence=0.95,
            )
        )
        if OpportunityType.CONTRIBUTOR_BOUNTY not in opportunity_types:
            opportunity_types.append(OpportunityType.CONTRIBUTOR_BOUNTY)

    if target.has_security_md and (signals.security_reward.probability_yes >= 0.40 or "security" in target.security_policy.lower()):
        evidences.append(
            Evidence(
                evidence_type=EvidenceType.SECURITY_BOUNTY_POLICY.value,
                source_kind="security_md",
                extracted_claim=target.security_policy[:300],
                confidence=0.85,
            )
        )
        if OpportunityType.SECURITY_BOUNTY not in opportunity_types:
            opportunity_types.append(OpportunityType.SECURITY_BOUNTY)

    if target.merged_prs >= 15 and target.merge_rate >= 0.35:
        evidences.append(
            Evidence(
                evidence_type=EvidenceType.CONTRIBUTOR_ACTIVITY.value,
                source_kind="pr_metrics",
                extracted_claim=f"{target.merged_prs} merged PRs ({target.merge_rate:.0%} merge rate)",
                confidence=0.85,
            )
        )

    # Repository funding links
    if target.has_funding_yml or target.repo_funding.is_funded:
        has_contrib_link = False
        for link in target.repo_funding.funding_links:
            p_lower = link.platform.lower()
            if any(cp in p_lower for cp in ["algora", "polar", "gitcoin", "opire"]):
                has_contrib_link = True
                evidences.append(
                    Evidence(
                        evidence_type=EvidenceType.PLATFORM_LINK.value,
                        source_url=link.url,
                        source_kind="funding_links",
                        extracted_claim=f"Contributor bounty platform: {link.platform}",
                        confidence=0.95,
                    )
                )
                if OpportunityType.CONTRIBUTOR_BOUNTY not in opportunity_types:
                    opportunity_types.append(OpportunityType.CONTRIBUTOR_BOUNTY)
            else:
                evidences.append(
                    Evidence(
                        evidence_type=EvidenceType.FUNDING_ONLY.value,
                        source_url=link.url,
                        source_kind="funding_links",
                        extracted_claim=f"Project sponsorship link: {link.platform}",
                        confidence=0.80,
                    )
                )
        if not has_contrib_link and (target.has_funding_yml or target.repo_funding.has_sponsorships):
            if OpportunityType.PROJECT_FUNDING not in opportunity_types:
                opportunity_types.append(OpportunityType.PROJECT_FUNDING)

    if is_confirmed_paid:
        verification_status = "VERIFIED"
        priority_score = "High-Value Mission"
        diamond_target = (legitimacy_score >= 8 and friendliness_score >= 8 and has_deterministic_anchor)
        roi_summary = f"High ROI: {signals.funding_tier.selected} via {payout_platform}"
        reasoning = (
            f"Verified {payout_platform} bounty program (Reward prob: {p_fin:.0%}, "
            f"Legitimacy: {legitimacy_score}/10, Evidence: {signals.evidence_strength.category_label}). "
            f"Community vitality: {target.merge_rate:.0%} across {target.merged_prs} merged PRs. "
            f"Proof anchor: {evidence_url}"
        )
        if signals.contributor_reward.probability_yes >= 0.45 and OpportunityType.CONTRIBUTOR_BOUNTY not in opportunity_types:
            opportunity_types.append(OpportunityType.CONTRIBUTOR_BOUNTY)
        if signals.security_reward.probability_yes >= 0.45 and OpportunityType.SECURITY_BOUNTY not in opportunity_types:
            opportunity_types.append(OpportunityType.SECURITY_BOUNTY)
        if payout_platform in ("Polar", "Algora") or signals.funding_tier.selected in ("Small", "Medium", "Large"):
            if OpportunityType.ISSUE_BOUNTY not in opportunity_types:
                opportunity_types.append(OpportunityType.ISSUE_BOUNTY)
        if "grant" in target.readme.lower() or signals.payout_platform.selected == "Gitcoin":
            if OpportunityType.DEVELOPER_GRANT not in opportunity_types:
                opportunity_types.append(OpportunityType.DEVELOPER_GRANT)
    elif is_suspected_opportunity:
        verification_status = "SUSPECTED"
        priority_score = "Standard Recon"
        diamond_target = False
        roi_summary = "Unconfirmed / Moderate ROI"
        reasoning = (
            f"Suspected opportunity (Reward prob: {p_fin:.0%}, Legitimacy: {legitimacy_score}/10). "
            f"Evidence: {signals.evidence_strength.category_label}. Lacks verified live anchor link."
        )
    else:
        verification_status = "NONE"
        priority_score = "Low Priority"
        diamond_target = False
        roi_summary = "Zero ROI: No verifiable reward detected"
        reasoning = "Deterministic audit found no active contributor bounty or grant program."

    # Friendly only check
    if friendliness_score >= 8 and signals.external_contributors_allowed.probability_yes >= 0.70:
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
    )


def evaluate_candidate_signals(
    candidate: Candidate,
    signals: JevSignals,
    state_text: str = "",
) -> VerificationResult:
    """
    Evaluates a normalized Candidate and JevSignals into a VerificationResult.
    """
    macro_target = candidate.to_macro_target()
    verdict = evaluate_signals_to_verdict(macro_target, signals, state_text)
    return VerificationResult.from_ai_verdict(verdict, candidate_id=candidate.candidate_id)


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

                data = resp.json()
                signals = parse_jev_signals(data)
                return evaluate_signals_to_verdict(target, signals, state_text)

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

    def _calculate_backoff(self, attempt: int) -> float:
        return round(min(self.BASE_BACKOFF_S * (2 ** (attempt - 1)), self.MAX_BACKOFF_S), 2)
