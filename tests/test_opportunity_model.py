from pathlib import Path
import os
import sys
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
    ScanConfig,
    MacroTargetData,
    RepositoryFundingData,
    FundingLink,
    AIVerdict,
    OpportunityType,
    EvidenceType,
    Evidence,
    EvidenceStrength,
    CandidateKind,
    ActivityMetrics,
    OpportunitySignals,
    Candidate,
    VerificationResult,
    VERIFICATION_VERIFIED,
    VERIFICATION_NONE,
    VERIFICATION_SUSPECTED,
)
from jev_analyzer import (
    JevAnalyzer,
    JevSignals,
    DecisionProbability,
    ChoiceResult,
    ScoreResult,
    evaluate_signals_to_verdict,
    evaluate_candidate_signals,
)


def test_opportunity_type_enum():
    print("[TEST 1] Testing OpportunityType enum and multi-type assignment...")
    types = [
        OpportunityType.ISSUE_BOUNTY,
        OpportunityType.CONTRIBUTOR_BOUNTY,
        OpportunityType.PAID_PR,
        OpportunityType.DEVELOPER_GRANT,
        OpportunityType.SECURITY_BOUNTY,
        OpportunityType.PROJECT_FUNDING,
        OpportunityType.FRIENDLY_ONLY,
    ]
    assert len(types) == 7
    assert OpportunityType.ISSUE_BOUNTY.value == "issue_bounty"
    assert OpportunityType.PROJECT_FUNDING.value == "project_funding"

    # A candidate can have multiple opportunity types
    multi_types = [
        OpportunityType.ISSUE_BOUNTY,
        OpportunityType.CONTRIBUTOR_BOUNTY,
        OpportunityType.DEVELOPER_GRANT,
    ]
    assert len(multi_types) == 3
    print("  -> OpportunityType enum and multi-type assignment validated.")


def test_evidence_model():
    print("[TEST 2] Testing structured Evidence model...")
    # 1. Platform link evidence
    ev1 = Evidence(
        evidence_type=EvidenceType.PLATFORM_LINK.value,
        source_url="https://polar.sh/org/repo",
        source_kind="readme",
        actor="maintainer",
        actor_association="OWNER",
        timestamp="2026-03-01T12:00:00Z",
        extracted_claim="We pay cash for bounty issues on Polar.sh",
        confidence=0.95,
    )
    assert ev1.evidence_type == "platform_link"
    assert ev1.confidence == 0.95
    assert ev1.actor_association == "OWNER"

    # 2. Bounty command from bot/maintainer
    ev2 = Evidence(
        evidence_type=EvidenceType.BOUNTY_COMMAND.value,
        source_url="https://github.com/org/repo/issues/42#issuecomment-123",
        source_kind="issue_comment",
        actor="algora-bot",
        actor_association="BOT",
        extracted_claim="/bounty $250 awarded to @contributor",
        confidence=1.0,
    )
    assert ev2.actor == "algora-bot"
    assert ev2.actor_association == "BOT"

    # 3. Negative policy evidence
    ev3 = Evidence(
        evidence_type=EvidenceType.NEGATIVE_POLICY.value,
        source_kind="contributing_guide",
        extracted_claim="We do not offer cash bounties. PRs are volunteer only.",
        confidence=0.98,
    )
    assert ev3.source_url is None
    assert ev3.confidence == 0.98
    print("  -> Structured Evidence model validated across varied source kinds.")


def test_candidate_repo_and_issue_representation():
    print("[TEST 3] Testing Candidate structure for both REPO and ISSUE candidates...")
    
    # 1. Repository candidate
    repo_cand = Candidate(
        candidate_id="REF_REPO_001",
        candidate_kind=CandidateKind.REPO,
        repo_name_with_owner="polarsource/polar",
        repo_url="https://github.com/polarsource/polar",
        language="TypeScript",
        description="Fund open source software",
        body_content="README: Bounties available at https://polar.sh/polarsource/polar",
        activity=ActivityMetrics(
            stars=8500,
            merged_prs=120,
            closed_prs=20,
        ),
        evidences=[
            Evidence(
                evidence_type=EvidenceType.PLATFORM_LINK.value,
                source_url="https://polar.sh/polarsource/polar",
                source_kind="readme",
                extracted_claim="Polar bounty link in README",
                confidence=0.95,
            )
        ],
        opportunity_types=[OpportunityType.CONTRIBUTOR_BOUNTY, OpportunityType.ISSUE_BOUNTY],
    )
    assert repo_cand.candidate_kind == CandidateKind.REPO
    assert repo_cand.activity.merge_rate > 0.80
    assert repo_cand.issue_number is None

    # 2. Issue candidate
    issue_cand = Candidate(
        candidate_id="REF_ISSUE_042",
        candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner="polarsource/polar",
        repo_url="https://github.com/polarsource/polar",
        issue_number=42,
        issue_title="Implement OAuth2 Token Refresh Flow",
        issue_url="https://github.com/polarsource/polar/issues/42",
        language="TypeScript",
        description="Issue #42",
        body_content="Fix this bug for a $300 bounty via Polar.sh",
        activity=ActivityMetrics(
            comments_count=8,
            stars=8500,
        ),
        evidences=[
            Evidence(
                evidence_type=EvidenceType.EXPLICIT_REWARD.value,
                source_url="https://github.com/polarsource/polar/issues/42",
                source_kind="issue_body",
                extracted_claim="$300 bounty via Polar.sh",
                confidence=0.95,
            )
        ],
        opportunity_types=[OpportunityType.ISSUE_BOUNTY],
    )
    assert issue_cand.candidate_kind == CandidateKind.ISSUE
    assert issue_cand.issue_number == 42
    assert issue_cand.issue_url == "https://github.com/polarsource/polar/issues/42"
    print("  -> Normalized Candidate correctly models both repos and issues.")


def test_critical_distinction_funding_yml_vs_contributor_reward():
    print("[TEST 4] Testing critical distinction: FUNDING.yml alone must NEVER prove contributor compensation...")
    
    # Target that has ONLY maintainer sponsorship via FUNDING.yml
    donation_target = MacroTargetData(
        repo_url="https://github.com/creator/awesome-lib",
        repo_name_with_owner="creator/awesome-lib",
        ref_id="REF_DONATION",
        merged_prs=50,
        closed_prs=10,
        has_funding_yml=True,
        repo_funding=RepositoryFundingData(
            has_sponsorships=True,
            funding_links=[
                FundingLink(platform="github", url="https://github.com/sponsors/creator"),
                FundingLink(platform="patreon", url="https://patreon.com/creator"),
            ]
        ),
        readme="Support me on GitHub Sponsors! Volunteer pull requests welcome.",
    )

    # 1. Convert to Candidate
    cand = Candidate.from_macro_target(donation_target)
    assert OpportunityType.PROJECT_FUNDING in cand.opportunity_types
    assert OpportunityType.CONTRIBUTOR_BOUNTY not in cand.opportunity_types
    assert OpportunityType.ISSUE_BOUNTY not in cand.opportunity_types

    # Ensure all evidences are FUNDING_ONLY
    for ev in cand.evidences:
        assert ev.evidence_type == EvidenceType.FUNDING_ONLY.value

    # 2. Evaluate with JevSignals (project_funding_only is high)
    signals = JevSignals(
        financial_reward_signal=DecisionProbability(0.20),
        program_active=DecisionProbability(0.80),
        externally_claimable=DecisionProbability(0.05),
        external_contributors_allowed=DecisionProbability(0.90),
        security_reward=DecisionProbability(0.01),
        contributor_reward=DecisionProbability(0.02),
        project_funding_only=DecisionProbability(0.95),
        reward_non_monetary=DecisionProbability(0.01),
        program_discontinued=DecisionProbability(0.01),
        ai_contribution_policy=ChoiceResult("Neutral"),
        evidence_strength=ScoreResult(0.0, "None"),
        maintainer_friendliness=ScoreResult(2.0, "Welcoming"),
        payout_platform=ChoiceResult("None"),
        funding_tier=ChoiceResult("Unknown"),
        raw_answers={},
        is_malformed=False,
    )

    result = evaluate_candidate_signals(cand, signals)
    assert result.verification_status == VERIFICATION_NONE
    assert result.has_project_funding_only is True
    assert result.is_confirmed_paid is False
    assert OpportunityType.PROJECT_FUNDING in result.opportunity_types
    assert OpportunityType.CONTRIBUTOR_BOUNTY not in result.opportunity_types
    print("  -> Verified: FUNDING.yml alone produces PROJECT_FUNDING, never confirmed contributor paid.")


def test_positive_contributor_and_issue_bounty_verification():
    print("[TEST 5] Testing positive confirmed contributor and issue bounty...")
    
    # Target with explicit Polar bounty
    bounty_target = MacroTargetData(
        repo_url="https://github.com/polarsource/polar",
        repo_name_with_owner="polarsource/polar",
        ref_id="REF_POLAR",
        merged_prs=40,
        closed_prs=5,
        has_bounty_md=True,
        bounty_policy="We offer contributor bounties on all issues labeled 'bounty' via Polar.sh.",
        repo_funding=RepositoryFundingData(
            has_sponsorships=True,
            funding_links=[
                FundingLink(platform="polar", url="https://polar.sh/polarsource/polar")
            ]
        ),
        readme="Check bounties at https://polar.sh/polarsource/polar",
    )

    cand = Candidate.from_macro_target(bounty_target)
    assert OpportunityType.CONTRIBUTOR_BOUNTY in cand.opportunity_types

    signals = JevSignals(
        financial_reward_signal=DecisionProbability(0.96),
        program_active=DecisionProbability(0.94),
        externally_claimable=DecisionProbability(0.90),
        external_contributors_allowed=DecisionProbability(0.95),
        security_reward=DecisionProbability(0.10),
        contributor_reward=DecisionProbability(0.95),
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

    result = evaluate_candidate_signals(cand, signals)
    assert result.verification_status == VERIFICATION_VERIFIED
    assert result.is_confirmed_paid is True
    assert OpportunityType.CONTRIBUTOR_BOUNTY in result.opportunity_types
    # Phase 2.6 Task 6: repo-level bounty must NOT be ISSUE_BOUNTY
    assert OpportunityType.ISSUE_BOUNTY not in result.opportunity_types, "Repo-level bounty must not be tagged ISSUE_BOUNTY without issue evidence"
    assert len(result.evidences) >= 2

    # Now verify that an actual issue candidate gets ISSUE_BOUNTY
    issue_cand = Candidate(
        candidate_id="ISSUE_101",
        candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner="polarsource/polar",
        repo_url="https://github.com/polarsource/polar",
        issue_number=101,
        issue_url="https://github.com/polarsource/polar/issues/101",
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
    issue_result = evaluate_candidate_signals(issue_cand, signals)
    assert OpportunityType.ISSUE_BOUNTY in issue_result.opportunity_types
    assert issue_result.is_confirmed_paid is True

    # Check evidence types
    ev_types = [e.evidence_type for e in result.evidences]
    assert EvidenceType.PLATFORM_LINK.value in ev_types
    assert EvidenceType.PAYOUT_POLICY.value in ev_types
    print("  -> Positive bounty verified with rich Evidence objects and confirmed paid status.")


def test_candidate_bidirectional_conversion():
    print("[TEST 6] Testing bidirectional conversion MacroTargetData <-> Candidate...")
    original = MacroTargetData(
        repo_url="https://github.com/test-org/test-repo",
        repo_name_with_owner="test-org/test-repo",
        ref_id="REF_CONV_01",
        description="Conversion test repo",
        readme="Hello world",
        language="Python",
        stars=450,
        merged_prs=30,
        closed_prs=5,
        has_bounty_md=True,
        bounty_policy="Policy statement for PRs",
    )

    # 1. MacroTargetData -> Candidate
    cand = Candidate.from_macro_target(original)
    assert cand.candidate_id == "REF_CONV_01"
    assert cand.repo_name_with_owner == "test-org/test-repo"
    assert cand.activity.stars == 450
    assert cand.activity.merged_prs == 30

    # 2. Candidate -> MacroTargetData
    restored = cand.to_macro_target()
    assert restored.repo_url == original.repo_url
    assert restored.repo_name_with_owner == original.repo_name_with_owner
    assert restored.ref_id == original.ref_id
    assert restored.has_bounty_md is True
    assert restored.bounty_policy == "Policy statement for PRs"
    print("  -> Bidirectional conversion MacroTargetData <-> Candidate lossless and verified.")


def test_verification_result_ai_verdict_interop():
    print("[TEST 7] Testing VerificationResult <-> AIVerdict interop...")
    verdict = AIVerdict(
        ref_id="REF_INTEROP",
        target_url="https://github.com/org/repo",
        entry_type="repo",
        verification_status=VERIFICATION_VERIFIED,
        payout_platform="Algora",
        evidence_url="https://console.algora.io/org/repo",
        legitimacy_score=9,
        friendliness_score=8,
        funding_scale="medium",
        roi_summary="High ROI",
        reasoning="Algora payouts verified with active bounties",
        opportunity_types=[OpportunityType.ISSUE_BOUNTY, OpportunityType.CONTRIBUTOR_BOUNTY],
        evidences=[
            Evidence(
                evidence_type=EvidenceType.BOUNTY_COMMAND.value,
                source_url="https://console.algora.io/org/repo",
                source_kind="issue_comment",
                extracted_claim="/bounty $250 awarded via Algora",
                confidence=0.95,
                evidence_strength=EvidenceStrength.AUTHORIZED,
                supports_paid_claim=True,
            )
        ],
    )

    # 1. AIVerdict -> VerificationResult
    vres = VerificationResult.from_ai_verdict(verdict)
    assert vres.candidate_id == "REF_INTEROP"
    assert vres.verification_status == VERIFICATION_VERIFIED
    assert vres.is_confirmed_paid is True
    assert OpportunityType.ISSUE_BOUNTY in vres.opportunity_types

    # 2. VerificationResult -> AIVerdict
    v_back = vres.to_ai_verdict()
    assert v_back.ref_id == verdict.ref_id
    assert v_back.verification_status == verdict.verification_status
    assert v_back.payout_platform == verdict.payout_platform
    assert v_back.evidence_url == verdict.evidence_url
    assert len(v_back.opportunity_types) == 2
    assert len(v_back.evidences) == 1
    print("  -> VerificationResult <-> AIVerdict bidirectional interop fully verified.")


if __name__ == "__main__":
    test_opportunity_type_enum()
    test_evidence_model()
    test_candidate_repo_and_issue_representation()
    test_critical_distinction_funding_yml_vs_contributor_reward()
    test_positive_contributor_and_issue_bounty_verification()
    test_candidate_bidirectional_conversion()
    test_verification_result_ai_verdict_interop()
    print("\n🎉 ALL 7 OPPORTUNITY DOMAIN MODEL TESTS PASSED SUCCESSFULLY!")
