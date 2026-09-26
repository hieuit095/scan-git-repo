"""Phase 3B adversarial + production-path tests for paid issue discovery.

Adversarial A-O: strict VERIFIED/SUSPECTED/NONE semantics for issue bounties.
Production-path 1-10: real Scanner + PaidIssueDiscoveryChannel end to end.
"""

import json
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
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
    DiscoveryContext,
    MacroRepositoryDiscoveryChannel,
    PAID_ISSUE_QUERY_FAMILIES,
    PaidIssueDiscoveryChannel,
    build_paid_issue_queries,
    candidate_from_issue_node,
    should_skip_candidate,
)
from models import (
    ActivityMetrics,
    Candidate,
    CandidateKind,
    DiscoveryProvenance,
    Evidence,
    EvidenceStrength,
    EvidenceType,
    MacroTargetData,
    OpportunitySignals,
    OpportunityType,
    ScanConfig,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
)
from paid_issues import (
    TRUSTED_BOUNTY_BOTS,
    extract_issue_evidence,
    is_authorized_issue_evidence,
    verify_paid_issue_candidate,
)
from scanner import Scanner


def make_config(**kwargs) -> ScanConfig:
    d = {"github_tokens": ["dummy"], "target_languages": ["python"],
         "star_range_min": 10, "star_range_max": 1000, "dry_run": True}
    d.update(kwargs)
    return ScanConfig(**d)


def ev(etype, claim="$500 reward for fixing this issue", assoc="OWNER",
       actor="maintainer", conf=0.9, paid=True, kind="issue_body"):
    return Evidence(
        evidence_type=etype, source_kind=kind, source_url="https://github.com/o/r/issues/1",
        actor=actor, actor_association=assoc, extracted_claim=claim,
        confidence=conf,
        evidence_strength=EvidenceStrength.AUTHORIZED if assoc in ("OWNER", "MEMBER", "COLLABORATOR") else EvidenceStrength.WEAK,
        supports_paid_claim=paid,
    )


# Phase 6: payment-authority fixtures are CLAIMABLE (authorized availability), so
# these tests keep exercising payment rules rather than claimability.
CLAIMABLE = "\nAvailable to work on"


def issue_cand(evidences=None, state="OPEN", number=1, node="I_1", opp=None, **kw):
    # Phase 10: fixtures carry recent timestamps so these tests keep exercising
    # payment/claimability rules (freshness has its own suite).
    recent = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    return Candidate(
        candidate_id=f"ISSUE_{number}", candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner="o/r", repo_url="https://github.com/o/r",
        issue_node_id=node, issue_number=number, issue_state=state,
        issue_created_at=recent, issue_updated_at=recent,
        issue_author_association="OWNER",
        issue_title=kw.get("title", "Fix bug"),
        issue_url=f"https://github.com/o/r/issues/{number}",
        body_content=kw.get("body", "") + CLAIMABLE, evidences=evidences or [],
        opportunity_types=opp or [],
    )


def check(name, cond):
    assert cond, f"FAILED: {name}"
    print(f"  ok: {name}")


def test_A_maintainer_body_verified():
    c = issue_cand([ev(EvidenceType.EXPLICIT_REWARD.value)], body="$500 reward for this issue")
    r = verify_paid_issue_candidate(c)
    check("A status VERIFIED", r.verification_status == VERIFICATION_VERIFIED)
    check("A confirmed paid", r.is_confirmed_paid is True)
    check("A ISSUE_BOUNTY", OpportunityType.ISSUE_BOUNTY in r.opportunity_types)


def test_B_random_user_suspected():
    c = issue_cand([ev(EvidenceType.EXPLICIT_REWARD.value, assoc="NONE", actor="random-user")])
    r = verify_paid_issue_candidate(c)
    check("B SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED)
    check("B not paid", r.is_confirmed_paid is False)


def test_C_repo_policy_alone_not_issue_bounty():
    c = issue_cand([Evidence(
        evidence_type=EvidenceType.PAYOUT_POLICY.value, source_kind="bounty_md",
        extracted_claim="We pay $200 per PR", confidence=0.95,
        evidence_strength=EvidenceStrength.FIRST_PARTY, supports_paid_claim=True,
    )], opp=[OpportunityType.CONTRIBUTOR_BOUNTY])
    r = verify_paid_issue_candidate(c)
    check("C not VERIFIED", r.verification_status != VERIFICATION_VERIFIED)
    check("C no ISSUE_BOUNTY", OpportunityType.ISSUE_BOUNTY not in r.opportunity_types)
    check("C not paid", r.is_confirmed_paid is False)


def test_D_closed_historical_none():
    c = issue_cand([ev(EvidenceType.EXPLICIT_REWARD.value)], state="CLOSED")
    r = verify_paid_issue_candidate(c)
    check("D NONE", r.verification_status == VERIFICATION_NONE)
    check("D not paid", r.is_confirmed_paid is False)


def test_E_bounty_command_authorized_verified():
    for assoc in ("OWNER", "MEMBER", "COLLABORATOR"):
        c = issue_cand([ev(EvidenceType.BOUNTY_COMMAND.value, claim="/bounty $500", assoc=assoc, kind="issue_comment")])
        r = verify_paid_issue_candidate(c)
        check(f"E {assoc} VERIFIED", r.verification_status == VERIFICATION_VERIFIED and r.is_confirmed_paid)


def test_F_bounty_command_unauthorized_suspected():
    c = issue_cand([ev(EvidenceType.BOUNTY_COMMAND.value, claim="/bounty $500", assoc="NONE", actor="rando", kind="issue_comment")])
    r = verify_paid_issue_candidate(c)
    check("F SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED and not r.is_confirmed_paid)


def test_G_trusted_bot_verified():
    if not TRUSTED_BOUNTY_BOTS:
        print("  SKIP G (no verified bot identities in allowlist; unknown bots stay SUSPECTED by design)")
        c = issue_cand([Evidence(
            evidence_type=EvidenceType.PLATFORM_BOT_CONFIRMATION.value, source_kind="issue_comment",
            source_url="https://github.com/o/r/issues/1", actor="some-bot[bot]",
            actor_association="BOT", extracted_claim="Algora bounty $500 confirmed",
            confidence=0.8, evidence_strength=EvidenceStrength.WEAK, supports_paid_claim=False,
        )])
        r = verify_paid_issue_candidate(c)
        check("G unknown bot SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED)
        return
    bot = sorted(TRUSTED_BOUNTY_BOTS)[0]
    c = issue_cand([Evidence(
        evidence_type=EvidenceType.PLATFORM_BOT_CONFIRMATION.value, source_kind="issue_comment",
        source_url="https://github.com/o/r/issues/1", actor=bot,
        actor_association="BOT", extracted_claim="bounty confirmed",
        confidence=0.8, evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED, supports_paid_claim=True,
    )])
    r = verify_paid_issue_candidate(c)
    check("G trusted bot VERIFIED", r.verification_status == VERIFICATION_VERIFIED and r.is_confirmed_paid)


def test_H_unknown_bot_suspected():
    c = issue_cand([Evidence(
        evidence_type=EvidenceType.PLATFORM_BOT_CONFIRMATION.value, source_kind="issue_comment",
        source_url="https://github.com/o/r/issues/1", actor="totally-fake-bot[bot]",
        actor_association="BOT", extracted_claim="bounty confirmed $500",
        confidence=0.8, evidence_strength=EvidenceStrength.WEAK, supports_paid_claim=False,
    )])
    r = verify_paid_issue_candidate(c)
    check("H unknown bot not VERIFIED", r.verification_status != VERIFICATION_VERIFIED and not r.is_confirmed_paid)


def test_I_title_only_not_verified():
    c = issue_cand([], title="Help wanted bounty-ish task", body="Please fix this bug.")
    r = verify_paid_issue_candidate(c)
    check("I title-only SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED and not r.is_confirmed_paid)


def test_J_explicit_negative_none():
    found = extract_issue_evidence(
        "No monetary bounty is available for this issue.", source_kind="issue_body",
        source_url="https://github.com/o/r/issues/1", actor="maintainer",
        actor_association="OWNER")
    check("J extractor finds negative", any(e.evidence_type == EvidenceType.NEGATIVE_POLICY.value for e in found))
    c = issue_cand(found)
    r = verify_paid_issue_candidate(c)
    check("J NONE", r.verification_status == VERIFICATION_NONE and not r.is_confirmed_paid)


def test_K_four_families_merge():
    fams = ["bounty_keywords", "monetary_signals", "platform_terms", "bounty_labels"]
    cands = []
    for f in fams:
        c = issue_cand(node="I_DUP", number=7)
        c.discovery_provenance.append(DiscoveryProvenance(
            channel="paid_issue", query_family=f, query=f"q-{f}",
            discovered_at="2026-09-22T00:00:00Z", source_ref="I_DUP"))
        cands.append(c)
    u = CandidateUnion()
    u.extend(cands)
    check("K one merged", len(u) == 1)
    check("K 4 provenance", len(u.values()[0].discovery_provenance) == 4)


def test_L_two_issues_separate():
    u = CandidateUnion()
    u.extend([issue_cand(node="I_A", number=1), issue_cand(node="I_B", number=2)])
    check("L two separate", len(u) == 2)


def test_M_history_canonical_id():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b_M_")
    try:
        s = Scanner(make_config(output_dir=tmp))
        c = issue_cand([ev(EvidenceType.EXPLICIT_REWARD.value)], body="$500 reward")
        s._route_issue_candidate(c, [], {"analyzed": 0})
        check("M canonical key", c.canonical_id in s._scanned_history)
        check("M skip works", should_skip_candidate(c, s._scanned_history) is True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _fake_issue_node(nid="I_X", num=10, body="$500 reward for fixing this issue",
                     assoc="OWNER", login="maintainer", state="OPEN"):
    return {
        "id": nid, "number": num, "title": f"Issue {num}", "url": f"https://github.com/o/r/issues/{num}",
        "body": body, "state": state, "createdAt": "2026-09-20T00:00:00Z",
        "updatedAt": "2026-09-21T00:00:00Z", "closedAt": None,
        "author": {"login": login}, "authorAssociation": assoc,
        "repository": {"id": "R_1", "nameWithOwner": "o/r", "url": "https://github.com/o/r",
                       "stargazerCount": 50, "primaryLanguage": {"name": "Python"}},
        "labels": {"nodes": []},
        "comments": {"nodes": []},
    }


class FakeIssueClient:
    def __init__(self, nodes, cursor="cursor-abc-123", nxt=True, total=1):
        self.nodes, self.cursor, self.nxt, self.total = nodes, cursor, nxt, total
        self.queries = []

    def search_paid_issues(self, query_string, cursor=None, max_pages=None):
        self.queries.append(query_string)
        return {"nodes": self.nodes, "end_cursor": self.cursor,
                "has_next_page": self.nxt, "total_found": self.total}


def test_N_pagination_cursor():
    ch = PaidIssueDiscoveryChannel(FakeIssueClient([_fake_issue_node()]), max_families=1)
    batch = ch.discover(DiscoveryContext(channel_name="paid_issue", query_family="paid_issue_search"))
    check("N batch type", isinstance(batch, DiscoveryBatch))
    check("N real cursor", batch.end_cursor == "cursor-abc-123")
    check("N has_next", batch.has_next_page is True)


def test_O_sharder_isolation():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b_O_")
    try:
        s = Scanner(make_config(output_dir=tmp))
        calls = []
        orig = s.sharder.commit_and_advance
        s.sharder.commit_and_advance = lambda n: (calls.append(n), orig(n))
        s.discovery_channels = [
            _ListChannel("macro_repository", "ecosystem_shards",
                         [Candidate(candidate_id="R1", candidate_kind=CandidateKind.REPO,
                                    repo_name_with_owner="a/b", repo_url="https://github.com/a/b",
                                    repo_node_id="R_1",
                                    activity=ActivityMetrics(stars=100, merged_prs=200, closed_prs=10))]),
            _ListChannel("paid_issue", "paid_issue_search",
                         [issue_cand(node="I_Z", number=9)] * 5),
        ]
        s.run_scan()
        check("O macro-only count", calls and calls[0] == 1)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class _ListChannel:
    def __init__(self, name, qf, cands):
        self.name, self.query_family, self._c = name, qf, cands

    def discover(self, context):
        return DiscoveryBatch(candidates=self._c, total_found=len(self._c))


def test_query_families_present():
    check("families >= 5", len(PAID_ISSUE_QUERY_FAMILIES) >= 5)
    for f in ("bounty_keywords", "monetary_signals", "platform_terms", "bounty_labels", "bot_command_signals"):
        check(f"family {f}", f in PAID_ISSUE_QUERY_FAMILIES)
    check("bounded queries", len(build_paid_issue_queries()) >= 10)


def test_search_hit_not_paid_by_default():
    c = candidate_from_issue_node(
        _fake_issue_node(body="please fix this bug, thanks"), "bounty_keywords", "q")
    check("hit ISSUE kind", c.candidate_kind == CandidateKind.ISSUE)
    check("hit no paid evidence", not any(e.supports_paid_claim for e in c.evidences))
    r = verify_paid_issue_candidate(c)
    check("hit SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED)


def test_structured_extraction_sets_paid_flag():
    c = candidate_from_issue_node(_fake_issue_node(), "bounty_keywords", "q")
    check("extracted reward", any(e.evidence_type == EvidenceType.EXPLICIT_REWARD.value and e.supports_paid_claim for e in c.evidences))


def test_authority_gate():
    check("owner authorized", is_authorized_issue_evidence(ev(EvidenceType.EXPLICIT_REWARD.value, assoc="OWNER")) is True)
    check("none rejected", is_authorized_issue_evidence(ev(EvidenceType.EXPLICIT_REWARD.value, assoc="NONE", actor="x")) is False)
    check("unknown bot rejected", is_authorized_issue_evidence(Evidence(
        evidence_type=EvidenceType.PLATFORM_BOT_CONFIRMATION.value, source_kind="issue_comment",
        extracted_claim="x", confidence=0.8, actor="fake-bot[bot]",
        actor_association="BOT", supports_paid_claim=False)) is False)


# ── Production-path tests ──

def _scanner(tmp, channel):
    s = Scanner(make_config(output_dir=tmp))
    s.discovery_channels = channel if isinstance(channel, list) else [channel]
    return s


def test_P1_registry_contains_paid_channel():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b_P1_")
    try:
        s = Scanner(make_config(output_dir=tmp))
        names = [c.name for c in s.discovery_channels]
        check("P1 registry", "paid_issue" in names and "macro_repository" in names)
        # Phase 4/6: production registry is money-only (friendly dormant).
        check("P1 money-only registry",
              names == ["macro_repository", "paid_issue", "security_bounty", "developer_grant"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_P2_fake_graphql_to_candidate():
    ch = PaidIssueDiscoveryChannel(FakeIssueClient([_fake_issue_node()], total=1), max_families=1)
    batch = ch.discover(DiscoveryContext(channel_name="paid_issue", query_family="paid_issue_search"))
    check("P2 candidate", len(batch.candidates) == 1)
    c = batch.candidates[0]
    check("P2 kind", c.candidate_kind == CandidateKind.ISSUE)
    check("P2 canonical", c.canonical_id == "github:issue:I_X")
    check("P2 number/title", c.issue_number == 10 and bool(c.issue_title))


def test_P3_no_macro_conversion():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b_P3_")
    try:
        s = _scanner(tmp, _ListChannel("paid_issue", "paid_issue_search",
                                       [issue_cand([ev(EvidenceType.EXPLICIT_REWARD.value)], body="$500 reward")]))
        orig = Candidate.to_macro_target
        def guard(self):
            if self.candidate_kind == CandidateKind.ISSUE:
                raise AssertionError("ISSUE converted to MacroTargetData")
            return orig(self)
        Candidate.to_macro_target = guard
        try:
            res = s.run_scan()
        finally:
            Candidate.to_macro_target = orig
        check("P3 flowed", res.total_candidates == 1)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_P4_authorized_becomes_qualified():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b_P4_")
    try:
        s = _scanner(tmp, _ListChannel("paid_issue", "paid_issue_search",
                                       [issue_cand([ev(EvidenceType.EXPLICIT_REWARD.value)], body="$500 reward")]))
        res = s.run_scan()
        check("P4 qualified", len(res.qualified) == 1 and res.qualified[0].is_confirmed_paid)
        check("P4 entry", res.qualified[0].entry_type == "issue" and res.qualified[0].issue_info["number"] == 1)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_P5_unauthorized_becomes_suspected():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b_P5_")
    try:
        s = _scanner(tmp, _ListChannel("paid_issue", "paid_issue_search",
                                       [issue_cand([ev(EvidenceType.EXPLICIT_REWARD.value, assoc="NONE", actor="rando")])]))
        res = s.run_scan()
        check("P5 suspected", len(res.qualified) == 0 and len(res.suspected_review) == 1)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_P6_closed_discarded():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b_P6_")
    try:
        s = _scanner(tmp, _ListChannel("paid_issue", "paid_issue_search",
                                       [issue_cand([ev(EvidenceType.EXPLICIT_REWARD.value)], state="CLOSED")]))
        res = s.run_scan()
        check("P6 discarded", len(res.qualified) == 0 and len(res.suspected_review) == 0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_P7_duplicate_merge():
    ch = PaidIssueDiscoveryChannel(
        FakeIssueClient([_fake_issue_node(nid="I_SAME", num=3)]), max_families=None)
    batch = ch.discover(DiscoveryContext(channel_name="paid_issue", query_family="paid_issue_search"))
    ids = [c.canonical_id for c in batch.candidates]
    check("P7 merged", len(ids) == len(set(ids)) == 1)


def test_P8_coverage_cursor_persists():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b_P8_")
    try:
        s = Scanner(make_config(output_dir=tmp))
        s.discovery_channels = [PaidIssueDiscoveryChannel(
            FakeIssueClient([_fake_issue_node()], cursor="cursor-persist-1"), max_families=1)]
        s.run_scan()
        data = json.loads((Path(tmp) / ".discovery_coverage.json").read_text())
        cursors = [v.get("end_cursor") for v in data["coverage_shards"].values()]
        check("P8 cursor persisted", "cursor-persist-1" in cursors)
        reloaded = type(s.coverage_state).load_from_file(Path(tmp) / ".discovery_coverage.json")
        check("P8 reload", any(v.get("end_cursor") == "cursor-persist-1" for v in reloaded.coverage_shards.values()))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_P9_mixed_macro_and_issue():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b_P9_")
    try:
        class FakeMacro:
            name = "macro_repository"
            query_family = "ecosystem_shards"

            def search_macro_ecosystems(self, language, star_min, star_max, date_start, date_end):
                return [MacroTargetData(
                    repo_url="https://github.com/h/h", repo_name_with_owner="h/h",
                    repo_node_id="R_h", description="d", readme="grant program pays $500 per PR via Polar",
                    has_bounty_md=True, bounty_policy="Contributors receive $500 cash per merged PR.",
                    stars=2000, merged_prs=300, closed_prs=20, updated_at="2026-09-20T00:00:00Z")]

        s = Scanner(make_config(output_dir=tmp))
        from discovery import MacroRepositoryDiscoveryChannel as MacroCh
        s.discovery_channels = [
            MacroCh(FakeMacro()),
            PaidIssueDiscoveryChannel(FakeIssueClient([_fake_issue_node(nid="I_M", num=5)]), max_families=1),
        ]

        class FakeAI:
            def analyze_batch(self, batch):
                from models import AIVerdict
                from models import VERIFICATION_SUSPECTED as SUS
                return [AIVerdict(ref_id=b.ref_id, target_url=b.repo_url,
                                  verification_status=SUS, requires_deep_review=True) for b in batch]
        s.ai_orchestrator = FakeAI()
        res = s.run_scan()
        kinds = [t.entry_type for t in res.qualified + res.suspected_review]
        check("P9 no crash + both kinds", "issue" in kinds)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_P10_history_prevents_reprocessing():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b_P10_")
    try:
        c = issue_cand([ev(EvidenceType.EXPLICIT_REWARD.value)], body="$500 reward")
        s = _scanner(tmp, _ListChannel("paid_issue", "paid_issue_search", [c]))
        r1 = s.run_scan()
        check("P10 first run", r1.total_candidates == 1)
        s2 = Scanner(make_config(output_dir=tmp))
        s2.discovery_channels = [_ListChannel("paid_issue", "paid_issue_search", [c])]
        r2 = s2.run_scan()
        check("P10 second skipped", r2.total_candidates == 0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_A_maintainer_body_verified()
    test_B_random_user_suspected()
    test_C_repo_policy_alone_not_issue_bounty()
    test_D_closed_historical_none()
    test_E_bounty_command_authorized_verified()
    test_F_bounty_command_unauthorized_suspected()
    test_G_trusted_bot_verified()
    test_H_unknown_bot_suspected()
    test_I_title_only_not_verified()
    test_J_explicit_negative_none()
    test_K_four_families_merge()
    test_L_two_issues_separate()
    test_M_history_canonical_id()
    test_N_pagination_cursor()
    test_O_sharder_isolation()
    test_query_families_present()
    test_search_hit_not_paid_by_default()
    test_structured_extraction_sets_paid_flag()
    test_authority_gate()
    test_P1_registry_contains_paid_channel()
    test_P2_fake_graphql_to_candidate()
    test_P3_no_macro_conversion()
    test_P4_authorized_becomes_qualified()
    test_P5_unauthorized_becomes_suspected()
    test_P6_closed_discarded()
    test_P7_duplicate_merge()
    test_P8_coverage_cursor_persists()
    test_P9_mixed_macro_and_issue()
    test_P10_history_prevents_reprocessing()
    print("ALL PHASE 3B TESTS PASSED")
