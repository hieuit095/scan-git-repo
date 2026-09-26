from pathlib import Path
"""
Test Suite for Phase 2.5: Jev Contract, Evidence & Domain Hardening
Tests Adversarial Edge Cases A through J from Phase 2.5 Specification.
"""

import os
import sys
import pytest
from dotenv import load_dotenv

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

load_dotenv()


# Add repository root to sys.path for direct script and pytest execution
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from models import (
    MacroTargetData,
    RepositoryFundingData,
    FundingLink,
    AIVerdict,
    OpportunityType,
    EvidenceType,
    Evidence,
    EvidenceStrength,
    PAID_EVIDENCE_ALLOWLIST,
    CandidateKind,
    ActivityMetrics,
    Candidate,
    VerificationResult,
    VERIFICATION_VERIFIED,
    VERIFICATION_NONE,
    VERIFICATION_SUSPECTED,
    is_monetary_security_policy,
    verify_paid_evidence,
)
from jev_analyzer import (
    JevSignals,
    DecisionProbability,
    ChoiceResult,
    ScoreResult,
    parse_noul,
    parse_jev_signals,
    evaluate_signals_to_verdict,
    evaluate_candidate_signals,
)


def _make_complete_positive_signals() -> JevSignals:
    """Helper returning a complete, fully populated positive JevSignals instance."""
    return JevSignals(
        financial_reward_signal=DecisionProbability(0.95),
        program_active=DecisionProbability(0.90),
        externally_claimable=DecisionProbability(0.90),
        external_contributors_allowed=DecisionProbability(0.95),
        security_reward=DecisionProbability(0.10),
        contributor_reward=DecisionProbability(0.92),
        project_funding_only=DecisionProbability(0.05),
        reward_non_monetary=DecisionProbability(0.01),
        program_discontinued=DecisionProbability(0.01),
        ai_contribution_policy=ChoiceResult("Welcoming"),
        evidence_strength=ScoreResult(3.0, "Strong"),
        maintainer_friendliness=ScoreResult(3.0, "Exemplary"),
        payout_platform=ChoiceResult("Polar"),
        funding_tier=ChoiceResult("Medium"),
        raw_answers={},
        is_malformed=False,
    )


# ── Case A: Partial Jev Response ───────────────────────────────────────────────

def test_case_a_partial_jev_response_never_verified():
    print("\n[CASE A] Partial Jev response (only financial_reward_signal returned)...")
    partial_resp = {
        "answers": {
            "financial_reward_signal": {"type": "noul", "noul": 0.98}
        }
    }
    signals = parse_jev_signals(partial_resp)
    assert signals.critical_signals_present is False, "Missing critical signals must be detected"
    assert signals.program_active.is_present is False, "program_active must be marked absent, not inherited"
    assert signals.externally_claimable.is_present is False
    assert signals.contributor_reward.is_present is False

    target = MacroTargetData(
        repo_url="https://github.com/org/partial-repo",
        repo_name_with_owner="org/partial-repo",
        ref_id="REF_PARTIAL",
        has_bounty_md=True,
        bounty_policy="We pay $100 per PR",
    )

    verdict = evaluate_signals_to_verdict(target, signals)
    assert verdict.verification_status == VERIFICATION_SUSPECTED, f"Expected SUSPECTED, got {verdict.verification_status}"
    assert verdict.requires_deep_review is True, "Must require deep review"
    assert verdict.verification_status != VERIFICATION_VERIFIED
    print("  -> Passed: Partial Jev response safely failed closed to SUSPECTED with requires_deep_review=True.")


# ── Case B: Missing externally_claimable ───────────────────────────────────────

def test_case_b_missing_externally_claimable_never_verified():
    print("\n[CASE B] Missing externally_claimable decision...")
    resp = {
        "answers": {
            "financial_reward_signal": {"type": "noul", "noul": 0.95},
            "program_active": {"type": "noul", "noul": 0.90},
            # externally_claimable is missing!
            "external_contributors_allowed": {"type": "noul", "noul": 0.95},
            "security_reward": {"type": "noul", "noul": 0.10},
            "contributor_reward": {"type": "noul", "noul": 0.90},
            "project_funding_only": {"type": "noul", "noul": 0.05},
            "reward_non_monetary": {"type": "noul", "noul": 0.02},
            "program_discontinued": {"type": "noul", "noul": 0.01},
            "evidence_strength": {"type": "score", "score": 3.0, "category": "Strong"},
        }
    }
    signals = parse_jev_signals(resp)
    assert signals.externally_claimable.is_present is False
    assert signals.critical_signals_present is False

    target = MacroTargetData(
        repo_url="https://github.com/org/no-claimable",
        repo_name_with_owner="org/no-claimable",
        ref_id="REF_NOCLAIM",
        has_bounty_md=True,
        bounty_policy="We pay cash",
    )

    verdict = evaluate_signals_to_verdict(target, signals)
    assert verdict.verification_status == VERIFICATION_SUSPECTED
    assert verdict.requires_deep_review is True
    assert verdict.verification_status != VERIFICATION_VERIFIED
    print("  -> Passed: Missing externally_claimable failed closed to SUSPECTED without VERIFIED.")


# ── Case C: Generic Polar URL Only ────────────────────────────────────────────

def test_case_c_generic_polar_url_not_confirmed_bounty():
    print("\n[CASE C] Generic Polar URL only (no payout language)...")
    target = MacroTargetData(
        repo_url="https://github.com/org/generic-polar",
        repo_name_with_owner="org/generic-polar",
        ref_id="REF_POLAR_GENERIC",
        readme="Support our open source development on Polar: https://polar.sh/generic-polar",
        merged_prs=30,
        closed_prs=5,
        has_bounty_md=False,
        has_security_md=False,
        repo_funding=RepositoryFundingData(
            has_sponsorships=True,
            funding_links=[FundingLink(platform="polar", url="https://polar.sh/generic-polar")]
        ),
    )

    cand = Candidate.from_macro_target(target)
    # Ensure platform link is not marked as standalone paid proof
    assert len(cand.evidences) >= 1
    platform_evs = [e for e in cand.evidences if e.evidence_type == EvidenceType.PLATFORM_LINK.value]
    assert len(platform_evs) >= 1
    for ev in platform_evs:
        assert ev.supports_paid_claim is False, "Generic platform URL must not claim supports_paid_claim=True"

    # Even with high Jev confidence, lack of allowlist evidence must prevent VERIFIED
    signals = _make_complete_positive_signals()
    result = evaluate_candidate_signals(cand, signals)
    assert result.is_confirmed_paid is False, "Generic Polar URL alone must never confirm paid bounty"
    assert result.verification_status != VERIFICATION_VERIFIED
    print("  -> Passed: Generic Polar URL alone was rejected by the verified paid gate.")


# ── Case D: Gitcoin Grant Only ─────────────────────────────────────────────────

def test_case_d_gitcoin_grant_is_grant_not_contributor_bounty():
    print("\n[CASE D] Gitcoin ecosystem grant...")
    # Project recipient test
    target_recipient = MacroTargetData(
        repo_url="https://github.com/org/gitcoin-grant-repo",
        repo_name_with_owner="org/gitcoin-grant-repo",
        ref_id="REF_GITCOIN_REC",
        readme="This project is funded by a Gitcoin grant: https://gitcoin.co/grants/1234/project",
        has_funding_yml=True,
        repo_funding=RepositoryFundingData(
            funding_links=[FundingLink(platform="gitcoin", url="https://gitcoin.co/grants/1234/project")]
        ),
    )

    cand_rec = Candidate.from_macro_target(target_recipient)
    assert OpportunityType.PROJECT_FUNDING in cand_rec.opportunity_types, "Gitcoin recipient must be PROJECT_FUNDING"
    assert OpportunityType.DEVELOPER_GRANT not in cand_rec.opportunity_types, "Project recipient is not an open developer grant"
    assert OpportunityType.CONTRIBUTOR_BOUNTY not in cand_rec.opportunity_types, "Gitcoin project grant is not a contributor bounty"

    # Open developer grant program test
    target_open_grant = MacroTargetData(
        repo_url="https://github.com/org/developer-grants",
        repo_name_with_owner="org/developer-grants",
        ref_id="REF_GITCOIN_OPEN",
        readme="External developers may apply for grants between $1,000–$10,000 via our ecosystem grant program.",
        has_funding_yml=True,
        repo_funding=RepositoryFundingData(
            funding_links=[FundingLink(platform="gitcoin", url="https://gitcoin.co/grants/apply")]
        ),
    )
    cand_open = Candidate.from_macro_target(target_open_grant)
    assert OpportunityType.DEVELOPER_GRANT in cand_open.opportunity_types, "Open developer grant program must be DEVELOPER_GRANT"
    print("  -> Passed: Gitcoin grant recipient is PROJECT_FUNDING, open developer grant is DEVELOPER_GRANT.")


# ── Case E: Generic SECURITY.md (Unpaid Disclosure) ───────────────────────────

def test_case_e_generic_security_md_is_not_security_bounty():
    print("\n[CASE E] Generic unpaid SECURITY.md...")
    generic_policy = "Please report security vulnerabilities privately to security@example.com. We appreciate responsible disclosure."
    assert is_monetary_security_policy(generic_policy) is False, "Unpaid disclosure policy must not be monetary"

    target = MacroTargetData(
        repo_url="https://github.com/org/standard-sec",
        repo_name_with_owner="org/standard-sec",
        ref_id="REF_SEC_UNPAID",
        has_security_md=True,
        security_policy=generic_policy,
        readme="Standard repo",
    )

    cand = Candidate.from_macro_target(target)
    assert OpportunityType.SECURITY_BOUNTY not in cand.opportunity_types, "Generic SECURITY.md must NOT add SECURITY_BOUNTY"

    sec_evs = [e for e in cand.evidences if e.evidence_type == EvidenceType.SECURITY_POLICY_PRESENT.value]
    assert len(sec_evs) >= 1
    assert sec_evs[0].supports_paid_claim is False
    print("  -> Passed: Generic SECURITY.md categorized as SECURITY_POLICY_PRESENT (unpaid), not SECURITY_BOUNTY.")


# ── Case F: Monetary SECURITY.md (Paid Bug Bounty) ────────────────────────────

def test_case_f_monetary_security_md_is_security_bounty():
    print("\n[CASE F] Monetary SECURITY.md (explicit rewards)...")
    monetary_policy = "We offer monetary rewards for valid vulnerability reports: Critical vulnerabilities receive $2,500 to $5,000. High severity receives $1,000."
    assert is_monetary_security_policy(monetary_policy) is True, "Explicit cash table must be detected as monetary"

    target = MacroTargetData(
        repo_url="https://github.com/org/paid-sec",
        repo_name_with_owner="org/paid-sec",
        ref_id="REF_SEC_PAID",
        has_security_md=True,
        security_policy=monetary_policy,
        readme="High security repo",
    )

    cand = Candidate.from_macro_target(target)
    assert OpportunityType.SECURITY_BOUNTY in cand.opportunity_types
    sec_evs = [e for e in cand.evidences if e.evidence_type == EvidenceType.SECURITY_BOUNTY_POLICY.value]
    assert len(sec_evs) >= 1
    assert sec_evs[0].supports_paid_claim is True
    print("  -> Passed: Monetary SECURITY.md confirmed as SECURITY_BOUNTY with supports_paid_claim=True.")


# ── Case G: Old Bounty URL + Discontinued Statement ───────────────────────────

def test_case_g_discontinued_statement_overrides_old_bounty_url():
    print("\n[CASE G] Old bounty URL + Discontinued statement (negative evidence precedence)...")
    target = MacroTargetData(
        repo_url="https://github.com/org/retired-program",
        repo_name_with_owner="org/retired-program",
        ref_id="REF_RETIRED",
        readme="Historic Polar URL: https://polar.sh/org/retired-program. NOTE: Reward program explicitly ended in 2024. No new bounties are issued.",
        has_bounty_md=True,
        bounty_policy="This bounty program has been retired and discontinued.",
    )

    cand = Candidate.from_macro_target(target)
    signals = _make_complete_positive_signals()
    signals.program_discontinued = DecisionProbability(0.92)  # High probability of discontinued

    result = evaluate_candidate_signals(cand, signals)
    assert result.is_confirmed_paid is False, "Discontinued program must never be confirmed paid"
    assert result.verification_status == VERIFICATION_NONE
    print("  -> Passed: Discontinued negative policy correctly overrode old bounty link.")


# ── Case H: NEGATIVE_POLICY Evidence Blocks is_confirmed_paid ──────────────────

def test_case_h_negative_policy_blocks_confirmed_paid():
    print("\n[CASE H] NEGATIVE_POLICY evidence precedence...")
    vres = VerificationResult(
        candidate_id="REF_NEG_TEST",
        target_url="https://github.com/org/test",
        verification_status=VERIFICATION_VERIFIED,
        opportunity_types=[OpportunityType.CONTRIBUTOR_BOUNTY],
        legitimacy_score=8,
        evidences=[
            Evidence(
                evidence_type=EvidenceType.BOUNTY_COMMAND.value,
                source_url="https://github.com/org/test/issues/1",
                source_kind="comment",
                extracted_claim="/bounty $100",
                confidence=0.95,
                evidence_strength=EvidenceStrength.AUTHORIZED,
                supports_paid_claim=True,
            ),
            Evidence(
                evidence_type=EvidenceType.NEGATIVE_POLICY.value,
                source_kind="contributing_guide",
                extracted_claim="We do not offer bounties to external contributors anymore.",
                confidence=0.95,
                evidence_strength=EvidenceStrength.FIRST_PARTY,
                supports_paid_claim=False,
            ),
        ]
    )

    # VerificationResult.is_confirmed_paid must enforce negative policy override
    assert vres.is_confirmed_paid is False, "Negative policy must override positive evidence in is_confirmed_paid"
    print("  -> Passed: NEGATIVE_POLICY strictly overrides positive claims.")


# ── Case I: CONTRIBUTOR_ACTIVITY Alone Cannot Prove Payment ───────────────────

def test_case_i_contributor_activity_insufficient_for_paid():
    print("\n[CASE I] CONTRIBUTOR_ACTIVITY evidence alone cannot satisfy paid claim...")
    vres = VerificationResult(
        candidate_id="REF_ACTIVITY_ONLY",
        target_url="https://github.com/org/popular-lib",
        verification_status=VERIFICATION_VERIFIED,
        opportunity_types=[OpportunityType.FRIENDLY_ONLY],
        legitimacy_score=9,
        evidences=[
            Evidence(
                evidence_type=EvidenceType.CONTRIBUTOR_ACTIVITY.value,
                source_kind="pr_metrics",
                extracted_claim="500 merged PRs, 95% merge rate",
                confidence=0.99,
                evidence_strength=EvidenceStrength.WEAK,
                supports_paid_claim=False,
            )
        ]
    )
    assert vres.is_confirmed_paid is False, "CONTRIBUTOR_ACTIVITY alone must not satisfy is_confirmed_paid"
    print("  -> Passed: CONTRIBUTOR_ACTIVITY alone rejected from confirming payment.")


# ── Case J: Issue Candidate Cannot Lossy Convert to MacroTargetData ───────────

def test_case_j_issue_candidate_conversion_contract():
    print("\n[CASE J] Issue Candidate conversion contract (rejects fake lossless roundtrip)...")
    issue_cand = Candidate(
        candidate_id="REF_ISSUE_999",
        candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner="owner/repo",
        repo_url="https://github.com/owner/repo",
        issue_number=999,
        issue_title="Fix race condition in thread pool",
        issue_url="https://github.com/owner/repo/issues/999",
        body_content="$500 reward via Algora for fixing this thread pool bug",
        activity=ActivityMetrics(comments_count=12),
        evidences=[
            Evidence(
                evidence_type=EvidenceType.EXPLICIT_REWARD.value,
                source_url="https://github.com/owner/repo/issues/999",
                source_kind="issue_body",
                extracted_claim="$500 reward via Algora",
                confidence=0.95,
                evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
                supports_paid_claim=True,
            )
        ],
        opportunity_types=[OpportunityType.ISSUE_BOUNTY],
    )

    # Calling to_macro_target must raise ValueError rather than silently dropping issue fields
    with pytest.raises(ValueError) as excinfo:
        issue_cand.to_macro_target()
    assert "CandidateKind.ISSUE" in str(excinfo.value)
    assert "cannot be converted" in str(excinfo.value)

    # Issue candidate must evaluate directly via evaluate_candidate_signals without error
    signals = _make_complete_positive_signals()
    signals.payout_platform = ChoiceResult("Algora")
    result = evaluate_candidate_signals(issue_cand, signals)
    assert result.candidate_kind == CandidateKind.ISSUE
    assert result.candidate_id == "REF_ISSUE_999"
    assert result.is_confirmed_paid is True
    assert OpportunityType.ISSUE_BOUNTY in result.opportunity_types
    print("  -> Passed: Issue candidate conversion raises explicit ValueError, and evaluates natively as Candidate.")


if __name__ == "__main__":
    test_case_a_partial_jev_response_never_verified()
    test_case_b_missing_externally_claimable_never_verified()
    test_case_c_generic_polar_url_not_confirmed_bounty()
    test_case_d_gitcoin_grant_is_grant_not_contributor_bounty()
    test_case_e_generic_security_md_is_not_security_bounty()
    test_case_f_monetary_security_md_is_security_bounty()
    test_case_g_discontinued_statement_overrides_old_bounty_url()
    test_case_h_negative_policy_blocks_confirmed_paid()
    test_case_i_contributor_activity_insufficient_for_paid()
    test_case_j_issue_candidate_conversion_contract()
    print("\n🎉 ALL 10 ADVERSARIAL HARDENING TEST CASES (A–J) PASSED!")
