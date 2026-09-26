import sys
from pathlib import Path
"""
Test Suite: Phase 3A Candidate-Native Discovery Foundation
Covers Tests A through L:
  - Test A: Repository identity merging by repo_node_id
  - Test B: Issue identity preservation (repo#10 != repo#11)
  - Test C: Multi-channel provenance merge
  - Test D: Evidence preservation during merge
  - Test E: MacroRepositoryDiscoveryChannel conversion to Candidate
  - Test F: Issue-native candidate flow (never MacroTargetData)
  - Test G: Production history retry helper (should_skip_candidate)
  - Test H: Candidate prefilter isolates repo PR thresholds from issue candidates
  - Test I: Unmatched AI provider verdicts fail closed (never raw VERIFIED)
  - Test J: Bounty policy volunteer-only / reputation points do not produce paid claim
  - Test K: Security historical platform URL + no monetary rewards returns False
  - Test L: Legacy regression test for discovery channel abstraction
"""

import tempfile
import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock


# Add repository root to sys.path for direct script and pytest execution
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from models import (
    Candidate,
    CandidateKind,
    DiscoveryProvenance,
    Evidence,
    EvidenceType,
    EvidenceStrength,
    OpportunityType,
    OpportunitySignals,
    ActivityMetrics,
    MacroTargetData,
    RepositoryFundingData,
    FundingLink,
    AIVerdict,
    ScanConfig,
    classify_bounty_policy,
    is_monetary_security_policy,
)
from discovery import (
    DiscoveryBatch,
    DiscoveryChannel,
    DiscoveryContext,
    CandidateUnion,
    MacroRepositoryDiscoveryChannel,
    NullIssueDiscoveryChannel,
    should_skip_candidate,
    prefilter_candidate,
)
from ai_orchestrator import AIOrchestrator
from scanner import Scanner
from jev_analyzer import evaluate_candidate_signals, DecisionProbability, ChoiceResult, ScoreResult, JevSignals


def test_a_repository_identity_merge():
    print("\n[TEST A] Repository identity: Two discoveries of same node ID merge into one Candidate...")
    cand1 = Candidate(
        candidate_id="REF_1",
        candidate_kind=CandidateKind.REPO,
        repo_name_with_owner="owner/repo",
        repo_url="https://github.com/owner/repo",
        repo_node_id="MDEwOlJlcG9zaXRvcnkxMjM=",
        discovery_provenance=[
            DiscoveryProvenance(channel="macro_repository", query_family="family_1", discovered_at="2026-09-22T00:00:00Z")
        ]
    )
    cand2 = Candidate(
        candidate_id="REF_2",
        candidate_kind=CandidateKind.REPO,
        repo_name_with_owner="owner/repo",
        repo_url="https://github.com/owner/repo",
        repo_node_id="MDEwOlJlcG9zaXRvcnkxMjM=",
        discovery_provenance=[
            DiscoveryProvenance(channel="polar_platform", query_family="family_2", discovered_at="2026-09-22T01:00:00Z")
        ]
    )

    union = CandidateUnion()
    union.add(cand1)
    union.add(cand2)

    assert len(union) == 1, f"Expected 1 merged candidate, got {len(union)}"
    merged = union.values()[0]
    assert merged.canonical_id == "github:repo:MDEwOlJlcG9zaXRvcnkxMjM="
    assert len(merged.discovery_provenance) == 2
    print("  -> Passed: Repos with identical node ID merged into single Candidate with combined provenance.")


def test_b_issue_identity_distinct():
    print("\n[TEST B] Issue identity: Two different issues from same repo remain two candidates...")
    issue1 = Candidate(
        candidate_id="ISS_1",
        candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner="owner/repo",
        repo_url="https://github.com/owner/repo",
        repo_node_id="MDEwOlJlcG9zaXRvcnkxMjM=",
        issue_node_id="MDExOlB1bGxSZXF1ZXN0MTA=",
        issue_number=10,
        issue_url="https://github.com/owner/repo/issues/10",
        issue_title="Bugfix 10",
    )
    issue2 = Candidate(
        candidate_id="ISS_2",
        candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner="owner/repo",
        repo_url="https://github.com/owner/repo",
        repo_node_id="MDEwOlJlcG9zaXRvcnkxMjM=",
        issue_node_id="MDExOlB1bGxSZXF1ZXN0MTE=",
        issue_number=11,
        issue_url="https://github.com/owner/repo/issues/11",
        issue_title="Bugfix 11",
    )

    union = CandidateUnion()
    union.add(issue1)
    union.add(issue2)

    assert len(union) == 2, f"Expected 2 distinct issues, got {len(union)}"
    assert issue1.canonical_id == "github:issue:MDExOlB1bGxSZXF1ZXN0MTA="
    assert issue2.canonical_id == "github:issue:MDExOlB1bGxSZXF1ZXN0MTE="
    assert issue1.canonical_id != issue2.canonical_id
    print("  -> Passed: Issues #10 and #11 remain distinct entities in CandidateUnion.")


def test_c_provenance_merge():
    print("\n[TEST C] Provenance merge: Same candidate found by two channels retains both provenance records...")
    cand1 = Candidate(
        candidate_id="REF_1",
        repo_name_with_owner="org/cool-project",
        repo_url="https://github.com/org/cool-project",
        repo_node_id="NODE_COOL",
        discovery_provenance=[
            DiscoveryProvenance(
                channel="macro_repository",
                query_family="ecosystem_shards",
                query="lang:python stars:100..200",
                discovered_at="2026-09-22T00:00:00Z",
            )
        ]
    )
    cand2 = Candidate(
        candidate_id="REF_1_REPEAT",
        repo_name_with_owner="org/cool-project",
        repo_url="https://github.com/org/cool-project",
        repo_node_id="NODE_COOL",
        discovery_provenance=[
            DiscoveryProvenance(
                channel="security_channel",
                query_family="security_bounties",
                query="security policy bounty",
                discovered_at="2026-09-22T02:00:00Z",
            )
        ]
    )

    union = CandidateUnion()
    union.extend([cand1, cand2])

    assert len(union) == 1
    merged = union.values()[0]
    channels = {p.channel for p in merged.discovery_provenance}
    assert channels == {"macro_repository", "security_channel"}
    print("  -> Passed: Both provenance channels preserved without overwriting.")


def test_d_evidence_merge():
    print("\n[TEST D] Evidence merge: Evidence from multiple channels survives deduplication...")
    ev1 = Evidence(
        evidence_type=EvidenceType.PLATFORM_LINK.value,
        source_kind="funding_links",
        source_url="https://polar.sh/org/cool-project",
        extracted_claim="Polar profile link",
        confidence=0.85,
        supports_paid_claim=False,
    )
    ev2 = Evidence(
        evidence_type=EvidenceType.PAYOUT_POLICY.value,
        source_kind="bounty_md",
        extracted_claim="We pay $100 per merged PR via Polar",
        confidence=0.95,
        supports_paid_claim=True,
    )

    c1 = Candidate(
        candidate_id="C1",
        repo_name_with_owner="org/cool",
        repo_url="https://github.com/org/cool",
        evidences=[ev1],
        opportunity_types=[OpportunityType.PROJECT_FUNDING],
    )
    c2 = Candidate(
        candidate_id="C2",
        repo_name_with_owner="org/cool",
        repo_url="https://github.com/org/cool",
        evidences=[ev2],
        opportunity_types=[OpportunityType.CONTRIBUTOR_BOUNTY],
    )

    union = CandidateUnion()
    union.extend([c1, c2])

    assert len(union) == 1
    merged = union.values()[0]
    assert len(merged.evidences) == 2
    assert any(e.supports_paid_claim for e in merged.evidences)
    assert set(merged.opportunity_types) == {OpportunityType.PROJECT_FUNDING, OpportunityType.CONTRIBUTOR_BOUNTY}
    print("  -> Passed: Evidences and opportunity types properly united without data loss.")


def test_e_macro_repository_discovery_channel():
    print("\n[TEST E] MacroRepositoryDiscoveryChannel converts MacroTargetData to Candidate...")
    mock_github = MagicMock()
    mock_macro = MacroTargetData(
        repo_url="https://github.com/org/macro-repo",
        repo_name_with_owner="org/macro-repo",
        repo_node_id="NODE_MACRO_001",
        ref_id="REF_MACRO",
        stars=300,
        merged_prs=50,
        closed_prs=10,
        has_bounty_md=True,
        bounty_policy="Paid bounties up to $500 per bugfix via Polar.",
    )
    mock_github.search_macro_ecosystems.return_value = [mock_macro]

    channel = MacroRepositoryDiscoveryChannel(mock_github)
    context = DiscoveryContext(
        channel_name="macro_repository",
        query_family="ecosystem_shards",
        language="python",
        star_min=100,
        star_max=500,
    )
    candidates = channel.discover(context).candidates

    assert len(candidates) == 1
    cand = candidates[0]
    assert isinstance(cand, Candidate)
    assert cand.candidate_kind == CandidateKind.REPO
    assert cand.repo_node_id == "NODE_MACRO_001"
    assert cand.canonical_id == "github:repo:NODE_MACRO_001"
    assert len(cand.discovery_provenance) == 1
    assert cand.discovery_provenance[0].channel == "macro_repository"
    print("  -> Passed: MacroRepositoryDiscoveryChannel cleanly converted MacroTargetData into Candidate.")


def test_f_issue_native_candidate_bypasses_macro_data():
    print("\n[TEST F] Issue-native candidate flows through CandidateUnion without MacroTargetData conversion...")
    issue_cand = Candidate(
        candidate_id="ISSUE_TEST_99",
        candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner="org/bounty-repo",
        repo_url="https://github.com/org/bounty-repo",
        issue_node_id="NODE_ISS_99",
        issue_number=99,
        issue_title="Fix Memory Leak",
        issue_url="https://github.com/org/bounty-repo/issues/99",
        body_content="Solve this memory leak. Payout: $250 via Polar.",
        evidences=[
            Evidence(
                evidence_type=EvidenceType.EXPLICIT_REWARD.value,
                source_kind="issue_body",
                source_url="https://github.com/org/bounty-repo/issues/99",
                extracted_claim="$250 cash reward for resolving this issue",
                confidence=0.95,
                supports_paid_claim=True,
            )
        ],
        opportunity_types=[OpportunityType.ISSUE_BOUNTY],
    )

    channel = NullIssueDiscoveryChannel([issue_cand])
    context = DiscoveryContext(channel_name="test_issue_channel")
    discovered = channel.discover(context).candidates

    assert len(discovered) == 1
    c = discovered[0]
    assert c.candidate_kind == CandidateKind.ISSUE
    assert c.canonical_id == "github:issue:NODE_ISS_99"

    # Enforce contract: Issue candidate cannot be converted to MacroTargetData
    with pytest.raises(ValueError, match="CandidateKind.ISSUE"):
        c.to_macro_target()

    # Evaluates directly in JEV analyzer without conversion
    test_signals = JevSignals(
        financial_reward_signal=DecisionProbability(0.95),
        program_active=DecisionProbability(0.90),
        externally_claimable=DecisionProbability(0.85),
        external_contributors_allowed=DecisionProbability(0.90),
        security_reward=DecisionProbability(0.05),
        contributor_reward=DecisionProbability(0.95),
        project_funding_only=DecisionProbability(0.01),
        reward_non_monetary=DecisionProbability(0.01),
        program_discontinued=DecisionProbability(0.01),
        ai_contribution_policy=ChoiceResult("Welcoming"),
        evidence_strength=ScoreResult(3.0, "Strong"),
        maintainer_friendliness=ScoreResult(3.0, "Exemplary"),
        payout_platform=ChoiceResult("Polar"),
        funding_tier=ChoiceResult("Medium"),
    )
    result = evaluate_candidate_signals(c, test_signals)
    assert result.candidate_kind == CandidateKind.ISSUE
    assert result.is_confirmed_paid is True
    print("  -> Passed: Issue candidate flows natively through pipeline and rejects MacroTargetData conversion.")


def test_g_history_policy_helper():
    print("\n[TEST G] Production history skip decision helper (should_skip_candidate)...")
    history = {}
    now = datetime.now(timezone.utc)

    # 1. Never seen candidate -> should NOT skip
    assert should_skip_candidate("https://github.com/org/new-repo", history) is False

    # 2. SUSPECTED candidate within review TTL (3600s) -> should skip
    suspected_url = "https://github.com/org/suspected-repo"
    history[suspected_url] = {
        "verification_status": "SUSPECTED",
        "requires_deep_review": True,
        "last_scanned_at": now.isoformat(),
        "updated_at": "2026-09-20T00:00:00Z",
    }
    assert should_skip_candidate(suspected_url, history, review_retry_ttl_seconds=3600) is True

    # 3. SUSPECTED candidate past review TTL (7200s ago) -> should NOT skip
    expired_time = (now - timedelta(seconds=7200)).isoformat()
    history[suspected_url]["last_scanned_at"] = expired_time
    assert should_skip_candidate(suspected_url, history, review_retry_ttl_seconds=3600) is False

    # 4. Normal candidate scanned recently (no updates) -> should skip
    normal_url = "https://github.com/org/normal-repo"
    history[normal_url] = {
        "verification_status": "NONE",
        "requires_deep_review": False,
        "updated_at": "2026-09-01T00:00:00Z",
        "last_scanned_at": now.isoformat(),
    }
    cand = Candidate(
        candidate_id="NORM",
        repo_name_with_owner="org/normal-repo",
        repo_url=normal_url,
        activity=ActivityMetrics(updated_at="2026-09-01T00:00:00Z"),
    )
    assert should_skip_candidate(cand, history) is True

    # 5. Normal candidate updated significantly -> should NOT skip
    cand_updated = Candidate(
        candidate_id="NORM",
        repo_name_with_owner="org/normal-repo",
        repo_url=normal_url,
        activity=ActivityMetrics(updated_at="2026-10-15T00:00:00Z"),
    )
    assert should_skip_candidate(cand_updated, history) is False
    print("  -> Passed: should_skip_candidate accurately enforces SUSPECTED review TTL and update diffs.")


def test_h_repo_hard_filter_isolation():
    print("\n[TEST H] Repo hard filter isolation: Issue candidate is NOT rejected by repo PR threshold...")
    # Repo candidate with 5 merged PRs (fails repo threshold of 100 or 15)
    repo_cand = Candidate(
        candidate_id="REPO_1",
        candidate_kind=CandidateKind.REPO,
        repo_name_with_owner="org/low-activity-repo",
        repo_url="https://github.com/org/low-activity-repo",
        activity=ActivityMetrics(stars=10, merged_prs=5, closed_prs=1),
    )
    passed_repo, reason_repo = prefilter_candidate(repo_cand)
    assert passed_repo is False
    assert "Low community activity" in reason_repo

    # Issue candidate with 5 merged PRs (repo metric must be ignored for issues!)
    issue_cand = Candidate(
        candidate_id="ISSUE_1",
        candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner="org/low-activity-repo",
        repo_url="https://github.com/org/low-activity-repo",
        issue_number=42,
        issue_url="https://github.com/org/low-activity-repo/issues/42",
        activity=ActivityMetrics(stars=10, merged_prs=5, closed_prs=1),
    )
    passed_issue, reason_issue = prefilter_candidate(issue_cand)
    assert passed_issue is True, f"Issue candidate must not be rejected by repo PR threshold! Reason: {reason_issue}"
    print("  -> Passed: Issue candidate passed prefilters while repo candidate was rejected by PR threshold.")


def test_i_unmatched_provider_verdict_fails_closed():
    print("\n[TEST I] Unmatched provider verdict: Fails closed and never returns raw VERIFIED...")
    config = ScanConfig(github_tokens=["test"], target_languages=["python"], llm_provider="jev", openrouter_api_key="test-key")
    orchestrator = AIOrchestrator(config)

    # Mock the underlying analyzer
    mock_analyzer = MagicMock()
    hallucinated_verdict = AIVerdict(
        ref_id="HALLUCINATED_999",
        target_url="https://github.com/phantom/phantom-project",
        verification_status="VERIFIED",
        legitimacy_score=10,
        is_confirmed_paid=True,
        requires_deep_review=False,
        reasoning="Hallucinated confirmation for target not in batch.",
    )
    mock_analyzer.analyze_batch.return_value = [hallucinated_verdict]
    orchestrator.jev = mock_analyzer

    real_target = MacroTargetData(
        repo_url="https://github.com/real/real-target",
        repo_name_with_owner="real/real-target",
        ref_id="REF_001",
    )

    results = orchestrator.analyze_batch([real_target])
    assert len(results) == 1
    safe_verdict = results[0]
    assert safe_verdict.verification_status == "SUSPECTED", f"Expected SUSPECTED, got {safe_verdict.verification_status}"
    assert safe_verdict.is_confirmed_paid is False
    assert safe_verdict.requires_deep_review is True
    assert "[UNMATCHED TARGET]" in safe_verdict.reasoning
    print("  -> Passed: Unmatched AI verdict cleanly converted to safe fail-closed SUSPECTED record.")


def test_j_bounty_policy_volunteer_only_adversarial():
    print("\n[TEST J] Bounty policy adversarial checks: Non-cash / volunteer statements do not produce paid evidence...")
    adversarial_policies = [
        "Bounty issues are volunteer-only.",
        "Contributors receive community points for resolving issues.",
        "Rewards are reputation badges.",
        "We recognize contributors who solve bounty-tagged issues.",
        "Pull requests may receive non-cash rewards.",
        "No cash payouts are provided.",
        "Bounty program ended in 2023.",
        "Swag only (t-shirts and stickers) for resolving issues.",
    ]

    for policy in adversarial_policies:
        ev_type, sup_paid, conf, expl = classify_bounty_policy(policy)
        assert sup_paid is False, f"Adversarial policy unexpectedly produced paid evidence: '{policy}'"

    # Positive policy with explicit money must still pass
    pos_policy = "Contributors who solve issues receive a $250 cash payout via Polar."
    ev_type, sup_paid, conf, expl = classify_bounty_policy(pos_policy)
    assert sup_paid is True
    print("  -> Passed: All 8 non-cash adversarial policies safely rejected from paid claim.")


def test_k_security_historical_url_adversarial():
    print("\n[TEST K] Security policy negative precedence: Historical URLs and unpaid policies return False...")
    adversarial_security = [
        "See https://hackerone.com/example for historical information. No monetary rewards are offered.",
        "This project previously used Immunefi, but bounty payments ended.",
        "Bugcrowd is mentioned for reference only. Reports are unpaid.",
        "We have a HackerOne page but no active bounty.",
        "Reports are unpaid. Visit https://huntr.com/example for guidelines.",
        "We do not pay security bounties. Swag only.",
    ]

    for sec in adversarial_security:
        assert is_monetary_security_policy(sec) is False, f"Adversarial security policy unexpectedly returned True: '{sec}'"

    # Genuine security bounty with explicit money terms must still pass
    pos_sec = "We offer bug bounties via HackerOne: https://hackerone.com/example. Critical vulnerabilities receive $5,000 cash reward."
    assert is_monetary_security_policy(pos_sec) is True
    print("  -> Passed: All 6 historical/unpaid security policies safely rejected.")


def test_l_legacy_regression_channel_abstraction():
    print("\n[TEST L] Legacy regression: Existing scanner initializes and routes through discovery channel...")
    with tempfile.TemporaryDirectory() as tmp_dir:
        config = ScanConfig(
            github_tokens=["test_token"],
            target_languages=["python"],
            output_dir=tmp_dir,
            dry_run=True,
        )
        scanner = Scanner(config)
        assert len(scanner.discovery_channels) >= 1
        first_channel = scanner.discovery_channels[0]
        assert isinstance(first_channel, DiscoveryChannel)
        assert first_channel.name == "macro_repository"
        assert hasattr(first_channel, "discover")
        print("  -> Passed: Scanner initializes with MacroRepositoryDiscoveryChannel adhering to DiscoveryChannel protocol.")


if __name__ == "__main__":
    test_a_repository_identity_merge()
    test_b_issue_identity_distinct()
    test_c_provenance_merge()
    test_d_evidence_merge()
    test_e_macro_repository_discovery_channel()
    test_f_issue_native_candidate_bypasses_macro_data()
    test_g_history_policy_helper()
    test_h_repo_hard_filter_isolation()
    test_i_unmatched_provider_verdict_fails_closed()
    test_j_bounty_policy_volunteer_only_adversarial()
    test_k_security_historical_url_adversarial()
    test_l_legacy_regression_channel_abstraction()
    print("\n" + "=" * 60)
    print("[SUCCESS] ALL 12 DISCOVERY FOUNDATION TESTS (A-L) PASSED SUCCESSFULLY!")
    print("=" * 60)
