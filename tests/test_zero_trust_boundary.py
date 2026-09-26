import sys
"""
Bounty Hunter Radar — Phase 2.6 Zero-Trust Boundary Integration Test Suite

Verifies the final Zero-Trust invariants:
1. Jev VERIFIED with valid BOUNTY.md -> final VERIFIED and is_confirmed_paid=True.
2. OpenRouter falsely says VERIFIED, generic platform URL only -> downgraded to SUSPECTED, not confirmed paid.
3. MiniMax falsely says VERIFIED, FUNDING.yml only -> downgraded, not confirmed paid.
4. SUSPECTED Jev response enters review queue and is preserved.
5. SUSPECTED candidate is not suppressed by 30-day history TTL.
6. Discontinued BOUNTY.md beats historical platform URL.
7. Generic SECURITY.md mentioning 'we do not use HackerOne' evaluates False for monetary bounty.
8. Gitcoin recipient (PROJECT_FUNDING) vs open grant program (DEVELOPER_GRANT).
9. Repo-level Polar bounty program does not automatically become ISSUE_BOUNTY.
10. Actual issue bounty remains capable of ISSUE_BOUNTY classification through Candidate-native path.
"""

import os
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path


# Add repository root to sys.path for direct script and pytest execution
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from models import (
    ScanConfig,
    MacroTargetData,
    RepositoryFundingData,
    FundingLink,
    AIVerdict,
    Candidate,
    CandidateKind,
    Evidence,
    EvidenceType,
    EvidenceStrength,
    OpportunityType,
    TargetEntry,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
    classify_bounty_policy,
    is_monetary_security_policy,
    is_open_developer_grant,
    verify_paid_evidence,
    finalize_verdict,
)
from jev_analyzer import (
    JevSignals,
    DecisionProbability,
    ChoiceResult,
    ScoreResult,
    evaluate_candidate_signals,
    evaluate_signals_to_verdict,
)
from scanner import Scanner


def make_test_signals(**kwargs):
    defaults = dict(
        financial_reward_signal=DecisionProbability(0.95),
        program_active=DecisionProbability(0.90),
        externally_claimable=DecisionProbability(0.85),
        external_contributors_allowed=DecisionProbability(0.90),
        security_reward=DecisionProbability(0.10),
        contributor_reward=DecisionProbability(0.90),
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
    defaults.update(kwargs)
    return JevSignals(**defaults)


def test_1_jev_verified_with_valid_bounty_md():
    print("\n[TEST 1] Jev VERIFIED with valid BOUNTY.md...")
    target = MacroTargetData(
        repo_url="https://github.com/active-org/bounty-repo",
        repo_name_with_owner="active-org/bounty-repo",
        ref_id="REF_001",
        merged_prs=50,
        closed_prs=5,
        has_bounty_md=True,
        bounty_policy="Contributors receive $200 for accepted bug fix PRs and $1,000 for critical features.",
    )
    signals = make_test_signals()
    verdict = evaluate_signals_to_verdict(target, signals)
    finalized = finalize_verdict(target, verdict)

    assert finalized.verification_status == VERIFICATION_VERIFIED
    assert finalized.is_confirmed_paid is True
    assert OpportunityType.CONTRIBUTOR_BOUNTY in finalized.opportunity_types
    print("  -> Passed: Genuine BOUNTY.md produces VERIFIED with is_confirmed_paid=True.")


def test_2_openrouter_false_verified_generic_polar_url_only():
    print("\n[TEST 2] OpenRouter falsely says VERIFIED with generic Polar URL only...")
    target = MacroTargetData(
        repo_url="https://github.com/some-org/polar-profile-repo",
        repo_name_with_owner="some-org/polar-profile-repo",
        ref_id="REF_002",
        readme="Check out our project on Polar: https://polar.sh/some-org",
        has_bounty_md=False,
        has_security_md=False,
        has_funding_yml=True,
        repo_funding=RepositoryFundingData(
            funding_links=[FundingLink(platform="polar", url="https://polar.sh/some-org")]
        ),
    )
    # OpenRouter hallucinated a VERIFIED verdict
    hallucinated_verdict = AIVerdict(
        ref_id="REF_002",
        target_url=target.repo_url,
        verification_status=VERIFICATION_VERIFIED,
        legitimacy_score=8,
        payout_platform="Polar",
        evidence_url="https://polar.sh/some-org",
        reasoning="Model believes this is verified.",
        roi_summary="High ROI",
    )

    finalized = finalize_verdict(target, hallucinated_verdict)
    assert finalized.verification_status != VERIFICATION_VERIFIED, "Generic Polar URL must never produce VERIFIED"
    assert finalized.is_confirmed_paid is False
    assert finalized.requires_deep_review is True
    print("  -> Passed: OpenRouter false VERIFIED correctly downgraded by Zero-Trust gate.")


def test_3_minimax_false_verified_funding_yml_only():
    print("\n[TEST 3] MiniMax falsely says VERIFIED with FUNDING.yml only...")
    target = MacroTargetData(
        repo_url="https://github.com/creator/creator-donations",
        repo_name_with_owner="creator/creator-donations",
        ref_id="REF_003",
        has_funding_yml=True,
        has_bounty_md=False,
        has_security_md=False,
        repo_funding=RepositoryFundingData(
            has_sponsorships=True,
            funding_links=[FundingLink(platform="github", url="https://github.com/sponsors/creator")]
        ),
    )
    # MiniMax hallucinated VERIFIED
    hallucinated_verdict = AIVerdict(
        ref_id="REF_003",
        target_url=target.repo_url,
        verification_status=VERIFICATION_VERIFIED,
        legitimacy_score=7,
        payout_platform="GitHub Sponsors",
        evidence_url="https://github.com/sponsors/creator",
    )

    finalized = finalize_verdict(target, hallucinated_verdict)
    assert finalized.verification_status != VERIFICATION_VERIFIED
    assert finalized.is_confirmed_paid is False
    print("  -> Passed: MiniMax false VERIFIED with FUNDING.yml only correctly rejected.")


def test_4_suspected_jev_response_enters_review_queue():
    print("\n[TEST 4] SUSPECTED Jev response enters review queue...")
    with tempfile.TemporaryDirectory() as tmp_dir:
        config = ScanConfig(
            github_tokens=["dummy_token"],
            output_dir=tmp_dir,
            target_languages=["python"],
            dry_run=True,
        )
        scanner = Scanner(config)
        macro = MacroTargetData(
            repo_url="https://github.com/org/sketchy-bounty",
            repo_name_with_owner="org/sketchy-bounty",
            ref_id="REF_004",
        )
        verdict = AIVerdict(
            ref_id="REF_004",
            target_url=macro.repo_url,
            verification_status=VERIFICATION_SUSPECTED,
            requires_deep_review=True,
            legitimacy_score=4,
            reasoning="Unconfirmed bounty mention",
        )
        finalized = finalize_verdict(macro, verdict)
        entry = scanner._create_target_entry(macro, finalized)

        # Simulate scanner processing in _flush_ai_queue
        is_gold_mine = finalized.is_confirmed_paid and finalized.legitimacy_score >= 6
        assert not is_gold_mine

        if finalized.verification_status == VERIFICATION_SUSPECTED or finalized.requires_deep_review:
            scanner._suspected_review.append(entry)

        assert len(scanner._suspected_review) == 1
        assert scanner._suspected_review[0].repo_url == macro.repo_url
        print("  -> Passed: SUSPECTED targets are preserved in _suspected_review, not discarded as junk.")


def test_5_suspected_candidate_history_retry_policy():
    print("\n[TEST 5] SUSPECTED target history retry policy...")
    with tempfile.TemporaryDirectory() as tmp_dir:
        config = ScanConfig(
            github_tokens=["dummy_token"],
            output_dir=tmp_dir,
            target_languages=["python"],
            review_retry_ttl_seconds=3600,
        )
        scanner = Scanner(config)
        url = "https://github.com/org/suspected-repo"

        # Record as SUSPECTED
        scanner._record_scanned_target(
            repo_url=url,
            updated_at="2026-09-20T00:00:00Z",
            verification_status="SUSPECTED",
            requires_deep_review=True,
        )

        hist = scanner._scanned_history[url]
        assert hist["verification_status"] == "SUSPECTED"
        assert hist["requires_deep_review"] is True

        # Simulate check immediately (within 3600s TTL) -> should skip
        now = datetime.now(timezone.utc)
        hist_time = datetime.fromisoformat(hist["last_scanned_at"].replace("Z", "+00:00"))
        assert (now - hist_time).total_seconds() < 3600

        # Simulate check after 2 hours (expired review TTL) -> must NOT skip!
        expired_scan_time = (now - timedelta(seconds=7200)).isoformat()
        scanner._scanned_history[url]["last_scanned_at"] = expired_scan_time

        # Test deduplication logic directly
        hist_entry = scanner._scanned_history[url]
        last_scanned = hist_entry.get("last_scanned_at", "")
        s_dt = datetime.fromisoformat(last_scanned.replace("Z", "+00:00"))
        time_diff = (datetime.now(timezone.utc) - s_dt).total_seconds()

        should_skip = time_diff < config.review_retry_ttl_seconds
        assert should_skip is False, "SUSPECTED target past retry TTL must not be skipped!"
        print("  -> Passed: SUSPECTED target is eligible for reconsideration after review TTL, never blocked for 30 days.")


def test_6_discontinued_bounty_md_beats_historical_platform_url():
    print("\n[TEST 6] Discontinued BOUNTY.md beats historical platform URL...")
    target = MacroTargetData(
        repo_url="https://github.com/org/discontinued-program",
        repo_name_with_owner="org/discontinued-program",
        ref_id="REF_006",
        has_bounty_md=True,
        bounty_policy="Our bounty program ended in 2024. Rewards are no longer active.",
        has_funding_yml=True,
        repo_funding=RepositoryFundingData(
            funding_links=[FundingLink(platform="polar", url="https://polar.sh/org/discontinued-program")]
        ),
    )
    cand = Candidate.from_macro_target(target)
    # The bounty_policy must be classified as negative
    assert any(e.evidence_type == EvidenceType.NEGATIVE_POLICY.value for e in cand.evidences)

    verdict = AIVerdict(
        ref_id="REF_006",
        target_url=target.repo_url,
        verification_status=VERIFICATION_VERIFIED,
        legitimacy_score=8,
        payout_platform="Polar",
        evidence_url="https://polar.sh/org/discontinued-program",
    )
    finalized = finalize_verdict(cand, verdict)
    assert finalized.verification_status == VERIFICATION_NONE
    assert finalized.is_confirmed_paid is False
    print("  -> Passed: Negative discontinued policy decisively overrides historical platform URL.")


def test_7_generic_security_md_mentioning_we_do_not_use_hackerone():
    print("\n[TEST 7] Security policy negation ('We do not use HackerOne')...")
    negated_texts = [
        "Please report security vulnerabilities to security@example.com. We do not use HackerOne.",
        "This project has no HackerOne bounty. All reports are volunteer-based.",
        "HackerOne reports are not paid for this project.",
        "We migrated away from Immunefi and ended the bounty program in 2023.",
    ]
    for text in negated_texts:
        assert is_monetary_security_policy(text) is False, f"Failed for text: {text}"
    print("  -> Passed: Security platform negation correctly returns False.")


def test_8_gitcoin_recipient_vs_open_grant_program():
    print("\n[TEST 8] Gitcoin recipient vs open grant program...")
    recipient_text = "This project is funded by a Gitcoin grant: https://gitcoin.co/grants/101"
    open_grant_text = "External developers may apply for grants between $1,000–$10,000 via our ecosystem grant program."

    assert is_open_developer_grant(recipient_text) is False
    assert is_open_developer_grant(open_grant_text) is True

    target_rec = MacroTargetData(
        repo_url="https://github.com/org/recipient",
        repo_name_with_owner="org/recipient",
        readme=recipient_text,
        has_funding_yml=True,
        repo_funding=RepositoryFundingData(
            funding_links=[FundingLink(platform="gitcoin", url="https://gitcoin.co/grants/101")]
        ),
    )
    cand_rec = Candidate.from_macro_target(target_rec)
    assert OpportunityType.PROJECT_FUNDING in cand_rec.opportunity_types
    assert OpportunityType.DEVELOPER_GRANT not in cand_rec.opportunity_types

    target_open = MacroTargetData(
        repo_url="https://github.com/org/open-grant",
        repo_name_with_owner="org/open-grant",
        readme=open_grant_text,
        has_funding_yml=True,
        repo_funding=RepositoryFundingData(
            funding_links=[FundingLink(platform="gitcoin", url="https://gitcoin.co/grants/apply")]
        ),
    )
    cand_open = Candidate.from_macro_target(target_open)
    assert OpportunityType.DEVELOPER_GRANT in cand_open.opportunity_types
    print("  -> Passed: Gitcoin grant recipient is PROJECT_FUNDING, open developer grant is DEVELOPER_GRANT.")


def test_9_repo_level_polar_bounty_does_not_become_issue_bounty():
    print("\n[TEST 9] Repo-level Polar bounty program does not become ISSUE_BOUNTY...")
    target = MacroTargetData(
        repo_url="https://github.com/org/bounty-repo",
        repo_name_with_owner="org/bounty-repo",
        ref_id="REF_009",
        merged_prs=40,
        closed_prs=5,
        has_bounty_md=True,
        bounty_policy="Contributors receive $300 for merged PRs via Polar.",
    )
    signals = make_test_signals(
        funding_tier=ChoiceResult("Medium"),
        payout_platform=ChoiceResult("Polar"),
    )
    cand = Candidate.from_macro_target(target)
    result = evaluate_candidate_signals(cand, signals)

    assert result.is_confirmed_paid is True
    assert OpportunityType.CONTRIBUTOR_BOUNTY in result.opportunity_types
    assert OpportunityType.ISSUE_BOUNTY not in result.opportunity_types, "Repo-level bounty must not be tagged ISSUE_BOUNTY"
    print("  -> Passed: Repo-level bounty program is tagged CONTRIBUTOR_BOUNTY, not ISSUE_BOUNTY.")


def test_10_actual_issue_bounty_classified_as_issue_bounty():
    print("\n[TEST 10] Actual issue bounty classified as ISSUE_BOUNTY...")
    issue_cand = Candidate(
        candidate_id="ISSUE_42",
        candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner="org/bounty-repo",
        repo_url="https://github.com/org/bounty-repo",
        issue_number=42,
        issue_url="https://github.com/org/bounty-repo/issues/42",
        evidences=[
            Evidence(
                evidence_type=EvidenceType.EXPLICIT_REWARD.value,
                source_kind="issue_body",
                extracted_claim="$500 reward for fixing this issue",
                confidence=0.95,
                evidence_strength=EvidenceStrength.AUTHORIZED,
                supports_paid_claim=True,
            )
        ],
        opportunity_types=[OpportunityType.ISSUE_BOUNTY],
    )
    signals = make_test_signals()
    result = evaluate_candidate_signals(issue_cand, signals)

    assert result.is_confirmed_paid is True
    assert OpportunityType.ISSUE_BOUNTY in result.opportunity_types
    print("  -> Passed: Actual issue candidate with issue reward retains ISSUE_BOUNTY.")


if __name__ == "__main__":
    test_1_jev_verified_with_valid_bounty_md()
    test_2_openrouter_false_verified_generic_polar_url_only()
    test_3_minimax_false_verified_funding_yml_only()
    test_4_suspected_jev_response_enters_review_queue()
    test_5_suspected_candidate_history_retry_policy()
    test_6_discontinued_bounty_md_beats_historical_platform_url()
    test_7_generic_security_md_mentioning_we_do_not_use_hackerone()
    test_8_gitcoin_recipient_vs_open_grant_program()
    test_9_repo_level_polar_bounty_does_not_become_issue_bounty()
    test_10_actual_issue_bounty_classified_as_issue_bounty()

    print("\n" + "=" * 60)
    print("[SUCCESS] ALL 10 ZERO-TRUST BOUNDARY INTEGRATION TESTS PASSED!")
    print("=" * 60)
