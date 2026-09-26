"""Phase 3B.1 hardening tests: per-query cursors, resume, precision rules.

Covers the 18 required items: per-variant cursor independence/persistence/resume,
macro-shard decoupling, query cap, coverage-dimension honesty, `/bounty` money
anchor, negative authority precedence, local reward extraction, negations.
"""

import json
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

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
    DiscoveryCoverageState,
    DiscoveryQueryProgress,
    MacroRepositoryDiscoveryChannel,
    PAID_ISSUE_QUERY_FAMILIES,
    PaidIssueDiscoveryChannel,
    build_paid_issue_queries,
    candidate_from_issue_node,
)
from models import (
    ActivityMetrics,
    Candidate,
    CandidateKind,
    Evidence,
    EvidenceStrength,
    EvidenceType,
    MacroTargetData,
    OpportunitySignals,
    ScanConfig,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
)
from paid_issues import (
    extract_issue_evidence,
    verify_paid_issue_candidate,
)
from scanner import Scanner


def make_config(**kwargs) -> ScanConfig:
    d = {"github_tokens": ["dummy"], "target_languages": ["python"],
         "star_range_min": 10, "star_range_max": 1000, "dry_run": True}
    d.update(kwargs)
    return ScanConfig(**d)


def check(name, cond):
    assert cond, f"FAILED: {name}"
    print(f"  ok: {name}")


def ev(etype, claim="/bounty $500", assoc="OWNER", actor="maintainer", conf=0.9, paid=True):
    return Evidence(
        evidence_type=etype, source_kind="issue_comment",
        source_url="https://github.com/o/r/issues/1", actor=actor,
        actor_association=assoc, extracted_claim=claim, confidence=conf,
        evidence_strength=EvidenceStrength.AUTHORIZED if assoc in ("OWNER", "MEMBER", "COLLABORATOR") else EvidenceStrength.WEAK,
        supports_paid_claim=paid,
    )


# Phase 6: payment-authority fixtures carry authorized availability so these tests
# keep exercising payment rules (claimability has its own suite).
CLAIMABLE = "\nAvailable to work on"


def issue_cand(evidences=None, state="OPEN", number=1, node="I_1", body="", **kw):
    # Phase 10: recent timestamps keep these fixtures focused on payment rules
    # (opportunity freshness is covered by its own suite).
    recent = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    return Candidate(
        candidate_id=f"ISSUE_{number}", candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner="o/r", repo_url="https://github.com/o/r",
        issue_node_id=node, issue_number=number, issue_state=state,
        issue_created_at=recent, issue_updated_at=recent,
        issue_author_association="OWNER",
        issue_title=kw.get("title", "Fix bug"),
        issue_url=f"https://github.com/o/r/issues/{number}",
        body_content=body + CLAIMABLE, evidences=evidences or [],
        signals=OpportunitySignals(has_active_issue_bounty=kw.get("active", False)),
    )


class FakeIssueClient:
    """Records (query, cursor); returns a distinct per-query cursor."""
    def __init__(self, nodes_by_variant=None, has_next=True, total=1, default_nodes=None):
        self.nodes_by_variant = nodes_by_variant or {}
        self.has_next = has_next
        self.total = total
        self.default_nodes = default_nodes or []
        self.calls = []

    def search_paid_issues(self, query_string, cursor=None, max_pages=None):
        self.calls.append({"query": query_string, "cursor": cursor})
        nodes = self.nodes_by_variant.get(query_string, self.default_nodes)
        return {
            "nodes": nodes,
            "end_cursor": f"cur:{query_string[:24]}",
            "has_next_page": self.has_next,
            "total_found": self.total,
            "pages_fetched": 1,
        }


def _node(nid="I_X", num=10, body="$500 reward for fixing this issue",
          assoc="OWNER", login="maintainer", state="OPEN", comments=None):
    return {
        "id": nid, "number": num, "title": f"Issue {num}",
        "url": f"https://github.com/o/r/issues/{num}", "body": body, "state": state,
        "createdAt": "2026-09-20T00:00:00Z", "updatedAt": "2026-09-21T00:00:00Z",
        "closedAt": None, "author": {"login": login}, "authorAssociation": assoc,
        "repository": {"id": "R_1", "nameWithOwner": "o/r", "url": "https://github.com/o/r",
                       "stargazerCount": 50, "primaryLanguage": {"name": "Python"}},
        "labels": {"nodes": []},
        "comments": {"nodes": comments or []},
    }


def ctx(date_start="2026-01-01"):
    return DiscoveryContext(channel_name="paid_issue", query_family="paid_issue_search",
                            language="python", date_start=date_start, date_end="2026-09-22")


# ── 1. independent cursors per variant ────────────────────────────────────────

def test_1_independent_cursors_per_variant():
    ch = PaidIssueDiscoveryChannel(FakeIssueClient(), max_queries_per_run=4)
    b = ch.discover(ctx())
    cursors = [p.end_cursor for p in b.query_progress]
    check("1 cursor per variant", len(b.query_progress) == 4)
    check("1 cursors distinct", len(set(cursors)) == 4)
    check("1 variants distinct", len({p.query_variant for p in b.query_progress}) == 4)


# ── 2/3. cursor persisted per variant and resumed ─────────────────────────────

def test_2_3_persist_and_resume_per_variant():
    cov = DiscoveryCoverageState()
    client = FakeIssueClient()
    variants = len(build_paid_issue_queries())
    ch = PaidIssueDiscoveryChannel(client, max_queries_per_run=variants)
    ch.attach_coverage(cov)
    b1 = ch.discover(ctx())
    for p in b1.query_progress:
        cov.record_query_progress("paid_issue", p, date_end="2026-09-22")

    keys = [k for k in cov.coverage_shards if k.startswith("paid_issue|")]
    check("2 per-variant keys", len(keys) == variants and len(set(keys)) == variants)
    saved = {p.query: p.end_cursor for p in b1.query_progress}
    check("2 saved cursors distinct", len(set(saved.values())) == variants)
    check("2 first pass is page 1", all(c["cursor"] is None for c in client.calls))

    calls_before = len(client.calls)
    ch.discover(ctx())
    resumed = client.calls[calls_before:]
    check("3 resumed each variant", len(resumed) == variants)
    check("3 every resume used saved cursor",
          all(c["cursor"] == saved[c["query"]] and c["cursor"] is not None for c in resumed))


def test_3b_fresh_state_starts_page_one():
    cov = DiscoveryCoverageState()
    client = FakeIssueClient()
    ch = PaidIssueDiscoveryChannel(client, max_queries_per_run=1)
    ch.attach_coverage(cov)
    ch.discover(ctx())
    check("3b first call page 1", client.calls[0]["cursor"] is None)


# ── 4. macro star shard change must not restart paid page 1 ───────────────────

def test_4_macro_shard_does_not_restart_paid_page_one():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b1_4_")
    try:
        class EmptyMacro:
            name = "macro_repository"
            query_family = "ecosystem_shards"

            def search_macro_ecosystems(self, language, star_min, star_max, date_start, date_end):
                return []

        client = FakeIssueClient()
        s = Scanner(make_config(output_dir=tmp, min_qualified_repos=10))
        s.discovery_channels = [
            MacroRepositoryDiscoveryChannel(EmptyMacro()),
            PaidIssueDiscoveryChannel(client, max_queries_per_run=len(build_paid_issue_queries())),
        ]
        s.run_scan()

        variants = len(build_paid_issue_queries())
        none_count = sum(1 for c in client.calls if c["cursor"] is None)
        check("4 macro shard advanced", s.sharder.state.get("current_star_max") is not None)
        check("4 page-1 fetched once per variant", none_count == variants)
        # Every later call for a variant resumed that variant's own cursor.
        first_cursor = {}
        resumed_ok = True
        for c in client.calls:
            if c["query"] not in first_cursor:
                first_cursor[c["query"]] = c["cursor"]
                continue
            if first_cursor[c["query"]] is not None and c["cursor"] != first_cursor[c["query"]]:
                resumed_ok = False
        check("4 subsequent calls resumed cursors", resumed_ok)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── 5. completed variant does not restart immediately ─────────────────────────

# Phase 9: total variant count is derived, not hardcoded — the actionable_paid
# family added variants, and this fixture must keep testing "no restart".
ALL_VARIANTS = len(build_paid_issue_queries(date_start="2026-01-01"))


def test_5_completed_variant_not_restarted():
    cov = DiscoveryCoverageState()
    client = FakeIssueClient(has_next=False)
    ch = PaidIssueDiscoveryChannel(client, max_queries_per_run=ALL_VARIANTS)
    ch.attach_coverage(cov)
    b1 = ch.discover(ctx())
    for p in b1.query_progress:
        cov.record_query_progress("paid_issue", p, date_end="2026-09-22")
    calls_after_first = len(client.calls)
    check("5 first pass ran queries", calls_after_first > 0)

    ch.discover(ctx())
    check("5 completed variants not restarted", len(client.calls) == calls_after_first)


# ── 6/7. /bounty money anchor ─────────────────────────────────────────────────

def test_6_bounty_command_with_money_authorized():
    for text in ("/bounty $500", "/bounty 200 USDC", "/bounty $1,000"):
        evs = extract_issue_evidence(text, source_kind="issue_comment",
                                     source_url="u", actor="maintainer", actor_association="OWNER")
        cmd = [e for e in evs if e.evidence_type == EvidenceType.BOUNTY_COMMAND.value]
        check(f"6 {text!r} paid", cmd and cmd[0].supports_paid_claim is True)
        c = issue_cand(cmd)
        check(f"6 {text!r} VERIFIED", verify_paid_issue_candidate(c).verification_status == VERIFICATION_VERIFIED)


def test_7_bounty_command_without_money_not_verified():
    for text in ("/bounty", "/bounty this", "/bounty please"):
        evs = extract_issue_evidence(text, source_kind="issue_comment",
                                     source_url="u", actor="maintainer", actor_association="OWNER")
        cmd = [e for e in evs if e.evidence_type == EvidenceType.BOUNTY_COMMAND.value]
        check(f"7 {text!r} not paid", cmd and cmd[0].supports_paid_claim is False)
        c = issue_cand(cmd)
        check(f"7 {text!r} NOT VERIFIED",
              verify_paid_issue_candidate(c).verification_status != VERIFICATION_VERIFIED)


# ── 8/9/10. negative authority precedence ─────────────────────────────────────

def test_8_unauthorized_negative_cannot_cancel_authorized_positive():
    c = issue_cand([
        ev(EvidenceType.EXPLICIT_REWARD.value, claim="$500 reward for fixing this issue", assoc="OWNER"),
        ev(EvidenceType.NEGATIVE_POLICY.value, claim="no bounty here", assoc="NONE",
           actor="rando", paid=False),
    ])
    r = verify_paid_issue_candidate(c)
    check("8 unauthorized negative ignored", r.verification_status == VERIFICATION_VERIFIED)


def test_9_authorized_negative_is_none():
    c = issue_cand([ev(EvidenceType.NEGATIVE_POLICY.value, claim="bounty removed", paid=False)])
    check("9 authorized negative NONE", verify_paid_issue_candidate(c).verification_status == VERIFICATION_NONE)


def test_10_authorized_conflict_is_suspected():
    c = issue_cand([
        ev(EvidenceType.EXPLICIT_REWARD.value, claim="$500 reward for fixing this issue"),
        ev(EvidenceType.NEGATIVE_POLICY.value, claim="bounty removed", paid=False),
    ])
    r = verify_paid_issue_candidate(c)
    check("10 conflict SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED)
    check("10 conflict requires review", r.requires_deep_review is True)


def test_10b_closed_authoritative_regardless_of_commenter():
    c = issue_cand([ev(EvidenceType.EXPLICIT_REWARD.value)], state="CLOSED")
    check("10b closed NONE", verify_paid_issue_candidate(c).verification_status == VERIFICATION_NONE)


# ── 11/12/13/14. extraction locality + negations ──────────────────────────────

def test_11_random_user_reward_suspected():
    evs = extract_issue_evidence("$500 reward for fixing this issue", source_kind="issue_comment",
                                 source_url="u", actor="random_user", actor_association="NONE")
    check("11 random user SUSPECTED", verify_paid_issue_candidate(issue_cand(evs)).verification_status == VERIFICATION_SUSPECTED)


def test_12_same_line_reward_extracted():
    for text in ("Reward: $500 for fixing this issue.",
                 "This issue pays 200 USDC.",
                 "$1,000 bounty for accepted fix."):
        evs = extract_issue_evidence(text, source_kind="issue_body", source_url="u",
                                     actor="maintainer", actor_association="OWNER")
        check(f"12 {text!r} extracted",
              any(e.evidence_type == EvidenceType.EXPLICIT_REWARD.value and e.supports_paid_claim for e in evs))


def test_13_unrelated_money_and_reward_no_paid_evidence():
    texts = [
        "The previous implementation cost $500.\nContributors receive reputation rewards.",
        "Our budget is $1,000. Rewards are badges and recognition.",
    ]
    for text in texts:
        evs = extract_issue_evidence(text, source_kind="issue_body", source_url="u",
                                     actor="maintainer", actor_association="OWNER")
        check(f"13 no paid evidence for {text[:28]!r}",
              not any(e.supports_paid_claim for e in evs))


def test_14_negative_reward_contexts():
    for text in ("No $500 reward is offered.",
                 "The previous $500 bounty was removed.",
                 "A $500 reward was proposed but never funded.",
                 "This used to pay $500.",
                 "Potential reward: $500 if funding becomes available."):
        evs = extract_issue_evidence(text, source_kind="issue_comment", source_url="u",
                                     actor="maintainer", actor_association="OWNER")
        check(f"14 no positive for {text[:32]!r}",
              not any(e.supports_paid_claim for e in evs))
        check(f"14 NONE for {text[:32]!r}",
              verify_paid_issue_candidate(issue_cand(evs)).verification_status == VERIFICATION_NONE)


def test_14b_implausible_and_zero_amounts_not_paid():
    # Live audit (Task 10) found satirical/absurd amounts verifying. Keep recall,
    # drop the paid claim: these must be SUSPECTED, never VERIFIED.
    for text in ("Reward: $0 USDC for this fix.",
                 "Reward: $99,999,999 for fixing this issue.",
                 "bounty for $10000000000000000000000000000000000000000000 in bitcoin",
                 "$999999999999999999999999 BOUNTY - URGENT"):
        evs = extract_issue_evidence(text, source_kind="issue_body", source_url="u",
                                     actor="owner", actor_association="OWNER")
        check(f"14b not paid {text[:26]!r}", not any(e.supports_paid_claim for e in evs))
        check(f"14b SUSPECTED {text[:26]!r}",
              verify_paid_issue_candidate(issue_cand(evs)).verification_status == VERIFICATION_SUSPECTED)
    # plausible boundary still verifies
    for text, ok in (("Reward: $500 for fixing this issue.", True),
                     ("Reward: $10,000,000 for fixing this issue.", True),
                     ("Reward: $10,000,001 for fixing this issue.", False)):
        evs = extract_issue_evidence(text, source_kind="issue_body", source_url="u",
                                     actor="owner", actor_association="OWNER")
        paid = any(e.supports_paid_claim for e in evs)
        check(f"14b boundary {text!r} paid={ok}", paid is ok)


# ── 15. duplicate across variants merges ──────────────────────────────────────

def test_15_duplicate_across_variants_merges():
    node = _node(nid="I_DUP", num=7)
    client = FakeIssueClient()
    probe = PaidIssueDiscoveryChannel(client, max_queries_per_run=ALL_VARIANTS)
    b = probe.discover(ctx())
    node_queries = [p.query for p in b.query_progress]
    client.nodes_by_variant = {q: [node] for q in node_queries}

    ch = PaidIssueDiscoveryChannel(client, max_queries_per_run=ALL_VARIANTS)
    b2 = ch.discover(ctx())
    check("15 single merged candidate", len(b2.candidates) == 1)
    check("15 provenance unioned", len(b2.candidates[0].discovery_provenance) >= 2)


# ── 16. query cap ─────────────────────────────────────────────────────────────

def test_16_query_cap_enforced():
    client = FakeIssueClient()
    ch = PaidIssueDiscoveryChannel(client, max_queries_per_run=3)
    ch.discover(ctx())
    check("16 cap enforced", len(client.calls) == 3)
    client2 = FakeIssueClient()
    ch2 = PaidIssueDiscoveryChannel(client2, max_queries_per_run=5)
    ch2.discover(ctx())
    check("16 cap 5 enforced", len(client2.calls) == 5)


# ── 17. coverage dimensions match actual query ────────────────────────────────

def test_17_coverage_dimensions_match_query():
    cov = DiscoveryCoverageState()
    client = FakeIssueClient()
    ch = PaidIssueDiscoveryChannel(client, max_queries_per_run=2)
    ch.attach_coverage(cov)
    b = ch.discover(ctx(date_start="2026-01-01"))
    for p in b.query_progress:
        check("17 date qualifier applied", "updated:>=2026-01-01" in p.query)
        check("17 language honest (global)", p.language is None)
    for p in b.query_progress:
        cov.record_query_progress("paid_issue", p, date_end="2026-09-22")
    for key, shard in cov.coverage_shards.items():
        check("17 no fake language", "|all|" in key)
        check("17 no star dims", "star_min" not in shard and shard.get("star_min") is None)
        check("17 query stored", "updated:>=" in shard["query"])
    check("17 get_query_progress works",
          cov.get_query_progress("paid_issue", b.query_progress[0].query_family,
                                 b.query_progress[0].query_variant, None, "2026-01-01", "2026-09-22") is not None)


# ── 18. mixed macro + paid issue scanner path ─────────────────────────────────

def test_18_mixed_macro_and_paid_scanner():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b1_18_")
    try:
        class FakeMacro:
            name = "macro_repository"
            query_family = "ecosystem_shards"

            def search_macro_ecosystems(self, language, star_min, star_max, date_start, date_end):
                return [MacroTargetData(
                    repo_url="https://github.com/h/h", repo_name_with_owner="h/h",
                    repo_node_id="R_h", description="d", readme="pays $500 per PR via Polar",
                    has_bounty_md=True, bounty_policy="Contributors receive $500 cash per merged PR.",
                    stars=2000, merged_prs=300, closed_prs=20, updated_at="2026-09-20T00:00:00Z")]

        client = FakeIssueClient(default_nodes=[_node(nid="I_M", num=5)])

        s = Scanner(make_config(output_dir=tmp, min_qualified_repos=10))
        s.discovery_channels = [
            MacroRepositoryDiscoveryChannel(FakeMacro()),
            PaidIssueDiscoveryChannel(client, max_queries_per_run=1),
        ]

        class FakeAI:
            def analyze_batch(self, batch):
                from models import AIVerdict, VERIFICATION_SUSPECTED as SUS
                return [AIVerdict(ref_id=b.ref_id, target_url=b.repo_url,
                                  verification_status=SUS, requires_deep_review=True) for b in batch]
        s.ai_orchestrator = FakeAI()
        res = s.run_scan()
        kinds = [t.entry_type for t in res.qualified + res.suspected_review]
        check("18 no crash + issue present", "issue" in kinds)
        cov = json.loads((Path(tmp) / ".discovery_coverage.json").read_text())
        paid_keys = [k for k in cov["coverage_shards"] if k.startswith("paid_issue|")]
        macro_keys = [k for k in cov["coverage_shards"] if k.startswith("macro_repository|")]
        check("18 paid variant keys persisted", len(paid_keys) >= 1)
        check("18 macro key persisted", len(macro_keys) >= 1)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_1_independent_cursors_per_variant()
    test_2_3_persist_and_resume_per_variant()
    test_3b_fresh_state_starts_page_one()
    test_4_macro_shard_does_not_restart_paid_page_one()
    test_5_completed_variant_not_restarted()
    test_6_bounty_command_with_money_authorized()
    test_7_bounty_command_without_money_not_verified()
    test_8_unauthorized_negative_cannot_cancel_authorized_positive()
    test_9_authorized_negative_is_none()
    test_10_authorized_conflict_is_suspected()
    test_10b_closed_authoritative_regardless_of_commenter()
    test_11_random_user_reward_suspected()
    test_12_same_line_reward_extracted()
    test_13_unrelated_money_and_reward_no_paid_evidence()
    test_14_negative_reward_contexts()
    test_14b_implausible_and_zero_amounts_not_paid()
    test_15_duplicate_across_variants_merges()
    test_16_query_cap_enforced()
    test_17_coverage_dimensions_match_query()
    test_18_mixed_macro_and_paid_scanner()
    print("ALL PHASE 3B.1 HARDENING TESTS PASSED")
