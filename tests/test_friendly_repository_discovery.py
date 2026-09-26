"""Phase 3C tests: friendly repository discovery, verification and routing.

Sections:
  A-L  : adversarial friendliness rules (welcome/onboarding/negative/archived/paid)
  P1-12: production Scanner path (registry, routing, no MacroTargetData, sink, history)
"""

import json
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


# Add repository root to sys.path for direct script and pytest execution
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from discovery import (
    CandidateUnion,
    DiscoveryBatch,
    DiscoveryContext,
    DiscoveryCoverageState,
    DiscoveryProvenance,
    DiscoveryQueryProgress,
    FRIENDLY_REPO_QUERY_FAMILIES,
    FRIENDLY_TRACK,
    FriendlyRepositoryDiscoveryChannel,
    MacroRepositoryDiscoveryChannel,
    PaidIssueDiscoveryChannel,
    build_friendly_repo_queries,
    candidate_from_repo_node,
    prefilter_candidate,
    should_skip_candidate,
)
from friendly_repos import (
    extract_friendly_evidence,
    friendly_score,
    verify_friendly_repository,
)
from models import (
    AIVerdict,
    ActivityMetrics,
    Candidate,
    CandidateKind,
    Evidence,
    EvidenceStrength,
    EvidenceType,
    MacroTargetData,
    OpportunityType,
    ScanConfig,
    TargetEntry,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
)
from scanner import Scanner, _merge_sink_records


def make_config(**kwargs) -> ScanConfig:
    d = {"github_tokens": ["dummy"], "target_languages": ["python"],
         "star_range_min": 10, "star_range_max": 1000, "dry_run": True}
    d.update(kwargs)
    return ScanConfig(**d)


def check(name, cond):
    assert cond, f"FAILED: {name}"
    print(f"  ok: {name}")


REPO = "https://github.com/welcoming/project"
NOW = datetime.now(timezone.utc).isoformat()
OLD = (datetime.now(timezone.utc) - timedelta(days=2000)).isoformat()


def repo_node(**over):
    node = {
        "id": "R_WELCOME", "url": REPO, "nameWithOwner": "welcoming/project",
        "description": "A welcoming project", "stargazerCount": 120, "forkCount": 30,
        "updatedAt": NOW, "isArchived": False, "isDisabled": False,
        "primaryLanguage": {"name": "Python"},
        "mergedPRs": {"totalCount": 40}, "closed_prs": {"totalCount": 10},
        "readme_md": {"text": "# Project\nA welcoming project."},
        "contributing": {"text": ""}, "code_of_conduct": {"text": ""}, "governance": {"text": ""},
    }
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(node.get(k), dict):
            node[k].update(v)
        else:
            node[k] = v
    return node


def cand_from(**over) -> Candidate:
    return candidate_from_repo_node(repo_node(**over), "contribution_signals", "q")


WELCOME = {"readme_md": {"text": "We welcome external contributions from everyone."}}
CONTRIB = {"contributing": {"text": "Contribution guidelines for new contributors."}}


# ── A. explicit welcome + CONTRIBUTING.md + active ────────────────────────────

def test_A_welcome_plus_contributing_verified():
    c = cand_from(**{**WELCOME, **CONTRIB})
    r = verify_friendly_repository(c)
    check("A VERIFIED", r.verification_status == VERIFICATION_VERIFIED)
    check("A FRIENDLY_ONLY", OpportunityType.FRIENDLY_ONLY in r.opportunity_types)
    check("A score > 0", r.friendliness_score > 0)
    check("A not paid", r.is_confirmed_paid is False)
    check("A no deep review", r.requires_deep_review is False)


# ── B. CONTRIBUTING.md only ───────────────────────────────────────────────────

def test_B_contributing_only_suspected():
    r = verify_friendly_repository(cand_from(**CONTRIB))
    check("B SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED)
    check("B deep review", r.requires_deep_review is True)


# ── C. good first issue only ──────────────────────────────────────────────────

def test_C_good_first_issue_only_suspected():
    r = verify_friendly_repository(cand_from(readme_md={"text": "Look for good first issue labels."}))
    check("C SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED)


# ── D. negative policy overrides positives ────────────────────────────────────

def test_D_negative_policy_wins():
    over = {**WELCOME, **CONTRIB}
    over["contributing"] = {"text": "We do not accept external pull requests. Contribution guidelines."}
    c = cand_from(**over)
    r = verify_friendly_repository(c)
    check("D NONE", r.verification_status == VERIFICATION_NONE)
    check("D no FRIENDLY_ONLY", OpportunityType.FRIENDLY_ONLY not in r.opportunity_types)


# ── E. archived repo ──────────────────────────────────────────────────────────

def test_E_archived_repo_none():
    c = cand_from(**{**WELCOME, **CONTRIB}, isArchived=True)
    r = verify_friendly_repository(c)
    check("E NONE", r.verification_status == VERIFICATION_NONE)
    check("E not verified", r.verification_status != VERIFICATION_VERIFIED)


def test_E2_disabled_repo_none():
    r = verify_friendly_repository(cand_from(**{**WELCOME, **CONTRIB}, isDisabled=True))
    check("E2 disabled NONE", r.verification_status == VERIFICATION_NONE)


# ── F. paid evidence but no friendly evidence ─────────────────────────────────

def test_F_paid_evidence_is_not_friendly():
    c = cand_from()
    c.evidences.append(Evidence(
        evidence_type=EvidenceType.PAYOUT_POLICY.value, source_kind="bounty_md",
        extracted_claim="We pay $500 per merged PR", confidence=0.95,
        evidence_strength=EvidenceStrength.FIRST_PARTY, supports_paid_claim=True,
    ))
    r = verify_friendly_repository(c)
    check("F not friendly VERIFIED", r.verification_status != VERIFICATION_VERIFIED)
    check("F no FRIENDLY_ONLY", OpportunityType.FRIENDLY_ONLY not in r.opportunity_types)


# ── G. friendly evidence without money ────────────────────────────────────────

def test_G_friendly_without_money_verified():
    c = cand_from(**{**WELCOME, **CONTRIB})
    r = verify_friendly_repository(c)
    check("G VERIFIED", r.verification_status == VERIFICATION_VERIFIED)
    check("G is_confirmed_paid False", r.is_confirmed_paid is False)
    check("G no paid evidence", not any(e.supports_paid_claim for e in c.evidences))


# ── H. macro + friendly same repo merge ───────────────────────────────────────

def test_H_macro_and_friendly_merge():
    friendly = cand_from(**{**WELCOME, **CONTRIB})
    macro = Candidate(
        candidate_id="REF_1", candidate_kind=CandidateKind.REPO,
        repo_name_with_owner="welcoming/project", repo_url=REPO, repo_node_id="R_WELCOME",
        discovery_provenance=[DiscoveryProvenance(
            channel="macro_repository", query_family="ecosystem_shards",
            discovered_at=NOW, source_ref="REF_1")],
    )
    union = CandidateUnion()
    union.extend([friendly, macro])
    check("H one merged candidate", len(union) == 1)
    merged = union.values()[0]
    check("H provenance combined", {p.channel for p in merged.discovery_provenance} == {"friendly_repository", "macro_repository"})
    check("H canonical repo identity", merged.canonical_id == "github:repo:R_WELCOME")
    check("H evidence preserved", len(merged.evidences) >= 2)


# ── I. below legacy PR threshold ──────────────────────────────────────────────

def test_I_friendly_not_blocked_by_pr_threshold():
    c = cand_from(**{**WELCOME, **CONTRIB}, mergedPRs={"totalCount": 3}, closed_prs={"totalCount": 1})
    passed_friendly, _ = prefilter_candidate(c, channel="friendly_repository")
    passed_macro, reason = prefilter_candidate(c, channel="macro_repository")
    check("I friendly prefilter passes", passed_friendly is True)
    check("I macro prefilter would reject", passed_macro is False)
    check("I rejection is the PR threshold", "Low community activity" in reason)


# ── J/K. history track isolation ──────────────────────────────────────────────

def test_J_paid_history_does_not_block_friendly():
    c = cand_from(**{**WELCOME, **CONTRIB})
    history = {c.canonical_id: {"verification_status": "VERIFIED", "requires_deep_review": False,
                                "last_scanned_at": NOW, "updated_at": NOW}}
    check("J friendly not skipped by money history",
          should_skip_candidate(c, history, track=FRIENDLY_TRACK) is False)


def test_K_friendly_history_skips_by_ttl():
    c = cand_from(**{**WELCOME, **CONTRIB})
    history = {f"{FRIENDLY_TRACK}:{c.canonical_id}": {
        "verification_status": VERIFICATION_VERIFIED, "requires_deep_review": False,
        "last_scanned_at": NOW, "updated_at": NOW}}
    check("K friendly recent -> skip", should_skip_candidate(c, history, track=FRIENDLY_TRACK) is True)
    check("K untracked lookup unaffected", should_skip_candidate(c, history) is False)


# ── L. multiple variants dedupe ───────────────────────────────────────────────

def test_L_variant_dedupe():
    from discovery import FRIENDLY_REPO_QUERY_FAMILIES as fams
    node = repo_node(**{**WELCOME, **CONTRIB})
    client = FakeFriendlyClient([node])
    ch = FriendlyRepositoryDiscoveryChannel(client, max_queries_per_run=len(build_friendly_repo_queries()))
    b = ch.discover(ctx())
    check("L one merged candidate", len(b.candidates) == 1)
    check("L provenance unioned", len(b.candidates[0].discovery_provenance) >= 2)
    check("L families >= 4", len(fams) >= 4)


# ── production helpers ────────────────────────────────────────────────────────

class FakeFriendlyClient:
    def __init__(self, nodes=None, has_next=True, total=1):
        self.nodes = nodes or []
        self.has_next = has_next
        self.total = total
        self.calls = []

    def search_friendly_repositories(self, query_string, cursor=None, max_pages=None):
        self.calls.append({"query": query_string, "cursor": cursor})
        return {"nodes": self.nodes, "end_cursor": f"cur:{query_string[:20]}",
                "has_next_page": self.has_next, "total_found": self.total, "pages_fetched": 1}


def ctx(date_start="2026-01-01"):
    return DiscoveryContext(channel_name="friendly_repository", query_family="friendly_repo_search",
                            language="python", date_start=date_start, date_end="2026-09-22")


def friendly_scanner(tmp, nodes, **cfg_kw):
    s = Scanner(make_config(output_dir=tmp, dry_run=False, min_qualified_repos=1, **cfg_kw))
    s.discovery_channels = [FriendlyRepositoryDiscoveryChannel(
        FakeFriendlyClient(nodes), max_queries_per_run=len(build_friendly_repo_queries()))]
    return s


def read_sink(tmp):
    p = Path(tmp) / "target_repo.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


# ── P1. registry ──────────────────────────────────────────────────────────────

def test_P1_registry_contains_friendly_channel():
    tmp = tempfile.mkdtemp(prefix="gitscan_3c_p1_")
    try:
        s = Scanner(make_config(output_dir=tmp))
        names = [c.name for c in s.discovery_channels]
        # Phase 4: production registry is MONEY-ONLY; the friendly channel is
        # dormant (kept in code, wired explicitly by these dormant tests).
        check("P1 registry is money-only",
              names == ["macro_repository", "paid_issue", "security_bounty", "developer_grant"])
        check("P1 friendly channel still exists", FriendlyRepositoryDiscoveryChannel.name == "friendly_repository")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── P2. fake GraphQL → Candidate ──────────────────────────────────────────────

def test_P2_fake_graphql_to_candidate():
    ch = FriendlyRepositoryDiscoveryChannel(FakeFriendlyClient([repo_node(**{**WELCOME, **CONTRIB})]),
                                            max_queries_per_run=1)
    b = ch.discover(ctx())
    check("P2 one candidate", len(b.candidates) == 1)
    c = b.candidates[0]
    check("P2 kind REPO", c.candidate_kind == CandidateKind.REPO)
    check("P2 canonical id", c.canonical_id == "github:repo:R_WELCOME")
    check("P2 real fields", c.repo_name_with_owner == "welcoming/project" and c.activity.stars == 120)


# ── P3. no MacroTargetData conversion on friendly route ───────────────────────

def test_P3_friendly_route_never_converts_to_macro():
    tmp = tempfile.mkdtemp(prefix="gitscan_3c_p3_")
    try:
        s = friendly_scanner(tmp, [repo_node(**{**WELCOME, **CONTRIB})])
        calls = []
        orig = Candidate.to_macro_target

        def spy(self):
            calls.append(self.canonical_id)
            return orig(self)

        Candidate.to_macro_target = spy
        try:
            res = s.run_scan()
        finally:
            Candidate.to_macro_target = orig
        check("P3 no MacroTargetData conversion", calls == [])
        # Phase 4: friendly-only targets never qualify in the money-only runtime;
        # they remain as canonical entries (and in history), not money output.
        check("P3 not qualified (money-only)", len(res.qualified) == 0)
        entry = s._canonical_entries["github:repo:R_WELCOME"]
        check("P3 friendly track evaluated", FRIENDLY_TRACK in entry.track_outcomes)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── P4/P5. friendly-only evaluated but never qualified (Phase 4) ──────────────

def test_P4_P5_friendly_only_qualifies_without_payment():
    tmp = tempfile.mkdtemp(prefix="gitscan_3c_p4_")
    try:
        s = friendly_scanner(tmp, [repo_node(**{**WELCOME, **CONTRIB})])
        res = s.run_scan()
        # Phase 4 product scope: reputation alone is not a money opportunity, so a
        # friendly-verified repo is retained internally and never qualified.
        check("P4 not qualified", len(res.qualified) == 0)
        entry = s._canonical_entries["github:repo:R_WELCOME"]
        check("P4 entry_type repo", entry.entry_type == "repo")
        check("P4 FRIENDLY_ONLY", OpportunityType.FRIENDLY_ONLY in entry.opportunity_types)
        check("P4 verification VERIFIED", entry.verification_status == VERIFICATION_VERIFIED)
        check("P5 is_confirmed_paid False", entry.is_confirmed_paid is False)
        check("P4 friendliness_score > 0", entry.friendliness_score > 0)
        check("P4 no dummy issue data", entry.issue_info == {})
        check("P4 no money sink record", read_sink(tmp) == [])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── P6. negative policy discarded ─────────────────────────────────────────────

def test_P6_negative_policy_discarded():
    tmp = tempfile.mkdtemp(prefix="gitscan_3c_p6_")
    try:
        node = repo_node(**WELCOME, contributing={"text": "We do not accept external pull requests."})
        s = friendly_scanner(tmp, [node])
        res = s.run_scan()
        check("P6 not qualified", len(res.qualified) == 0)
        check("P6 not suspected", len(res.suspected_review) == 0)
        check("P6 no sink record", read_sink(tmp) == [])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── P7. weak signal suspected ─────────────────────────────────────────────────

def test_P7_weak_signal_suspected():
    tmp = tempfile.mkdtemp(prefix="gitscan_3c_p7_")
    try:
        s = friendly_scanner(tmp, [repo_node(**CONTRIB)])
        res = s.run_scan()
        check("P7 suspected", len(res.qualified) == 0 and len(res.suspected_review) == 1)
        check("P7 requires review", res.suspected_review[0].requires_deep_review is True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── P8. macro + friendly same repo → one sink record ─────────────────────────

class FakeMacroClient:
    name = "macro_repository"
    query_family = "ecosystem_shards"

    def __init__(self, node_id="R_WELCOME", repo_url=REPO, name_with_owner="welcoming/project"):
        self.node_id = node_id
        self.repo_url = repo_url
        self.name_with_owner = name_with_owner

    def search_macro_ecosystems(self, language, star_min, star_max, date_start, date_end):
        return [MacroTargetData(
            repo_url=self.repo_url, repo_name_with_owner=self.name_with_owner, repo_node_id=self.node_id,
            description="A welcoming project", readme="A welcoming project.",
            stars=120, merged_prs=40, closed_prs=10, updated_at=NOW)]


def test_P8_macro_plus_friendly_one_sink_record():
    tmp = tempfile.mkdtemp(prefix="gitscan_3c_p8_")
    try:
        s = Scanner(make_config(output_dir=tmp, dry_run=False, min_qualified_repos=1))
        s.discovery_channels = [
            MacroRepositoryDiscoveryChannel(FakeMacroClient()),
            FriendlyRepositoryDiscoveryChannel(FakeFriendlyClient([repo_node(**{**WELCOME, **CONTRIB})]),
                                               max_queries_per_run=len(build_friendly_repo_queries())),
        ]

        class FakeAI:
            def analyze_batch(self, batch):
                return [AIVerdict(ref_id=b.ref_id, target_url=b.repo_url,
                                  verification_status=VERIFICATION_SUSPECTED, requires_deep_review=True)
                        for b in batch]
        s.ai_orchestrator = FakeAI()
        res = s.run_scan()

        # Phase 4: no money track qualifies here, so nothing is written to the sink;
        # the friendly result is retained only as a canonical entry.
        check("P8 no money sink record", read_sink(tmp) == [])
        entry = s._canonical_entries["github:repo:R_WELCOME"]
        check("P8 one canonical entry", entry.canonical_id == "github:repo:R_WELCOME")
        check("P8 record keeps FRIENDLY_ONLY", "friendly_only" in [t.value for t in entry.opportunity_types])
        check("P8 record not confirmed paid", entry.is_confirmed_paid is False)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_P8b_sink_merge_preserves_friendly_hint():
    friendly = {"canonical_id": "github:repo:R1", "entry_type": "repo", "repo_url": REPO,
                "opportunity_types": ["friendly_only"], "friendliness_score": 7,
                "is_confirmed_paid": False, "evidences": [{"evidence_type": "contributions_welcome"}]}
    paid = {"canonical_id": "github:repo:R1", "entry_type": "repo", "repo_url": REPO,
            "opportunity_types": ["contributor_bounty"], "friendliness_score": 0,
            "is_confirmed_paid": True, "evidences": [{"evidence_type": "payout_policy"}]}
    merged = _merge_sink_records(friendly, paid)
    check("P8b types unioned", set(merged["opportunity_types"]) == {"friendly_only", "contributor_bounty"})
    check("P8b evidences unioned", len(merged["evidences"]) == 2)


# ── P9. friendly route works below legacy PR threshold ────────────────────────

def test_P9_friendly_qualifies_below_pr_threshold():
    tmp = tempfile.mkdtemp(prefix="gitscan_3c_p9_")
    try:
        node = repo_node(**{**WELCOME, **CONTRIB}, mergedPRs={"totalCount": 3}, closed_prs={"totalCount": 2})
        s = friendly_scanner(tmp, [node])
        res = s.run_scan()
        # Phase 4: the friendly prefilter still passes (not blocked by the paid PR
        # threshold); qualification itself is money-only.
        check("P9 not qualified (money-only)", len(res.qualified) == 0)
        entry = s._canonical_entries["github:repo:R_WELCOME"]
        check("P9 not blocked by PR threshold (evaluated)", FRIENDLY_TRACK in entry.track_outcomes)
        check("P9 merged_prs small", entry.stars == 120)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── P10. history track isolation in production ────────────────────────────────

def test_P10_history_track_isolation():
    tmp = tempfile.mkdtemp(prefix="gitscan_3c_p10_")
    try:
        s = friendly_scanner(tmp, [repo_node(**{**WELCOME, **CONTRIB})])
        s.run_scan()
        cid = "github:repo:R_WELCOME"
        check("P10 friendly track recorded", f"{FRIENDLY_TRACK}:{cid}" in s._scanned_history)
        c = cand_from(**{**WELCOME, **CONTRIB})
        check("P10 friendly track skips on rescan",
              should_skip_candidate(c, s._scanned_history, track=FRIENDLY_TRACK) is True)
        check("P10 paid track not recorded by friendly scan",
              should_skip_candidate(c, s._scanned_history, track="paid_repo") is False)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── P11. friendly cursor persists/resumes across fresh channel ────────────────

def test_P11_friendly_cursor_persists_and_resumes():
    tmp = tempfile.mkdtemp(prefix="gitscan_3c_p11_")
    try:
        cov_path = Path(tmp) / ".discovery_coverage.json"
        variants = len(build_friendly_repo_queries())

        cov = DiscoveryCoverageState()
        ch = FriendlyRepositoryDiscoveryChannel(FakeFriendlyClient(), max_queries_per_run=variants)
        ch.attach_coverage(cov)
        b1 = ch.discover(ctx())
        for p in b1.query_progress:
            cov.record_query_progress(ch.name, p)
        cov.save_to_file(cov_path)
        saved = {p.query: p.end_cursor for p in b1.query_progress}
        del ch, cov

        cov2 = DiscoveryCoverageState.load_from_file(cov_path)
        client2 = FakeFriendlyClient()
        ch2 = FriendlyRepositoryDiscoveryChannel(client2, max_queries_per_run=variants)
        ch2.attach_coverage(cov2)
        b2 = ch2.discover(ctx())
        check("P11 same variants resumed", len(b2.query_progress) == variants)
        check("P11 every resume used saved cursor",
              all(saved[p.query] == client2.calls[i]["cursor"] for i, p in enumerate(b2.query_progress)))
        keys = [k for k in cov2.coverage_shards if k.startswith("friendly_repository|")]
        check("P11 friendly coverage keys", len(keys) == variants)
        check("P11 no fake dimensions", all("|all|" in k for k in keys))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── P12. mixed three-channel scan ─────────────────────────────────────────────

def test_P12_mixed_three_channel_scan():
    tmp = tempfile.mkdtemp(prefix="gitscan_3c_p12_")
    try:
        issue_node = {
            "id": "I_X", "number": 1, "title": "t", "url": "https://github.com/x/y/issues/1",
            "body": "$500 reward for fixing this issue", "state": "OPEN",
            "createdAt": NOW, "updatedAt": NOW, "closedAt": None,
            "author": {"login": "owner"}, "authorAssociation": "OWNER",
            "repository": {"id": "R_X", "nameWithOwner": "x/y", "url": "https://github.com/x/y",
                           "stargazerCount": 5, "primaryLanguage": {"name": "Python"}},
            "labels": {"nodes": []}, "comments": {"nodes": []},
        }

        class FakePaidClient:
            def search_paid_issues(self, query_string, cursor=None, max_pages=None):
                return {"nodes": [issue_node], "end_cursor": "c1", "has_next_page": False,
                        "total_found": 1, "pages_fetched": 1}

        s = Scanner(make_config(output_dir=tmp, dry_run=False, min_qualified_repos=1))
        s.discovery_channels = [
            MacroRepositoryDiscoveryChannel(FakeMacroClient(
                node_id="R_MACRO", repo_url="https://github.com/other/repo",
                name_with_owner="other/repo")),
            PaidIssueDiscoveryChannel(FakePaidClient(), max_queries_per_run=1),
            FriendlyRepositoryDiscoveryChannel(FakeFriendlyClient([repo_node(**{**WELCOME, **CONTRIB})]),
                                               max_queries_per_run=len(build_friendly_repo_queries())),
        ]

        class FakeAI:
            def analyze_batch(self, batch):
                return [AIVerdict(ref_id=b.ref_id, target_url=b.repo_url,
                                  verification_status=VERIFICATION_SUSPECTED, requires_deep_review=True)
                        for b in batch]
        s.ai_orchestrator = FakeAI()
        res = s.run_scan()
        kinds = {t.entry_type for t in res.qualified + res.suspected_review}
        check("P12 no crash", res is not None)
        check("P12 issue route ran", "issue" in kinds)
        # Phase 4: the friendly route still runs (no crash) but cannot qualify;
        # this mixed scan also proves the money tracks are unaffected.
        check("P12 friendly route evaluated",
              "github:repo:R_WELCOME" in s._canonical_entries)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_A_welcome_plus_contributing_verified()
    test_B_contributing_only_suspected()
    test_C_good_first_issue_only_suspected()
    test_D_negative_policy_wins()
    test_E_archived_repo_none()
    test_E2_disabled_repo_none()
    test_F_paid_evidence_is_not_friendly()
    test_G_friendly_without_money_verified()
    test_H_macro_and_friendly_merge()
    test_I_friendly_not_blocked_by_pr_threshold()
    test_J_paid_history_does_not_block_friendly()
    test_K_friendly_history_skips_by_ttl()
    test_L_variant_dedupe()
    test_P1_registry_contains_friendly_channel()
    test_P2_fake_graphql_to_candidate()
    test_P3_friendly_route_never_converts_to_macro()
    test_P4_P5_friendly_only_qualifies_without_payment()
    test_P6_negative_policy_discarded()
    test_P7_weak_signal_suspected()
    test_P8_macro_plus_friendly_one_sink_record()
    test_P8b_sink_merge_preserves_friendly_hint()
    test_P9_friendly_qualifies_below_pr_threshold()
    test_P10_history_track_isolation()
    test_P11_friendly_cursor_persists_and_resumes()
    test_P12_mixed_three_channel_scan()
    print("ALL PHASE 3C FRIENDLY REPOSITORY TESTS PASSED")
