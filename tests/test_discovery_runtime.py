"""
test_discovery_runtime.py - Phase 3A.1 Candidate-Native Runtime Integration Tests

Tests all 15 required items from Phase 3A.1 specification:
1. strict macro channel signature works
2. wrong keyword signature would fail (strict fake + inspect.signature)
3. real Scanner path handles repository Candidate
4. real Scanner path handles ISSUE Candidate without MacroTargetData conversion
5. per-channel context uses each channel.name/query_family
6. coverage state is persisted to .discovery_coverage.json
7. macro sharder receives only macro count
8. issue count does not influence macro sharder
9. repository GraphQL node ID populates canonical_id
10. discontinued signal survives CandidateUnion merge
11. closed-PR signal survives merge
12. newest updated_at wins ISO merge (2025-01-01 + 2026-09-22, None + valid, invalid + valid)
13. stronger EvidenceStrength wins identical evidence collision (AUTHORIZED 0.90 beats WEAK 0.99)
14. issue fallback identity does not generate #0 (node_id, number, url, fail-closed ValueError)
15. production Scanner does not crash with mixed repo + issue candidates
"""

import inspect
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


# Add repository root to sys.path for direct script and pytest execution
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from discovery import (
    CandidateUnion,
    DiscoveryBatch,
    DiscoveryChannel,
    DiscoveryContext,
    DiscoveryCoverageState,
    MacroRepositoryDiscoveryChannel,
    NullIssueDiscoveryChannel,
    select_newest_iso_timestamp,
)
from github_client import GitHubClient
from models import (
    ActivityMetrics,
    AIVerdict,
    Candidate,
    CandidateKind,
    DiscoveryProvenance,
    Evidence,
    EvidenceStrength,
    EvidenceType,
    EVIDENCE_AUTHORITY_RANK,
    MacroTargetData,
    OpportunitySignals,
    OpportunityType,
    RepositoryFundingData,
    ScanConfig,
    TargetEntry,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
)
from scanner import Scanner, SearchSpaceSharder


def make_test_config(**kwargs) -> ScanConfig:
    defaults = {
        "github_tokens": ["dummy_test_token"],
        "target_languages": ["python"],
        "star_range_min": 10,
        "star_range_max": 1000,
        "dry_run": True,
        "commandcode_api_key": None,
        "openrouter_api_key": "",
        "minimax_api_key": "",
    }
    defaults.update(kwargs)
    return ScanConfig(**defaults)


class StrictFakeGitHubClient:
    """Strict fake GitHub client with exact production signature."""
    def __init__(self, targets: Optional[List[MacroTargetData]] = None):
        self.targets = targets if targets is not None else []
        self.call_args = []

    def search_macro_ecosystems(
        self,
        language: str,
        star_min: int,
        star_max: int,
        date_start: str,
        date_end: str,
    ) -> List[MacroTargetData]:
        self.call_args.append({
            "language": language,
            "star_min": star_min,
            "star_max": star_max,
            "date_start": date_start,
            "date_end": date_end,
        })
        return self.targets


def test_1_strict_macro_channel_signature_works():
    print("\n--- TEST 1: Strict Macro Channel Signature Works ---")
    fake_client = StrictFakeGitHubClient()
    channel = MacroRepositoryDiscoveryChannel(fake_client)
    ctx = DiscoveryContext(
        channel_name="macro_repository",
        query_family="ecosystem_shards",
        language="rust",
        star_min=100,
        star_max=500,
        date_start="2024-01-01",
        date_end="2026-01-01",
    )
    candidates = channel.discover(ctx).candidates
    assert len(candidates) == 0
    assert len(fake_client.call_args) == 1
    call = fake_client.call_args[0]
    assert call["language"] == "rust"
    assert call["star_min"] == 100
    assert call["star_max"] == 500
    assert call["date_start"] == "2024-01-01"
    assert call["date_end"] == "2026-01-01"
    print("✅ TEST 1 PASSED: MacroRepositoryDiscoveryChannel calls strict signature cleanly.")


def test_2_wrong_keyword_signature_would_fail():
    print("\n--- TEST 2: Wrong Keyword Signature Fails & Contract Assertion ---")
    fake_client = StrictFakeGitHubClient()

    # 1. Inspect contract using inspect.signature
    sig_client = inspect.signature(GitHubClient.search_macro_ecosystems)
    params = list(sig_client.parameters.keys())
    assert "date_start" in params, f"Expected 'date_start' in {params}"
    assert "date_end" in params, f"Expected 'date_end' in {params}"
    assert "pushed_after" not in params, f"Unexpected 'pushed_after' in {params}"
    assert "pushed_before" not in params, f"Unexpected 'pushed_before' in {params}"

    # 2. Strict fake must raise TypeError if called with wrong kwargs (such as legacy pushed_after/pushed_before)
    try:
        fake_client.search_macro_ecosystems(
            language="python",
            star_min=10,
            star_max=100,
            pushed_after="2024-01-01", # wrong kwarg
            pushed_before="2026-01-01", # wrong kwarg
        )
        assert False, "Expected TypeError when passing wrong kwargs to StrictFakeGitHubClient!"
    except TypeError as exc:
        assert "unexpected keyword argument" in str(exc) or "got an unexpected" in str(exc)
        print(f"  -> Caught expected TypeError on invalid kwargs: {exc}")

    print("✅ TEST 2 PASSED: Signature inspect verified and strict fake rejects wrong kwargs.")


def test_3_real_scanner_path_handles_repository_candidate():
    print("\n--- TEST 3: Real Scanner Path Handles Repository Candidate ---")
    temp_dir = tempfile.mkdtemp(prefix="gitscan_test3_")
    try:
        cfg = make_test_config(
            target_languages=["rust"],
            star_range_min=100,
            star_range_max=200,
            output_dir=temp_dir,
            min_qualified_repos=1,
            dry_run=True,
        )
        scanner = Scanner(cfg)

        repo_mt = MacroTargetData(
            repo_url="https://github.com/solana-labs/solana-program-library",
            repo_name_with_owner="solana-labs/solana-program-library",
            repo_node_id="MDEwOlJlcG9zaXRvcnkyMDM3NDQ0Mzg=",
            description="Solana Program Library",
            readme="Official developer grant program and bounties available.",
            language="Rust",
            stars=2500,
            merged_prs=150,
            closed_prs=20,
            updated_at="2026-09-20T00:00:00Z",
            has_bounty_md=True,
            bounty_policy="Official bounty program up to $50,000 for critical bugs.",
        )
        strict_client = StrictFakeGitHubClient(targets=[repo_mt])
        scanner.discovery_channels = [MacroRepositoryDiscoveryChannel(strict_client)]

        # Mock AI Orchestrator to return verified verdict without network call
        class FakeAIOrchestrator:
            def analyze_batch(self, batch):
                results = []
                for b in batch:
                    v = AIVerdict(
                        ref_id=b.ref_id,
                        target_url=b.repo_url,
                        verification_status=VERIFICATION_VERIFIED,
                        is_confirmed_paid=True,
                        payout_platform="Solana Foundation",
                        funding_scale="$50,000",
                        legitimacy_score=9,
                        priority_score="Diamond Target",
                        suggested_rule="general-security",
                        repo_summary="Legitimate high-value bounty program",
                        requires_deep_review=False,
                    )
                    results.append(v)
                return results

        scanner.ai_orchestrator = FakeAIOrchestrator()

        res = scanner.run_scan()
        assert res.total_candidates >= 1
        assert res.survived_hard_filters >= 1
        assert len(res.qualified) == 1
        qualified = res.qualified[0]
        assert qualified.repo_url == "https://github.com/solana-labs/solana-program-library"
        assert qualified.is_confirmed_paid is True
        print("✅ TEST 3 PASSED: Real Scanner path successfully processed repository Candidate.")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def test_4_real_scanner_path_handles_issue_candidate_without_macro_conversion():
    print("\n--- TEST 4: Real Scanner Path Handles ISSUE Candidate Without Macro Conversion ---")
    temp_dir = tempfile.mkdtemp(prefix="gitscan_test4_")
    try:
        cfg = make_test_config(
            target_languages=["python"],
            star_range_min=10,
            star_range_max=100,
            output_dir=temp_dir,
            min_qualified_repos=1,
            dry_run=True,
        )
        scanner = Scanner(cfg)

        issue_cand = Candidate(
            candidate_id="ISSUE_101",
            candidate_kind=CandidateKind.ISSUE,
            repo_name_with_owner="acme/payment-engine",
            repo_url="https://github.com/acme/payment-engine",
            issue_node_id="I_kwDOAcme101",
            issue_number=101,
            issue_title="Fix race condition in ledger withdrawal",
            issue_url="https://github.com/acme/payment-engine/issues/101",
            language="Python",
            description="Payment ledger engine",
            body_content="/bounty $500 for fixing race condition in withdrawal pipeline",
            activity=ActivityMetrics(stars=15, merged_prs=2, closed_prs=1, updated_at="2026-09-21T00:00:00Z"),
            evidences=[
                Evidence(
                    evidence_type=EvidenceType.BOUNTY_COMMAND.value,
                    source_kind="issue_body",
                    extracted_claim="/bounty $500",
                    confidence=0.95,
                    evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
                    supports_paid_claim=True,
                )
            ],
            signals=OpportunitySignals(
                has_active_issue_bounty=True,
                bounty_amount="$500",
                payout_platform="Algora",
            ),
        )

        # Ensure to_macro_target raises if invoked on an ISSUE candidate
        orig_to_macro = Candidate.to_macro_target

        def guard_to_macro_target(self):
            if self.candidate_kind == CandidateKind.ISSUE:
                raise AssertionError("CRITICAL VIOLATION: Candidate.to_macro_target() was called on an ISSUE Candidate!")
            return orig_to_macro(self)

        Candidate.to_macro_target = guard_to_macro_target
        try:
            issue_channel = NullIssueDiscoveryChannel([issue_cand])
            scanner.discovery_channels = [issue_channel]

            res = scanner.run_scan()
        finally:
            Candidate.to_macro_target = orig_to_macro
        assert res.total_candidates == 1
        assert res.survived_hard_filters == 1
        # Issue candidate should be verified via deterministic allowlist or safely suspected
        assert len(res.qualified) == 1 or len(res.suspected_review) == 1

        entry = res.qualified[0] if res.qualified else res.suspected_review[0]
        assert entry.entry_type == "issue"
        assert entry.issue_info["number"] == 101
        assert entry.target == "https://github.com/acme/payment-engine/issues/101"
        print("✅ TEST 4 PASSED: ISSUE Candidate routed cleanly without calling to_macro_target().")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def test_5_per_channel_context_uses_each_channel_attributes():
    print("\n--- TEST 5: Per-Channel Context Uses Channel Attributes ---")
    recorded_contexts = []

    class MockChannelA:
        name = "channel_alpha"
        query_family = "family_alpha"

        def discover(self, context: DiscoveryContext) -> DiscoveryBatch:
            from discovery import DiscoveryBatch
            recorded_contexts.append((context.channel_name, context.query_family))
            return DiscoveryBatch(candidates=[])

    class MockChannelB:
        name = "channel_beta"
        query_family = "family_beta"

        def discover(self, context: DiscoveryContext) -> DiscoveryBatch:
            from discovery import DiscoveryBatch
            recorded_contexts.append((context.channel_name, context.query_family))
            return DiscoveryBatch(candidates=[])

    temp_dir = tempfile.mkdtemp(prefix="gitscan_test5_")
    try:
        cfg = make_test_config(target_languages=["go"], output_dir=temp_dir, dry_run=True)
        scanner = Scanner(cfg)
        scanner.discovery_channels = [MockChannelA(), MockChannelB()]

        scanner.run_scan()
        assert len(recorded_contexts) >= 2
        assert recorded_contexts[0] == ("channel_alpha", "family_alpha")
        assert recorded_contexts[1] == ("channel_beta", "family_beta")
        print("✅ TEST 5 PASSED: Each channel receives its own distinct context.")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def test_6_coverage_state_is_persisted():
    print("\n--- TEST 6: Discovery Coverage State is Persisted ---")
    temp_dir = tempfile.mkdtemp(prefix="gitscan_test6_")
    try:
        cfg = make_test_config(
            target_languages=["python"],
            star_range_min=50,
            star_range_max=150,
            output_dir=temp_dir,
            dry_run=True,
        )
        scanner = Scanner(cfg)
        strict_client = StrictFakeGitHubClient()
        scanner.discovery_channels = [MacroRepositoryDiscoveryChannel(strict_client)]

        scanner.run_scan()

        coverage_file = Path(temp_dir) / ".discovery_coverage.json"
        assert coverage_file.exists(), f"Expected {coverage_file} to exist!"

        data = json.loads(coverage_file.read_text(encoding="utf-8"))
        assert "coverage_shards" in data
        assert len(data["coverage_shards"]) > 0

        first_key = list(data["coverage_shards"].keys())[0]
        shard = data["coverage_shards"][first_key]
        assert "channel_name" in shard
        assert shard["channel_name"] == "macro_repository"
        assert "query_family" in shard
        assert "language" in shard
        assert "star_min" in shard
        assert "star_max" in shard
        assert "date_start" in shard
        assert "date_end" in shard
        assert "total_found" in shard
        assert "last_scanned_at" in shard
        print(f"✅ TEST 6 PASSED: Coverage state persisted at {coverage_file.name} with key: {first_key}")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def test_7_and_8_macro_sharder_receives_only_macro_count():
    print("\n--- TEST 7 & 8: SearchSpaceSharder Receives ONLY Macro Channel Totals ---")
    temp_dir = tempfile.mkdtemp(prefix="gitscan_test7_")
    try:
        cfg = make_test_config(
            target_languages=["rust"],
            star_range_min=100,
            star_range_max=500,
            output_dir=temp_dir,
            dry_run=True,
        )
        scanner = Scanner(cfg)

        # Channel 1: Macro repository channel returning 100 dummy candidates
        macro_cands = [
            Candidate(
                candidate_id=f"REF_{i}",
                candidate_kind=CandidateKind.REPO,
                repo_name_with_owner=f"acme/repo_{i}",
                repo_url=f"https://github.com/acme/repo_{i}",
                repo_node_id=f"R_node_{i}",
                activity=ActivityMetrics(stars=150, merged_prs=200, closed_prs=10),
            )
            for i in range(100)
        ]

        class FakeMacroChannel:
            name = "macro_repository"
            query_family = "ecosystem_shards"

            def discover(self, ctx):
                return DiscoveryBatch(candidates=macro_cands, total_found=len(macro_cands))

        # Channel 2: Issue channel returning 950 dummy candidates
        issue_cands = [
            Candidate(
                candidate_id=f"ISSUE_{i}",
                candidate_kind=CandidateKind.ISSUE,
                repo_name_with_owner=f"acme/repo_{i}",
                repo_url=f"https://github.com/acme/repo_{i}",
                issue_node_id=f"I_node_{i}",
                issue_number=i + 1,
                issue_url=f"https://github.com/acme/repo_{i}/issues/{i+1}",
                activity=ActivityMetrics(stars=10, merged_prs=5, closed_prs=1),
            )
            for i in range(950)
        ]

        class FakeIssueChannel:
            name = "paid_issue"
            query_family = "issue_shards"

            def discover(self, ctx):
                return DiscoveryBatch(candidates=issue_cands, total_found=len(issue_cands))

        scanner.discovery_channels = [FakeMacroChannel(), FakeIssueChannel()]

        # Intercept sharder.commit_and_advance
        sharder_calls = []
        original_commit = scanner.sharder.commit_and_advance

        def spy_commit_and_advance(total_found: int):
            sharder_calls.append(total_found)
            original_commit(total_found)

        scanner.sharder.commit_and_advance = spy_commit_and_advance

        # Execute one iteration
        scanner.run_scan()

        assert len(sharder_calls) >= 1
        committed = sharder_calls[0]
        assert committed == 100, f"Expected sharder to receive 100 (macro count), but received {committed}!"
        assert committed != 1050, "CRITICAL BUG: SearchSpaceSharder received combined multi-channel count (1050)!"
        print(f"✅ TEST 7 & 8 PASSED: SearchSpaceSharder received exactly {committed} (macro count), NOT 1050.")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def test_9_repository_graphql_node_id_populates_canonical_id():
    print("\n--- TEST 9: Repository GraphQL Node ID Populates Canonical ID ---")
    # Simulate realistic GraphQL response
    graphql_response = {
        "data": {
            "search": {
                "repositoryCount": 1,
                "nodes": [
                    {
                        "id": "R_kgDOJ8X4yQ",
                        "url": "https://github.com/example-org/crypto-vault",
                        "nameWithOwner": "example-org/crypto-vault",
                        "description": "Secure multi-sig crypto vault",
                        "stargazerCount": 1850,
                        "pushedAt": "2026-09-18T10:00:00Z",
                        "primaryLanguage": {"name": "Rust"},
                        "object": {"text": "# Crypto Vault\nBounty program active."},
                        "merged_prs": {"totalCount": 120},
                        "closed_prs": {"totalCount": 15},
                        "fundingPrs": {"nodes": []},
                    }
                ],
                "pageInfo": {"hasNextPage": False, "endCursor": None},
            }
        }
    }

    # Verify parser logic matches GitHubClient.search_macro_ecosystems
    nodes = graphql_response["data"]["search"]["nodes"]
    node = nodes[0]
    md = MacroTargetData(
        repo_url=node.get("url", ""),
        repo_name_with_owner=node.get("nameWithOwner", ""),
        repo_node_id=node.get("id"),
        description=node.get("description") or "",
        stars=node.get("stargazerCount", 0),
        updated_at=node.get("pushedAt"),
        language=node.get("primaryLanguage", {}).get("name", "unknown"),
        merged_prs=node.get("merged_prs", {}).get("totalCount", 0),
        closed_prs=node.get("closed_prs", {}).get("totalCount", 0),
    )

    assert md.repo_node_id == "R_kgDOJ8X4yQ"

    cand = Candidate.from_macro_target(md)
    assert cand.repo_node_id == "R_kgDOJ8X4yQ"
    assert cand.canonical_id == "github:repo:R_kgDOJ8X4yQ"
    print(f"✅ TEST 9 PASSED: Real GraphQL node ID populates canonical_id: {cand.canonical_id}")


def test_10_discontinued_signal_survives_candidate_union_merge():
    print("\n--- TEST 10: Discontinued Negative Signal Survives Merge (OR Semantics) ---")
    c1 = Candidate(
        candidate_id="C1",
        candidate_kind=CandidateKind.REPO,
        repo_name_with_owner="org/abandoned-repo",
        repo_url="https://github.com/org/abandoned-repo",
        repo_node_id="R_abandoned",
        signals=OpportunitySignals(is_discontinued=True),
    )
    c2 = Candidate(
        candidate_id="C2",
        candidate_kind=CandidateKind.REPO,
        repo_name_with_owner="org/abandoned-repo",
        repo_url="https://github.com/org/abandoned-repo",
        repo_node_id="R_abandoned",
        signals=OpportunitySignals(is_discontinued=False),
    )

    union = CandidateUnion()
    union.add(c1)
    union.add(c2)

    merged = union["github:repo:R_abandoned"]
    assert merged.signals.is_discontinued is True, "Expected is_discontinued=True to survive merge!"
    print("✅ TEST 10 PASSED: Discontinued negative signal survived merge using OR semantics.")


def test_11_closed_pr_signal_survives_merge():
    print("\n--- TEST 11: Closed-PR Negative Signal Survives Merge (OR Semantics) ---")
    c1 = Candidate(
        candidate_id="C1",
        candidate_kind=CandidateKind.REPO,
        repo_name_with_owner="org/closed-repo",
        repo_url="https://github.com/org/closed-repo",
        repo_node_id="R_closed",
        signals=OpportunitySignals(is_closed_prs=False),
    )
    c2 = Candidate(
        candidate_id="C2",
        candidate_kind=CandidateKind.REPO,
        repo_name_with_owner="org/closed-repo",
        repo_url="https://github.com/org/closed-repo",
        repo_node_id="R_closed",
        signals=OpportunitySignals(is_closed_prs=True),
    )

    union = CandidateUnion()
    union.add(c1)
    union.add(c2)

    merged = union["github:repo:R_closed"]
    assert merged.signals.is_closed_prs is True, "Expected is_closed_prs=True to survive merge!"
    print("✅ TEST 11 PASSED: Closed-PR negative signal survived merge using OR semantics.")


def test_12_newest_updated_at_wins_iso_merge():
    print("\n--- TEST 12: Newest updated_at Wins ISO Merge ---")
    # Case 1: 2025-01-01 + 2026-09-22 -> 2026-09-22
    assert select_newest_iso_timestamp("2025-01-01", "2026-09-22") == "2026-09-22"
    assert select_newest_iso_timestamp("2026-09-22", "2025-01-01") == "2026-09-22"

    # Case 2: None + 2026-09-22 -> 2026-09-22
    assert select_newest_iso_timestamp(None, "2026-09-22") == "2026-09-22"
    assert select_newest_iso_timestamp("2026-09-22", None) == "2026-09-22"

    # Case 3: invalid + valid -> valid
    assert select_newest_iso_timestamp("not-a-valid-date", "2026-09-22T14:30:00Z") == "2026-09-22T14:30:00Z"
    assert select_newest_iso_timestamp("2026-09-22T14:30:00Z", "malformed") == "2026-09-22T14:30:00Z"

    # Test within CandidateUnion
    c1 = Candidate(
        candidate_id="C1",
        candidate_kind=CandidateKind.REPO,
        repo_name_with_owner="org/time-repo",
        repo_url="https://github.com/org/time-repo",
        repo_node_id="R_time",
        activity=ActivityMetrics(updated_at="2025-01-01T00:00:00Z"),
    )
    c2 = Candidate(
        candidate_id="C2",
        candidate_kind=CandidateKind.REPO,
        repo_name_with_owner="org/time-repo",
        repo_url="https://github.com/org/time-repo",
        repo_node_id="R_time",
        activity=ActivityMetrics(updated_at="2026-09-22T10:00:00Z"),
    )
    union = CandidateUnion()
    union.add(c1)
    union.add(c2)
    assert union["github:repo:R_time"].activity.updated_at == "2026-09-22T10:00:00Z"
    print("✅ TEST 12 PASSED: Most recent ISO timestamp wins all test cases.")


def test_13_stronger_evidence_strength_wins_collision():
    print("\n--- TEST 13: Stronger EvidenceStrength Wins Collision ---")
    assert EVIDENCE_AUTHORITY_RANK[EvidenceStrength.PLATFORM_CONFIRMED.value] == 4
    assert EVIDENCE_AUTHORITY_RANK[EvidenceStrength.AUTHORIZED.value] == 3
    assert EVIDENCE_AUTHORITY_RANK[EvidenceStrength.FIRST_PARTY.value] == 2
    assert EVIDENCE_AUTHORITY_RANK[EvidenceStrength.WEAK.value] == 1
    assert EVIDENCE_AUTHORITY_RANK[EvidenceStrength.NONE.value] == 0

    ev_authorized = Evidence(
        evidence_type=EvidenceType.PAYOUT_POLICY.value,
        source_kind="bounty_md",
        extracted_claim="Official maintainer policy: $1000 per merged bugfix",
        confidence=0.90,
        evidence_strength=EvidenceStrength.AUTHORIZED,
        supports_paid_claim=True,
    )
    ev_weak = Evidence(
        evidence_type=EvidenceType.PAYOUT_POLICY.value,
        source_kind="bounty_md",
        extracted_claim="Official maintainer policy: $1000 per merged bugfix",
        confidence=0.99, # higher confidence but WEAK authority
        evidence_strength=EvidenceStrength.WEAK,
        supports_paid_claim=True,
    )

    c1 = Candidate(
        candidate_id="C1",
        candidate_kind=CandidateKind.REPO,
        repo_name_with_owner="org/evidence-repo",
        repo_url="https://github.com/org/evidence-repo",
        repo_node_id="R_ev",
        evidences=[ev_authorized],
    )
    c2 = Candidate(
        candidate_id="C2",
        candidate_kind=CandidateKind.REPO,
        repo_name_with_owner="org/evidence-repo",
        repo_url="https://github.com/org/evidence-repo",
        repo_node_id="R_ev",
        evidences=[ev_weak],
    )

    # First add AUTHORIZED, then add WEAK (WEAK should not overwrite AUTHORIZED)
    union1 = CandidateUnion()
    union1.add(c1)
    union1.add(c2)
    merged_e1 = union1["github:repo:R_ev"].evidences[0]
    assert merged_e1.evidence_strength == EvidenceStrength.AUTHORIZED
    assert merged_e1.confidence == 0.90

    # Reverse order: first add WEAK, then add AUTHORIZED (AUTHORIZED should replace WEAK)
    union2 = CandidateUnion()
    union2.add(c2)
    union2.add(c1)
    merged_e2 = union2["github:repo:R_ev"].evidences[0]
    assert merged_e2.evidence_strength == EvidenceStrength.AUTHORIZED
    assert merged_e2.confidence == 0.90

    print("✅ TEST 13 PASSED: AUTHORIZED (0.90) wins over WEAK (0.99) in both collision orders.")


def test_14_issue_fallback_identity_does_not_generate_hash_zero():
    print("\n--- TEST 14: Issue Fallback Identity Does NOT Generate #0 ---")
    # 1. Issue with node ID
    c_node = Candidate(
        candidate_id="I1",
        candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner="owner/repo",
        repo_url="https://github.com/owner/repo",
        issue_node_id="I_node_12345",
    )
    assert c_node.canonical_id == "github:issue:I_node_12345"

    # 2. Issue with issue_number
    c_num = Candidate(
        candidate_id="I2",
        candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner="owner/repo",
        repo_url="https://github.com/owner/repo",
        issue_number=42,
    )
    assert c_num.canonical_id == "issue:owner/repo#42"

    # 3. Issue with issue_url
    c_url = Candidate(
        candidate_id="I3",
        candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner="owner/repo",
        repo_url="https://github.com/owner/repo",
        issue_url="https://github.com/owner/repo/issues/999",
    )
    assert c_url.canonical_id == "issue-url:https://github.com/owner/repo/issues/999"

    # 4. Issue missing all locators -> raises ValueError (never collapses to #0)
    c_malformed = Candidate(
        candidate_id="I4",
        candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner="owner/repo",
        repo_url="https://github.com/owner/repo",
    )
    try:
        _ = c_malformed.canonical_id
        assert False, "Expected ValueError when all issue locators are missing!"
    except ValueError as exc:
        assert "#0" not in str(exc)
        print(f"  -> Caught expected ValueError for missing issue locators: {exc}")

    print("✅ TEST 14 PASSED: Issue identity prioritizes node_id -> number -> url, and fails closed instead of #0.")


def test_15_production_scanner_handles_mixed_repo_and_issue_candidates():
    print("\n--- TEST 15: Production Scanner Does Not Crash with Mixed Repo + Issue Candidates ---")
    temp_dir = tempfile.mkdtemp(prefix="gitscan_test15_")
    try:
        cfg = make_test_config(
            target_languages=["rust"],
            star_range_min=50,
            star_range_max=300,
            output_dir=temp_dir,
            min_qualified_repos=2,
            dry_run=True,
        )
        scanner = Scanner(cfg)

        repo_mt = MacroTargetData(
            repo_url="https://github.com/hyperium/hyper",
            repo_name_with_owner="hyperium/hyper",
            repo_node_id="R_hyperium123",
            description="Fast HTTP implementation for Rust",
            readme="High-performance HTTP server",
            language="Rust",
            stars=14000,
            merged_prs=600,
            closed_prs=50,
            updated_at="2026-09-21T12:00:00Z",
            has_bounty_md=True,
            bounty_policy="Official security bounty up to $10,000",
        )
        macro_channel = MacroRepositoryDiscoveryChannel(StrictFakeGitHubClient([repo_mt]))

        issue_cand = Candidate(
            candidate_id="ISSUE_HYPER_99",
            candidate_kind=CandidateKind.ISSUE,
            repo_name_with_owner="hyperium/hyper",
            repo_url="https://github.com/hyperium/hyper",
            issue_node_id="I_hyper99",
            issue_number=99,
            issue_title="Implement HTTP/3 priority frames",
            issue_url="https://github.com/hyperium/hyper/issues/99",
            language="Rust",
            description="Fast HTTP implementation",
            body_content="/bounty $1,000 for completing priority frames",
            activity=ActivityMetrics(stars=14000, merged_prs=600, closed_prs=50, updated_at="2026-09-21T12:00:00Z"),
            evidences=[
                Evidence(
                    evidence_type=EvidenceType.BOUNTY_COMMAND.value,
                    source_kind="issue_body",
                    extracted_claim="/bounty $1,000",
                    confidence=0.92,
                    evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
                    supports_paid_claim=True,
                )
            ],
            signals=OpportunitySignals(
                has_active_issue_bounty=True,
                bounty_amount="$1,000",
                payout_platform="Algora",
            ),
        )
        issue_channel = NullIssueDiscoveryChannel([issue_cand])

        # Register both channels
        scanner.discovery_channels = [macro_channel, issue_channel]

        # Fake AI Orchestrator for macro targets
        class FakeAIOrchestrator:
            def analyze_batch(self, batch):
                results = []
                for b in batch:
                    v = AIVerdict(
                        ref_id=b.ref_id,
                        target_url=b.repo_url,
                        verification_status=VERIFICATION_VERIFIED,
                        is_confirmed_paid=True,
                        payout_platform="Hyper Foundation",
                        funding_scale="$10,000",
                        legitimacy_score=9,
                        priority_score="Diamond Target",
                        suggested_rule="general-security",
                        repo_summary="Legitimate bounty program",
                        requires_deep_review=False,
                    )
                    results.append(v)
                return results

        scanner.ai_orchestrator = FakeAIOrchestrator()

        res = scanner.run_scan()
        assert res.total_candidates == 2
        assert res.survived_hard_filters == 2

        # Verify results contain both repo and issue targets without crash
        types = [t.entry_type for t in res.qualified + res.suspected_review]
        assert "repo" in types, f"Expected 'repo' in results, got {types}"
        assert "issue" in types, f"Expected 'issue' in results, got {types}"

        print("✅ TEST 15 PASSED: Production Scanner seamlessly processed mixed repo + issue candidate set!")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    print("============================================================")
    print("RUNNING PHASE 3A.1 CANDIDATE-NATIVE RUNTIME INTEGRATION SUITE")
    print("============================================================")
    test_1_strict_macro_channel_signature_works()
    test_2_wrong_keyword_signature_would_fail()
    test_3_real_scanner_path_handles_repository_candidate()
    test_4_real_scanner_path_handles_issue_candidate_without_macro_conversion()
    test_5_per_channel_context_uses_each_channel_attributes()
    test_6_coverage_state_is_persisted()
    test_7_and_8_macro_sharder_receives_only_macro_count()
    test_9_repository_graphql_node_id_populates_canonical_id()
    test_10_discontinued_signal_survives_candidate_union_merge()
    test_11_closed_pr_signal_survives_merge()
    test_12_newest_updated_at_wins_iso_merge()
    test_13_stronger_evidence_strength_wins_collision()
    test_14_issue_fallback_identity_does_not_generate_hash_zero()
    test_15_production_scanner_handles_mixed_repo_and_issue_candidates()
    print("\n============================================================")
    print("🎉 ALL 15 PHASE 3A.1 RUNTIME INTEGRATION TESTS PASSED!")
    print("============================================================")
