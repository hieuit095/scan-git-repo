"""Phase 15 & Section 22: Downstream Agent-Farm Handoff Contract Tests.

Tests:
  - Test 1: DownstreamHandoffItem schema and exact field adherence (§40 & §22)
  - Test 2: TargetEntry.to_downstream_handoff for qualified paid issue
  - Test 3: TargetEntry.to_downstream_handoff returns None for unqualified / friendly-only
  - Test 4: TargetEntry.to_downstream_handoff returns None for unavailable work
  - Test 5: TargetEntry.to_downstream_handoff returns None for stale opportunity
  - Test 6: Security bounty handoff recommended action
  - Test 7: Developer grant handoff recommended action
  - Test 8: target_entry_identity_keys supports downstream handoff dicts
  - Test 9: Production Scanner path writes handoff_manifest.json atomically
  - Test 10: Production Scanner with zero qualified targets produces clean empty handoff
"""

import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


# Add repository root to sys.path for direct script and pytest execution
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from models import (
    CandidateKind,
    ClaimabilityStatus,
    DownstreamHandoffItem,
    Evidence,
    EvidenceScope,
    EvidenceStrength,
    EvidenceType,
    FreshnessStatus,
    OpportunityType,
    ScanConfig,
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
)
from scanner import Scanner


def check(name: str, cond: bool) -> None:
    assert cond, f"FAILED: {name}"
    print(f"  ok: {name}")


def make_qualifying_paid_issue_outcome(
    amount: str = "$500",
    claimability: ClaimabilityStatus = ClaimabilityStatus.CLAIMABLE,
    freshness: FreshnessStatus = FreshnessStatus.FRESH,
) -> TrackOutcome:
    ev = Evidence(
        evidence_type=EvidenceType.EXPLICIT_REWARD.value,
        source_kind="issue_body",
        source_url="https://github.com/acme/project/issues/42",
        extracted_claim=f"Offering {amount} bounty for this issue",
        confidence=0.95,
        evidence_strength=EvidenceStrength.AUTHORIZED,
        actor="project-owner",
        actor_association="OWNER",
        timestamp=datetime.now(timezone.utc).isoformat(),
        supports_paid_claim=True,
    )
    return TrackOutcome(
        track=TRACK_PAID_ISSUE,
        verification_status=VERIFICATION_VERIFIED,
        is_confirmed_paid=True,
        legitimacy_score=10,
        opportunity_types=[OpportunityType.ISSUE_BOUNTY],
        evidences=[ev],
        payout_platform="GitHub Issues",
        amount=amount,
        evidence_url=ev.source_url,
        claimability_status=claimability,
        freshness_status=freshness,
        payment_verified=True,
        payment_state="positive",
        payment_source="issue_body",
        payment_claim=ev.extracted_claim,
    )


def test_1_downstream_handoff_item_schema():
    item = DownstreamHandoffItem(
        target_id="github:issue:I_123",
        repo="https://github.com/acme/project",
        issue_url="https://github.com/acme/project/issues/42",
        amount="$500",
        opportunity_type="paid_issue",
        evidence="Offering $500 bounty for this issue",
        claimability="claimable",
        freshness="fresh",
        recommended_next_action="analyze_repository",
    )
    dumped = item.model_dump()
    expected_keys = {
        "schema_version", "target_id", "repo", "issue_url", "amount",
        "opportunity_type", "evidence", "claimability",
        "freshness", "recommended_next_action",
        "actionability_kind", "program_active", "external_eligible",
        "current_entry_point",
    }
    check("Test 1: exact keys", set(dumped.keys()) == expected_keys)
    check("Test 1: target_id value", dumped["target_id"] == "github:issue:I_123")
    check("Test 1: amount value", dumped["amount"] == "$500")
    check("Test 1: actionability_kind default", dumped["actionability_kind"] == "actionable_task")


def test_1b_downstream_handoff_legacy_v1_compatibility():
    """Phase E & Roadmap: backward compatibility test reading legacy v1 payload."""
    legacy_payload = {
        "target_id": "github:issue:I_LEGACY",
        "repo": "https://github.com/acme/legacy",
        "issue_url": "https://github.com/acme/legacy/issues/10",
        "amount": "$100",
        "opportunity_type": "paid_issue",
        "evidence": "Legacy reward claim",
        "claimability": "claimable",
        "freshness": "fresh",
        "recommended_next_action": "analyze_repository",
    }
    loaded = DownstreamHandoffItem.model_validate(legacy_payload)
    check("Legacy test: target_id matches", loaded.target_id == "github:issue:I_LEGACY")
    check("Legacy test: actionability_kind defaulted", loaded.actionability_kind == "actionable_task")
    check("Legacy test: program_active defaulted", loaded.program_active is True)
    check("Legacy test: external_eligible defaulted", loaded.external_eligible is True)



def test_2_target_entry_to_downstream_handoff_qualified():
    outcome = make_qualifying_paid_issue_outcome()
    entry = TargetEntry(
        entry_type="issue",
        repo_url="https://github.com/acme/project",
        target="https://github.com/acme/project/issues/42",
        canonical_id="github:issue:I_42",
        bounty_amount="$500",
        payout_platform="GitHub Issues",
        evidence_url="https://github.com/acme/project/issues/42",
        verification_status=VERIFICATION_VERIFIED,
        is_confirmed_paid=True,
        legitimacy_score=10,
        track_outcomes={TRACK_PAID_ISSUE: outcome},
    )
    handoff = entry.to_downstream_handoff()
    check("Test 2: handoff is not None", handoff is not None)
    check("Test 2: target_id", handoff.target_id == "github:issue:I_42")
    check("Test 2: repo", handoff.repo == "https://github.com/acme/project")
    check("Test 2: issue_url", handoff.issue_url == "https://github.com/acme/project/issues/42")
    check("Test 2: amount", handoff.amount == "$500")
    check("Test 2: opportunity_type", handoff.opportunity_type == "paid_issue")
    check("Test 2: claimability", handoff.claimability == "claimable")
    check("Test 2: freshness", handoff.freshness == "fresh")
    check("Test 2: recommended_next_action", handoff.recommended_next_action == "analyze_repository")


def test_3_target_entry_to_downstream_handoff_unqualified():
    # Friendly repo only -> money gate rejects -> handoff must be None
    friendly_ev = Evidence(
        evidence_type=EvidenceType.CONTRIBUTIONS_WELCOME.value,
        source_kind="repo",
        extracted_claim="Friendly to contributors",
        confidence=0.9,
        evidence_strength=EvidenceStrength.FIRST_PARTY,
        supports_paid_claim=False,
    )
    friendly_outcome = TrackOutcome(
        track=TRACK_FRIENDLY_REPO,
        verification_status=VERIFICATION_VERIFIED,
        is_confirmed_paid=False,
        friendliness_score=9,
        opportunity_types=[OpportunityType.FRIENDLY_ONLY],
        evidences=[friendly_ev],
    )
    entry = TargetEntry(
        entry_type="repo",
        repo_url="https://github.com/friendly/community",
        target="https://github.com/friendly/community",
        canonical_id="github:repo:R_99",
        track_outcomes={TRACK_FRIENDLY_REPO: friendly_outcome},
    )
    handoff = entry.to_downstream_handoff()
    check("Test 3: friendly-only handoff is None", handoff is None)


def test_4_target_entry_to_downstream_handoff_unavailable():
    # Unavailable work state -> fails money qualification -> handoff must be None
    outcome = make_qualifying_paid_issue_outcome(claimability=ClaimabilityStatus.UNAVAILABLE)
    outcome.is_confirmed_paid = False
    outcome.verification_status = VERIFICATION_NONE
    entry = TargetEntry(
        entry_type="issue",
        repo_url="https://github.com/acme/project",
        target="https://github.com/acme/project/issues/42",
        canonical_id="github:issue:I_42",
        track_outcomes={TRACK_PAID_ISSUE: outcome},
    )
    handoff = entry.to_downstream_handoff()
    check("Test 4: unavailable work handoff is None", handoff is None)


def test_5_target_entry_to_downstream_handoff_stale():
    # Stale opportunity -> fails money qualification for paid_issue -> handoff is None
    outcome = make_qualifying_paid_issue_outcome(freshness=FreshnessStatus.STALE)
    entry = TargetEntry(
        entry_type="issue",
        repo_url="https://github.com/acme/project",
        target="https://github.com/acme/project/issues/42",
        canonical_id="github:issue:I_42",
        track_outcomes={TRACK_PAID_ISSUE: outcome},
    )
    handoff = entry.to_downstream_handoff()
    check("Test 5: stale opportunity handoff is None", handoff is None)


def test_6_security_bounty_handoff():
    sec_ev = Evidence(
        evidence_type=EvidenceType.SECURITY_BOUNTY_POLICY.value,
        source_kind="security_md",
        source_url="https://github.com/acme/sec/blob/main/SECURITY.md",
        extracted_claim="We pay up to $5000 for verified RCE",
        confidence=0.95,
        evidence_strength=EvidenceStrength.FIRST_PARTY,
        supports_paid_claim=True,
        scope=EvidenceScope.SECURITY,
    )
    sec_outcome = TrackOutcome(
        track=TRACK_SECURITY,
        verification_status=VERIFICATION_VERIFIED,
        is_confirmed_paid=True,
        legitimacy_score=10,
        opportunity_types=[OpportunityType.SECURITY_BOUNTY],
        evidences=[sec_ev],
        amount="$5000",
        payout_platform="HackerOne",
        evidence_url=sec_ev.source_url,
    )
    entry = TargetEntry(
        entry_type="repo",
        repo_url="https://github.com/acme/sec",
        target="https://github.com/acme/sec",
        canonical_id="github:repo:R_SEC",
        bounty_amount="$5000",
        payout_platform="HackerOne",
        evidence_url=sec_ev.source_url,
        track_outcomes={TRACK_SECURITY: sec_outcome},
    )
    handoff = entry.to_downstream_handoff()
    check("Test 6: security handoff present", handoff is not None)
    check("Test 6: security opportunity_type", handoff.opportunity_type == TRACK_SECURITY)
    check("Test 6: security recommended action", handoff.recommended_next_action == "review_security_policy")


def test_7_developer_grant_handoff():
    grant_ev = Evidence(
        evidence_type=EvidenceType.GRANT_PROGRAM.value,
        source_kind="readme",
        source_url="https://github.com/acme/grant/blob/main/README.md",
        extracted_claim="Grants available: apply for up to $10,000 builder grant",
        confidence=0.90,
        evidence_strength=EvidenceStrength.FIRST_PARTY,
        supports_paid_claim=True,
        scope=EvidenceScope.GRANT,
    )
    grant_outcome = TrackOutcome(
        track=TRACK_GRANT,
        verification_status=VERIFICATION_VERIFIED,
        is_confirmed_paid=True,
        legitimacy_score=10,
        opportunity_types=[OpportunityType.DEVELOPER_GRANT],
        evidences=[grant_ev],
        amount="$10000",
        payout_platform="Foundation Grant",
        evidence_url=grant_ev.source_url,
    )
    entry = TargetEntry(
        entry_type="repo",
        repo_url="https://github.com/acme/grant",
        target="https://github.com/acme/grant",
        canonical_id="github:repo:R_GRANT",
        bounty_amount="$10000",
        payout_platform="Foundation Grant",
        evidence_url=grant_ev.source_url,
        track_outcomes={TRACK_GRANT: grant_outcome},
    )
    handoff = entry.to_downstream_handoff()
    check("Test 7: grant handoff present", handoff is not None)
    check("Test 7: grant opportunity_type", handoff.opportunity_type == TRACK_GRANT)
    check("Test 7: grant recommended action", handoff.recommended_next_action == "review_grant_guidelines")


def test_8_identity_keys_downstream_support():
    from models import target_entry_identity_keys
    handoff_dict = {
        "target_id": "github:issue:I_123",
        "repo": "https://github.com/acme/project",
        "issue_url": "https://github.com/acme/project/issues/42",
        "amount": "$500",
        "opportunity_type": "paid_issue",
    }
    keys = target_entry_identity_keys(handoff_dict)
    check("Test 8: canonical target_id in keys", "github:issue:I_123" in keys)
    check("Test 8: issue_url in keys", "https://github.com/acme/project/issues/42" in keys)


def test_9_scanner_writes_handoff_manifest_atomically():
    tmp = tempfile.mkdtemp(prefix="gitscan_test_handoff_")
    try:
        cfg = ScanConfig(
            github_tokens=["token_xyz"],
            target_languages=["Python"],
            output_dir=tmp,
            target_repo_file="target_repo.json",
            handoff_file="handoff_manifest.json",
            min_qualified_repos=1,
            dry_run=False,
            semantic_review_enabled=False,
        )
        scanner = Scanner(cfg)
        outcome = make_qualifying_paid_issue_outcome()
        entry = TargetEntry(
            entry_type="issue",
            repo_url="https://github.com/acme/project",
            target="https://github.com/acme/project/issues/42",
            canonical_id="github:issue:I_42",
            bounty_amount="$500",
            payout_platform="GitHub Issues",
            evidence_url="https://github.com/acme/project/issues/42",
            verification_status=VERIFICATION_VERIFIED,
            is_confirmed_paid=True,
            legitimacy_score=10,
            track_outcomes={TRACK_PAID_ISSUE: outcome},
        )
        scanner._target_results = [entry]
        scanner._safe_write_sink()

        manifest_path = Path(tmp) / "handoff_manifest.json"
        check("Test 9: handoff_manifest.json exists", manifest_path.exists())

        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        check("Test 9: exactly 1 item in manifest", len(data) == 1)
        check("Test 9: item target_id", data[0]["target_id"] == "github:issue:I_42")
        check("Test 9: item amount", data[0]["amount"] == "$500")
        check("Test 9: item claimability", data[0]["claimability"] == "claimable")
        check("Test 9: item freshness", data[0]["freshness"] == "fresh")
        check("Test 9: item recommended_next_action", data[0]["recommended_next_action"] == "analyze_repository")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_10_scanner_empty_handoff_honest_state():
    tmp = tempfile.mkdtemp(prefix="gitscan_test_handoff_empty_")
    try:
        cfg = ScanConfig(
            github_tokens=["token_xyz"],
            target_languages=["Python"],
            output_dir=tmp,
            target_repo_file="target_repo.json",
            handoff_file="handoff_manifest.json",
            min_qualified_repos=1,
            dry_run=False,
            semantic_review_enabled=False,
        )
        scanner = Scanner(cfg)
        scanner._target_results = []
        scanner._safe_write_sink()

        manifest_path = Path(tmp) / "handoff_manifest.json"
        # Zero qualified targets means no handoff manifest is written (or remains empty)
        check("Test 10: honest empty state (no fake handoff)", not manifest_path.exists())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_11_multicycle_rescan_evicts_disqualified_opportunity():
    """Phase G: when an issue is closed or claimed on rescan, it is evicted from handoff_manifest."""
    tmp = tempfile.mkdtemp(prefix="gitscan_test_handoff_cycle_")
    try:
        cfg = ScanConfig(
            github_tokens=["token_xyz"],
            target_languages=["Python"],
            output_dir=tmp,
            target_repo_file="target_repo.json",
            handoff_file="handoff_manifest.json",
            min_qualified_repos=1,
            dry_run=False,
            semantic_review_enabled=False,
        )
        scanner = Scanner(cfg)

        # Cycle 1: Issue 42 is qualified & claimable
        outcome1 = make_qualifying_paid_issue_outcome(claimability=ClaimabilityStatus.CLAIMABLE)
        outcome1.evaluated_at = "2026-03-26T10:00:00Z"
        entry1 = TargetEntry(
            entry_type="issue",
            repo_url="https://github.com/acme/project",
            target="https://github.com/acme/project/issues/42",
            canonical_id="github:issue:I_42",
            bounty_amount="$500",
            payout_platform="GitHub Issues",
            evidence_url="https://github.com/acme/project/issues/42",
            verification_status=VERIFICATION_VERIFIED,
            is_confirmed_paid=True,
            legitimacy_score=10,
            track_outcomes={TRACK_PAID_ISSUE: outcome1},
        )
        scanner._target_results = [entry1]
        scanner._safe_write_sink()

        manifest_path = Path(tmp) / "handoff_manifest.json"
        sink_path = Path(tmp) / "target_repo.json"
        check("Test 11: manifest exists after cycle 1", manifest_path.exists())
        items_c1 = json.loads(manifest_path.read_text(encoding="utf-8"))
        check("Test 11: 1 item in manifest c1", len(items_c1) == 1)

        # Cycle 2: Issue 42 is now CLAIMED (unavailable) at a later timestamp
        outcome2 = make_qualifying_paid_issue_outcome(claimability=ClaimabilityStatus.UNAVAILABLE)
        outcome2.evaluated_at = "2026-03-26T12:00:00Z"
        outcome2.verification_status = VERIFICATION_NONE
        outcome2.is_confirmed_paid = False
        entry2 = TargetEntry(
            entry_type="issue",
            repo_url="https://github.com/acme/project",
            target="https://github.com/acme/project/issues/42",
            canonical_id="github:issue:I_42",
            bounty_amount="$500",
            payout_platform="GitHub Issues",
            evidence_url="https://github.com/acme/project/issues/42",
            verification_status=VERIFICATION_NONE,
            is_confirmed_paid=False,
            legitimacy_score=0,
            track_outcomes={TRACK_PAID_ISSUE: outcome2},
        )
        scanner._target_results = [entry2]
        scanner._safe_write_sink()

        # Check: handoff_manifest must NOT retain the unavailable opportunity
        items_c2 = json.loads(manifest_path.read_text(encoding="utf-8"))
        check("Test 11: handoff_manifest evicted disqualified issue", len(items_c2) == 0)

        # But target_repo.json retains history
        repo_data = json.loads(sink_path.read_text(encoding="utf-8"))
        check("Test 11: target_repo.json retains history", len(repo_data) == 1)
        check("Test 11: history record has unavailable status",
              repo_data[0]["track_outcomes"][TRACK_PAID_ISSUE]["claimability_status"] == ClaimabilityStatus.UNAVAILABLE.value)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_12_consumer_fixture_partitions_actionable_task_from_confirmed_program():
    """Phase G & §22: downstream consumer fixture safely distinguishes tasks from programs."""
    handoff_payload = [
        {
            "schema_version": "2.0",
            "target_id": "github:issue:I_99",
            "repo": "https://github.com/org/solver",
            "issue_url": "https://github.com/org/solver/issues/99",
            "amount": "$250",
            "opportunity_type": "paid_issue",
            "evidence": "Bounty $250 for PR",
            "claimability": "claimable",
            "freshness": "fresh",
            "recommended_next_action": "analyze_repository",
            "actionability_kind": "actionable_task",
            "program_active": True,
            "external_eligible": True,
            "current_entry_point": "https://github.com/org/solver/issues/99",
        },
        {
            "schema_version": "2.0",
            "target_id": "github:repo:R_ORG",
            "repo": "https://github.com/org/security-org",
            "issue_url": "https://github.com/org/security-org",
            "amount": "$5000",
            "opportunity_type": "security",
            "evidence": "Active bug bounty program",
            "claimability": "claimable",
            "freshness": "fresh",
            "recommended_next_action": "review_security_policy",
            "actionability_kind": "confirmed_program",
            "program_active": True,
            "external_eligible": True,
            "current_entry_point": "https://hackerone.com/org-sec",
        },
    ]

    items = [DownstreamHandoffItem.model_validate(x) for x in handoff_payload]
    actionable_tasks = [it for it in items if it.actionability_kind == "actionable_task"]
    confirmed_programs = [it for it in items if it.actionability_kind == "confirmed_program"]

    check("Test 12: exactly 1 actionable task", len(actionable_tasks) == 1)
    check("Test 12: task target_id", actionable_tasks[0].target_id == "github:issue:I_99")
    check("Test 12: exactly 1 confirmed program", len(confirmed_programs) == 1)
    check("Test 12: program cannot pretend to be code-ready issue",
          confirmed_programs[0].recommended_next_action == "review_security_policy")


if __name__ == "__main__":
    print("=== RUNNING DOWNSTREAM HANDOFF SUITE ===")
    test_1_downstream_handoff_item_schema()
    test_1b_downstream_handoff_legacy_v1_compatibility()
    test_2_target_entry_to_downstream_handoff_qualified()
    test_3_target_entry_to_downstream_handoff_unqualified()
    test_4_target_entry_to_downstream_handoff_unavailable()
    test_5_target_entry_to_downstream_handoff_stale()
    test_6_security_bounty_handoff()
    test_7_developer_grant_handoff()
    test_8_identity_keys_downstream_support()
    test_9_scanner_writes_handoff_manifest_atomically()
    test_10_scanner_empty_handoff_honest_state()
    test_11_multicycle_rescan_evicts_disqualified_opportunity()
    test_12_consumer_fixture_partitions_actionable_task_from_confirmed_program()
    print("\n🎉 ALL DOWNSTREAM HANDOFF TESTS PASSED SUCCESSFULLY!")

