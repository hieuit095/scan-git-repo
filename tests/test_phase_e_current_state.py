"""Phase E Tests: Current-state verification for all money tracks.

Verifies:
1. Actionability partitioning: 'actionable_task' (paid_issue) vs 'confirmed_program' (security, grant, paid_repo).
2. Program liveness: program_active=False rejected by verify_money_track_outcome.
3. External eligibility: external_eligible=False rejected by verify_money_track_outcome.
4. Repo sponsorship isolation: FUNDING_ONLY / GitHub Sponsors cannot qualify as contributor rewards.
5. Disclosure-only security policy isolation: SECURITY_POLICY_PRESENT without monetary bounty cannot qualify.
6. Downstream handoff legacy migration and schema compatibility.
7. Accurate current_entry_point propagation.
"""

import json
import pytest
from datetime import datetime, timezone
from pathlib import Path

from models import (
    Candidate,
    CandidateKind,
    ClaimabilityStatus,
    DownstreamHandoffItem,
    Evidence,
    EvidenceScope,
    EvidenceStrength,
    EvidenceType,
    FreshnessStatus,
    OpportunityType,
    TargetEntry,
    TrackOutcome,
    TRACK_GRANT,
    TRACK_PAID_ISSUE,
    TRACK_PAID_REPO,
    TRACK_SECURITY,
    TRACK_FRIENDLY_REPO,
    VERIFICATION_NONE,
    VERIFICATION_SUSPECTED,
    VERIFICATION_VERIFIED,
    verify_money_track_outcome,
)
from grants import verify_developer_grant
from security_bounties import verify_security_bounty
from paid_issues import verify_paid_issue_candidate


def make_qualifying_evidence(
    ev_type: str = EvidenceType.EXPLICIT_REWARD.value,
    claim: str = "Offering $500 bounty for this task",
    scope: EvidenceScope = EvidenceScope.PAID_ISSUE,
) -> Evidence:
    return Evidence(
        evidence_type=ev_type,
        source_kind="issue_body" if scope == EvidenceScope.PAID_ISSUE else "repo",
        source_url="https://github.com/acme/project/issues/100",
        extracted_claim=claim,
        confidence=0.95,
        evidence_strength=EvidenceStrength.AUTHORIZED,
        actor="project-owner",
        actor_association="OWNER",
        timestamp=datetime.now(timezone.utc).isoformat(),
        supports_paid_claim=True,
        scope=scope,
    )


def test_actionability_kind_partitioning():
    """Verify paid_issue produces 'actionable_task' while security/grant produce 'confirmed_program'."""
    # 1. Paid issue -> actionable_task
    issue_outcome = TrackOutcome(
        track=TRACK_PAID_ISSUE,
        verification_status=VERIFICATION_VERIFIED,
        is_confirmed_paid=True,
        legitimacy_score=10,
        opportunity_types=[OpportunityType.ISSUE_BOUNTY],
        evidences=[make_qualifying_evidence()],
        amount="$500",
        payout_platform="GitHub Issues",
        evidence_url="https://github.com/acme/project/issues/100",
        claimability_status=ClaimabilityStatus.CLAIMABLE,
        freshness_status=FreshnessStatus.FRESH,
        actionability_kind="actionable_task",
        program_active=True,
        external_eligible=True,
        current_entry_point="https://github.com/acme/project/issues/100",
    )
    entry_issue = TargetEntry(
        entry_type="issue",
        repo_url="https://github.com/acme/project",
        target="https://github.com/acme/project/issues/100",
        canonical_id="github:issue:I_100",
        track_outcomes={TRACK_PAID_ISSUE: issue_outcome},
    )
    handoff_issue = entry_issue.to_downstream_handoff()
    assert handoff_issue is not None
    assert handoff_issue.actionability_kind == "actionable_task"
    assert handoff_issue.current_entry_point == "https://github.com/acme/project/issues/100"

    # 2. Security bounty -> confirmed_program
    sec_outcome = TrackOutcome(
        track=TRACK_SECURITY,
        verification_status=VERIFICATION_VERIFIED,
        is_confirmed_paid=True,
        legitimacy_score=10,
        opportunity_types=[OpportunityType.SECURITY_BOUNTY],
        evidences=[make_qualifying_evidence(EvidenceType.SECURITY_BOUNTY_POLICY.value, "Bug bounty up to $5000", EvidenceScope.SECURITY)],
        amount="$5000",
        payout_platform="HackerOne",
        evidence_url="https://github.com/acme/project/blob/main/SECURITY.md",
        actionability_kind="confirmed_program",
        program_active=True,
        external_eligible=True,
        current_entry_point="https://hackerone.com/acme",
    )
    entry_sec = TargetEntry(
        entry_type="repo",
        repo_url="https://github.com/acme/project",
        target="https://github.com/acme/project",
        canonical_id="github:repo:R_100",
        track_outcomes={TRACK_SECURITY: sec_outcome},
    )
    handoff_sec = entry_sec.to_downstream_handoff()
    assert handoff_sec is not None
    assert handoff_sec.actionability_kind == "confirmed_program"
    assert handoff_sec.current_entry_point == "https://hackerone.com/acme"


def test_program_active_gate_enforcement():
    """verify_money_track_outcome must reject any program marked program_active=False."""
    outcome = TrackOutcome(
        track=TRACK_GRANT,
        verification_status=VERIFICATION_VERIFIED,
        is_confirmed_paid=True,
        legitimacy_score=10,
        opportunity_types=[OpportunityType.DEVELOPER_GRANT],
        evidences=[make_qualifying_evidence(EvidenceType.GRANT_PROGRAM.value, "Grant program", EvidenceScope.GRANT)],
        amount="$2500",
        program_active=False,  # Inactive / expired
        external_eligible=True,
    )
    assert verify_money_track_outcome(outcome) is False


def test_external_eligible_gate_enforcement():
    """verify_money_track_outcome must reject any program where external_eligible=False."""
    outcome = TrackOutcome(
        track=TRACK_PAID_ISSUE,
        verification_status=VERIFICATION_VERIFIED,
        is_confirmed_paid=True,
        legitimacy_score=10,
        opportunity_types=[OpportunityType.ISSUE_BOUNTY],
        evidences=[make_qualifying_evidence()],
        amount="$500",
        claimability_status=ClaimabilityStatus.CLAIMABLE,
        freshness_status=FreshnessStatus.FRESH,
        program_active=True,
        external_eligible=False,  # Internal employees / contractors only
    )
    assert verify_money_track_outcome(outcome) is False


def test_funding_only_cannot_qualify_as_contributor_reward():
    """GitHub Sponsors or FUNDING.yml cannot qualify as contributor rewards."""
    cand = Candidate(
        candidate_id="cand_sponsor",
        repo_name_with_owner="org/sponsor-me",
        kind=CandidateKind.REPO,
        name="sponsor-me",
        repo_url="https://github.com/org/sponsor-me",
        evidences=[
            Evidence(
                evidence_type=EvidenceType.FUNDING_ONLY.value,
                source_kind="funding_file",
                source_url="https://github.com/org/sponsor-me/.github/FUNDING.yml",
                extracted_claim="github: [username]",
                confidence=0.8,
                evidence_strength=EvidenceStrength.FIRST_PARTY,
                supports_paid_claim=False,
                scope=EvidenceScope.GRANT,
            )
        ],
    )
    res = verify_developer_grant(cand)
    assert res.verification_status == VERIFICATION_NONE
    assert res.is_confirmed_paid is False
    assert OpportunityType.DEVELOPER_GRANT not in res.opportunity_types


def test_security_disclosure_without_bounty_cannot_qualify():
    """Responsible disclosure policy without bounty payout must never qualify as paid."""
    cand = Candidate(
        candidate_id="cand_disc",
        repo_name_with_owner="org/disclosure-only",
        kind=CandidateKind.REPO,
        name="disclosure-only",
        repo_url="https://github.com/org/disclosure-only",
        evidences=[
            Evidence(
                evidence_type=EvidenceType.SECURITY_POLICY_PRESENT.value,
                source_kind="security_md",
                source_url="https://github.com/org/disclosure-only/SECURITY.md",
                extracted_claim="Please report security vulnerabilities to security@example.com",
                confidence=0.8,
                evidence_strength=EvidenceStrength.FIRST_PARTY,
                supports_paid_claim=False,
                scope=EvidenceScope.SECURITY,
            )
        ],
    )
    res = verify_security_bounty(cand)
    assert res.is_confirmed_paid is False
    assert OpportunityType.SECURITY_BOUNTY not in res.opportunity_types
    assert res.program_active is False
    assert res.external_eligible is False


def test_legacy_v1_manifest_deserialization():
    """Verify legacy handoff manifests (schema v1 without Phase E fields) load seamlessly."""
    legacy_json = json.dumps([
        {
            "target_id": "github:issue:I_OLD",
            "repo": "https://github.com/old/repo",
            "issue_url": "https://github.com/old/repo/issues/1",
            "amount": "$200",
            "opportunity_type": "paid_issue",
            "evidence": "Old evidence",
            "claimability": "claimable",
            "freshness": "fresh",
            "recommended_next_action": "analyze_repository",
        }
    ])
    items = [DownstreamHandoffItem.model_validate(x) for x in json.loads(legacy_json)]
    assert len(items) == 1
    assert items[0].target_id == "github:issue:I_OLD"
    assert items[0].actionability_kind == "actionable_task"
    assert items[0].program_active is True
    assert items[0].external_eligible is True
    assert items[0].schema_version == "2.0"
