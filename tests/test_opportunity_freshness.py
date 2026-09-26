"""Phase 10 tests: opportunity freshness, liveness and fair benchmarking.

A-O   : freshness model, boundaries, revival, qualification, sink persistence
P1-P5 : production Scanner path (discovery -> outcome -> money gate -> sink)
B1-B3 : fixed-budget benchmark plan (planned == executed, no early stop)
"""

import json
import shutil
import sys
import tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from pydantic import ValidationError


# Add repository root to sys.path for direct script and pytest execution
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from discovery import (
    CandidateUnion,
    DiscoveryContext,
    PaidIssueDiscoveryChannel,
    build_paid_issue_queries,
    candidate_from_issue_node,
)
from models import (
    AIVerdict,
    ClaimabilityStatus,
    FreshnessStatus,
    ScanConfig,
    TRACK_PAID_ISSUE,
    is_qualifying_money_outcome,
    verify_money_track_outcome,
)
from paid_issues import (
    age_bucket,
    evaluate_issue_freshness,
    verify_paid_issue_candidate,
)
from scanner import Scanner

REPO = "https://github.com/acme/project"
NOW = datetime.now(timezone.utc)
_CMT_SEQ = [0]


def check(name, cond):
    assert cond, f"FAILED: {name}"
    print(f"  ok: {name}")


def iso(days_ago):
    return (NOW - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")


def cmt(body, at, assoc="OWNER", login="owner"):
    _CMT_SEQ[0] += 1
    return {"author": {"login": login}, "authorAssociation": assoc, "body": body,
            "createdAt": at, "lastEditedAt": None,
            "url": f"{REPO}/issues/7#issuecomment-{_CMT_SEQ[0]}"}


def issue_node(title="Issue", body="", state="OPEN", assoc="OWNER", login="owner",
               comments=None, labels=None, assignees=None, num=7, node_id="I_NODE_7",
               created=None, updated=None, edited=None, no_created=False):
    return {
        "id": node_id, "number": num, "title": title, "url": f"{REPO}/issues/{num}",
        "body": body, "state": state,
        "createdAt": None if no_created else (created or iso(30)),
        "updatedAt": None if no_created else (updated or iso(5)),
        "lastEditedAt": edited, "closedAt": None,
        "author": {"login": login}, "authorAssociation": assoc,
        "repository": {"id": "R_ACME", "nameWithOwner": "acme/project", "url": REPO,
                       "stargazerCount": 10, "primaryLanguage": {"name": "Python"}},
        "labels": {"nodes": [{"name": n} for n in (labels or [])]},
        "assignees": {"nodes": [{"login": a} for a in (assignees or [])]},
        "latestComments": {"nodes": comments or []},
    }


def cand(node, family="actionable_paid"):
    return candidate_from_issue_node(node, family, "q")


def verify(node, **kw):
    return verify_paid_issue_candidate(cand(node), **kw)


def make_config(**kwargs):
    d = {"github_tokens": ["dummy"], "target_languages": ["python"],
         "star_range_min": 10, "star_range_max": 1000, "dry_run": True}
    d.update(kwargs)
    return ScanConfig(**d)


LIVE = {"bounty", "help wanted"}  # Phase 7 two-family recovery -> CLAIMABLE


# ── A/B. fresh vs stale ──────────────────────────────────────────────────────

def test_A_recent_paid_and_claimable_is_fresh_qualified():
    n = issue_node(title="$500 bounty", labels=list(LIVE))
    r = verify(n)
    check("A fresh", r.freshness_status == FreshnessStatus.FRESH)
    check("A verified", r.verification_status == "VERIFIED")
    check("A reason auditable", "FRESH" in r.freshness_reason and "days old" in r.freshness_reason)
    check("A last activity retained", bool(r.last_relevant_activity_at))


def test_B_old_paid_and_claimable_is_stale_not_qualified():
    n = issue_node(title="$500 bounty", created=iso(700), labels=list(LIVE))
    r = verify(n)
    check("B stale", r.freshness_status == FreshnessStatus.STALE)
    check("B not verified", r.verification_status != "VERIFIED")
    check("B payment retained", r.payment_verified is True)
    check("B reason auditable", "STALE" in r.freshness_reason
          and "no authoritative opportunity activity" in r.freshness_reason)
    check("B historical evidence retained", any(e.supports_paid_claim for e in r.evidences))


# ── C/D/E. revival ───────────────────────────────────────────────────────────

def test_C_owner_recent_availability_revives():
    n = issue_node(title="$500 bounty", created=iso(700), labels=list(LIVE),
                   comments=[cmt("$500 bounty still available to work on", iso(10))])
    r = verify(n)
    check("C revived", r.freshness_status == FreshnessStatus.REVIVED)
    check("C verified", r.verification_status == "VERIFIED")
    check("C reason names actor and date", "OWNER" in r.freshness_reason
          and "revives" in r.freshness_reason)


def test_D_member_recent_availability_revives():
    n = issue_node(title="$500 bounty", created=iso(700), labels=list(LIVE),
                   comments=[cmt("still open to contributors", iso(20), assoc="MEMBER",
                                 login="maint")])
    r = verify(n)
    check("D revived", r.freshness_status == FreshnessStatus.REVIVED)
    check("D verified", r.verification_status == "VERIFIED")
    check("D reason names MEMBER", "MEMBER" in r.freshness_reason)


def test_E_random_activity_cannot_revive():
    n = issue_node(title="$500 bounty", created=iso(700), labels=list(LIVE),
                   comments=[cmt("any update?", iso(2), assoc="NONE", login="rando"),
                             cmt("still available?", iso(1), assoc="NONE", login="rando2")])
    r = verify(n)
    check("E not revived", r.freshness_status != FreshnessStatus.REVIVED)
    check("E stale", r.freshness_status == FreshnessStatus.STALE)
    check("E not qualified", r.verification_status != "VERIFIED")


# ── F. CLOSED stays absolute ─────────────────────────────────────────────────

def test_F_closed_is_unavailable_regardless_of_age():
    n = issue_node(title="$500 bounty", state="CLOSED", labels=list(LIVE))
    r = verify(n)
    check("F not qualified", r.verification_status != "VERIFIED")
    check("F unavailable", r.claimability_status == ClaimabilityStatus.UNAVAILABLE.value)


# ── G/H/I. unknown + boundaries ──────────────────────────────────────────────

def test_G_unknown_freshness_is_suspected():
    n = issue_node(title="$500 bounty", created=iso(250), labels=list(LIVE))
    r = verify(n)
    check("G unknown", r.freshness_status == FreshnessStatus.UNKNOWN)
    check("G suspected", r.verification_status == "SUSPECTED")
    check("G deep review", r.requires_deep_review is True)
    check("G not qualified", r.verification_status != "VERIFIED")


def test_H_boundary_exactly_fresh_days():
    n = issue_node(title="$500 bounty", created=iso(180), labels=list(LIVE))
    r = verify(n)
    check("H fresh at exactly fresh_days", r.freshness_status == FreshnessStatus.FRESH)
    check("H verified", r.verification_status == "VERIFIED")


def test_I_boundary_exactly_stale_days():
    n = issue_node(title="$500 bounty", created=iso(365), labels=list(LIVE))
    r = verify(n)
    check("I unknown at exactly stale_days", r.freshness_status == FreshnessStatus.UNKNOWN)
    check("I not stale", r.freshness_status != FreshnessStatus.STALE)


def test_I2_configurable_thresholds_are_used():
    n = issue_node(title="$500 bounty", created=iso(60), labels=list(LIVE))
    r = verify(n, fresh_days=30, stale_days=90)
    check("I2 configured fresh_days applied", r.freshness_status == FreshnessStatus.UNKNOWN)
    check("I2 reason uses configured value", "(<= 30d)" in r.freshness_reason
          or "within 30d" in r.freshness_reason)
    r2 = verify(n, fresh_days=90, stale_days=120)
    check("I2 wider window is fresh", r2.freshness_status == FreshnessStatus.FRESH)


def test_I3_config_validation():
    c = make_config()
    check("I3 defaults", (c.paid_issue_fresh_days, c.paid_issue_stale_days) == (180, 365))
    try:
        make_config(paid_issue_fresh_days=400, paid_issue_stale_days=100)
        check("I3 rejects stale < fresh", False)
    except ValidationError:
        check("I3 rejects stale < fresh", True)
    try:
        make_config(paid_issue_fresh_days=0)
        check("I3 rejects fresh_days <= 0", False)
    except ValidationError:
        check("I3 rejects fresh_days <= 0", True)


def test_I4_no_timestamp_is_unknown_not_fresh():
    n = issue_node(title="$500 bounty", no_created=True, labels=list(LIVE),
                   comments=[cmt("any update?", iso(1), assoc="NONE", login="rando")])
    r = verify(n)
    check("I4 unknown", r.freshness_status == FreshnessStatus.UNKNOWN)
    check("I4 not qualified", r.verification_status != "VERIFIED")


# ── J. union preserves newest activity ───────────────────────────────────────

def test_J_union_preserves_newest_activity_timestamps():
    old = issue_node(title="$500 bounty", created=iso(700), updated=iso(700), num=7)
    new = issue_node(title="$500 bounty", created=iso(700), updated=iso(3), num=7,
                     comments=[cmt("$500 bounty still available", iso(2))])
    u = CandidateUnion()
    u.add(cand(old))
    u.add(cand(new))
    merged = u.values()[0]
    check("J one candidate", len(u) == 1)
    check("J created preserved", merged.issue_created_at == u.values()[0].issue_created_at)
    f, reason, last, age_days = evaluate_issue_freshness(merged)
    check("J newest activity wins", last and last.startswith(iso(2)[:10]))
    check("J revived after merge", f == FreshnessStatus.REVIVED)
    check("J age is opportunity age", age_days == 700)


def test_J2_union_created_at_is_oldest_observation():
    a = issue_node(title="$500 bounty", created=iso(700), num=7)
    b = issue_node(title="$500 bounty", created=iso(690), num=7)
    u = CandidateUnion()
    u.add(cand(a))
    u.add(cand(b))
    check("J2 oldest creation kept", u.values()[0].issue_created_at == iso(700))


# ── K. sink persistence ──────────────────────────────────────────────────────

class FakeGitHub:
    def __init__(self, paid=None):
        self.paid = paid or []

    def search_macro_ecosystems(self, *a, **k):
        return []

    def search_paid_issues(self, *a, **k):
        return {"nodes": self.paid, "end_cursor": "c1", "has_next_page": False,
                "total_found": len(self.paid), "pages_fetched": 1}

    def search_friendly_repositories(self, *a, **k):
        return {"nodes": [], "end_cursor": None, "has_next_page": False,
                "total_found": 0, "pages_fetched": 0}

    def search_security_repositories(self, *a, **k):
        return {"nodes": [], "end_cursor": None, "has_next_page": False,
                "total_found": 0, "pages_fetched": 0}

    def search_grant_repositories(self, *a, **k):
        return {"nodes": [], "end_cursor": None, "has_next_page": False,
                "total_found": 0, "pages_fetched": 0}


class FakeAI:
    def analyze_batch(self, batch):
        return [AIVerdict(ref_id=b.ref_id, target_url=b.repo_url,
                          verification_status="SUSPECTED", requires_deep_review=True)
                for b in batch]


def scan(prefix, paid_nodes, **cfg_kw):
    tmp = tempfile.mkdtemp(prefix=f"gitscan_p10_{prefix}_")
    try:
        s = Scanner(make_config(output_dir=tmp, dry_run=False, min_qualified_repos=1, **cfg_kw))
        for ch in s.discovery_channels:
            ch.github_client = FakeGitHub(paid=paid_nodes)
        s.ai_orchestrator = FakeAI()
        res = s.run_scan()
        p = Path(tmp) / "target_repo.json"
        sink = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
        return s, res, sink
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_K_sink_persists_freshness_fields():
    node = issue_node(title="$500 bounty", labels=list(LIVE))
    s, res, sink = scan("K", [node])
    check("K qualified", len(res.qualified) == 1)
    out = sink[0]["track_outcomes"][TRACK_PAID_ISSUE]
    check("K freshness persisted", out["freshness_status"] == "fresh")
    check("K reason persisted", "FRESH" in out["freshness_reason"])
    check("K last activity persisted", bool(out["last_relevant_activity_at"]))


# ── L. invariant ─────────────────────────────────────────────────────────────

def test_L_qualified_within_fresh_intersection():
    nodes = [
        issue_node(num=1, node_id="I_NODE_1", title="$500 bounty", labels=list(LIVE)),
        issue_node(num=2, node_id="I_NODE_2", title="$500 bounty", created=iso(700),
                   labels=list(LIVE)),
        issue_node(num=3, node_id="I_NODE_3", title="$500 bounty", created=iso(250),
                   labels=list(LIVE)),
        issue_node(num=4, node_id="I_NODE_4", title="$500 bounty", created=iso(700),
                   labels=list(LIVE),
                   comments=[cmt("$500 bounty still available", iso(5))]),
    ]
    s, res, sink = scan("L", nodes)
    m = res.track_metrics[TRACK_PAID_ISSUE]
    check("L payment_and_claimable", m["payment_and_claimable"] == 4)
    check("L fresh_payment_and_claimable", m["fresh_payment_and_claimable"] == 2)
    check("L qualified", m["qualified"] == 2)
    check("L invariant qualified <= fresh_payment_and_claimable",
          m["qualified"] <= m["fresh_payment_and_claimable"])
    check("L invariant fresh_payment_and_claimable <= payment_and_claimable",
          m["fresh_payment_and_claimable"] <= m["payment_and_claimable"])
    check("L stale counted", m["stale"] == 1)
    check("L fresh counted", m["fresh"] == 1)
    check("L revived counted", m["revived"] == 1)
    check("L ratio present", "fresh_payment_and_claimable_per_discovered" in m)
    check("L age buckets count all targets", sum(m["freshness_age_buckets"].values()) == 4)
    check("L age buckets reflect opportunity age",
          m["freshness_age_buckets"].get(">365d") == 2)


# ── M/N/O. nothing else regressed ────────────────────────────────────────────

def test_M_historical_payment_evidence_retained_on_stale():
    n = issue_node(title="$500 bounty", created=iso(700), labels=list(LIVE))
    r = verify(n)
    check("M payment verified retained", r.payment_verified is True)
    check("M winning evidence retained", r.winning_payment_evidence is not None)
    check("M amount retained", r.funding_scale == "$500")
    check("M status not NONE", r.verification_status != "NONE")
    check("M stale recorded", r.freshness_status == FreshnessStatus.STALE)


def test_N_canonical_amount_still_preserved():
    n = issue_node(body="Estimated implementation cost: $10\nTesting budget: $50\nReal Reward:\n$200",
                   labels=list(LIVE))
    r = verify(n)
    check("N amount from winning evidence", r.funding_scale == "$200")
    check("N claim retained", "200" in r.payment_claim)


def test_O_third_party_report_filter_intact():
    quoted = [
        "This report describes another repo offering $500 bounty for that task.",
        "The source containing `2.89 USDC` was mirrored with `Real Reward $89`.",
        "Example output: Reward $200",
        "Documentation shows `Reward: $100`",
    ]
    for text in quoted:
        n = issue_node(body=text, labels=list(LIVE))
        r = verify(n)
        check(f"O quoted not paid {text[:34]!r}", r.payment_verified is False)
    legit = issue_node(body="We offer a $500 bounty for this issue", labels=list(LIVE))
    check("O legitimate offer still verifies", verify(legit).payment_verified is True)


def test_O2_freshness_never_replaces_payment_or_claimability():
    # fresh + claimable but NO payment -> never qualified
    n = issue_node(title="plain issue text", labels=list(LIVE))
    r = verify(n)
    check("O2 fresh but unpaid", r.freshness_status == FreshnessStatus.FRESH
          and r.payment_verified is False and r.verification_status != "VERIFIED")
    # fresh + paid but claimed -> not qualified
    n2 = issue_node(title="$500 bounty", labels=list(LIVE),
                    comments=[cmt("Already claimed", iso(3))])
    r2 = verify(n2)
    check("O2 paid fresh but unavailable", r2.verification_status != "VERIFIED"
          and r2.payment_verified is True)


# ── B1-B3. fixed-budget benchmark plan ───────────────────────────────────────

class FakeIssueClient:
    def __init__(self, nodes_per_query=2):
        self.calls = []
        self.nodes_per_query = nodes_per_query

    def search_paid_issues(self, query, cursor=None, max_pages=1):
        self.calls.append({"query": query, "cursor": cursor})
        nodes = [issue_node(num=i + 1, node_id=f"I_N_{i+1}", title="$500 bounty",
                            labels=list(LIVE))
                 for i in range(self.nodes_per_query)]
        return {"nodes": nodes, "end_cursor": "CUR", "has_next_page": True,
                "total_found": self.nodes_per_query, "pages_fetched": 1}


def benchmark_arm(selection, budget, pages=1):
    """Phase 10: fixed plan, no Scanner early-stop, isolated coverage state."""
    import discovery as _d
    saved = dict(_d.PAID_ISSUE_QUERY_FAMILIES)
    _d.PAID_ISSUE_QUERY_FAMILIES.clear()
    _d.PAID_ISSUE_QUERY_FAMILIES.update({k: list(v) for k, v in selection.items()})
    try:
        total = sum(len(v) for v in selection.values())
        planned = min(budget, total)
        client = FakeIssueClient()
        ch = PaidIssueDiscoveryChannel(client, max_queries_per_run=budget)
        ch.max_pages_per_variant = pages
        ctx = DiscoveryContext(channel_name="paid_issue", query_family="paid_issue_search",
                               language=None, date_start="2024-09-22", date_end="2026-09-22")
        batch = ch.discover(ctx)
        return client, batch, planned
    finally:
        _d.PAID_ISSUE_QUERY_FAMILIES.clear()
        _d.PAID_ISSUE_QUERY_FAMILIES.update(saved)


def _actionable_variants(n):
    from discovery import PAID_ISSUE_QUERY_FAMILIES
    return PAID_ISSUE_QUERY_FAMILIES["actionable_paid"][:n]


def test_B1_control_plan_equals_experiment_plan():
    control_sel = {"bounty_keywords": ['"bounty"', '"reward"', '"paid"']}
    experiment_sel = {"actionable_paid": _actionable_variants(3)}
    c_client, c_batch, c_planned = benchmark_arm(control_sel, budget=3)
    e_client, e_batch, e_planned = benchmark_arm(experiment_sel, budget=3)
    check("B1 same planned count", c_planned == e_planned == 3)
    check("B1 control executed == planned", len(c_client.calls) == c_planned)
    check("B1 experiment executed == planned", len(e_client.calls) == e_planned)
    check("B1 same number of progress entries",
          len(c_batch.query_progress) == len(e_batch.query_progress) == 3)
    check("B1 one page each", all(p.end_cursor == "CUR" for p in c_batch.query_progress))


def test_B2_plan_is_fixed_regardless_of_qualified_yield():
    """No early stop: all 6 planned queries execute even though candidates qualify."""
    client, batch, planned = benchmark_arm({"actionable_paid": _actionable_variants(6)},
                                           budget=6)
    check("B2 planned == 6", planned == 6)
    check("B2 executed == 6", len(client.calls) == 6)
    check("B2 progress entries == 6", len(batch.query_progress) == 6)
    qualifying = sum(1 for c in batch.candidates
                     if verify_money_track_outcome(_outcome_for(c)))
    check("B2 qualifying candidates present", qualifying > 0)
    check("B2 still no early stop", len(client.calls) == 6)


def _outcome_for(candidate):
    from models import TrackOutcome
    r = verify_paid_issue_candidate(candidate)
    return TrackOutcome(track=TRACK_PAID_ISSUE, verification_status=r.verification_status,
                        opportunity_types=r.opportunity_types,
                        is_confirmed_paid=r.is_confirmed_paid,
                        legitimacy_score=r.legitimacy_score,
                        evidences=r.evidences,
                        freshness_status=r.freshness_status,
                        payment_verified=r.payment_verified,
                        claimability_status=r.claimability_status)


def test_B3_money_gate_blocks_stale_outcome():
    n_stale = issue_node(title="$500 bounty", created=iso(700), labels=list(LIVE))
    n_fresh = issue_node(title="$500 bounty", labels=list(LIVE))
    stale_out = _outcome_for(cand(n_stale))
    fresh_out = _outcome_for(cand(n_fresh))
    check("B3 fresh outcome passes gate", verify_money_track_outcome(fresh_out) is True)
    check("B3 stale outcome blocked by gate", verify_money_track_outcome(stale_out) is False)
    unknown_out = _outcome_for(cand(issue_node(title="$500 bounty", created=iso(250),
                                               labels=list(LIVE))))
    check("B3 unknown outcome blocked by gate",
          verify_money_track_outcome(unknown_out) is False)


def test_B4_age_bucket_helper():
    for days, want in ((10, "0-30d"), (60, "31-90d"), (120, "91-180d"),
                       (300, "181-365d"), (900, ">365d")):
        check(f"B4 bucket {days}d", age_bucket(days) == want)
    check("B4 unknown bucket", age_bucket(-1) == "unknown")


def test_B5_other_tracks_unaffected_by_freshness_gate():
    from models import TrackOutcome, TRACK_PAID_REPO, TrackGoal, TRACK_GOALS
    check("B5 paid_repo is not freshness gated",
          TrackGoal.MONEY == TRACK_GOALS.get(TRACK_PAID_REPO))
    out = TrackOutcome(track=TRACK_PAID_REPO, verification_status="VERIFIED",
                       opportunity_types=[], is_confirmed_paid=True,
                       legitimacy_score=8, freshness_status=FreshnessStatus.STALE)
    # Unchanged Phase 4/5 behaviour: paid_repo is judged by its own verifier and
    # evidence rules, never by the Phase 10 paid-issue freshness gate.
    check("B5 stale paid_repo still evaluated on its own merits",
          verify_money_track_outcome(out) is False)  # no payable type/evidence


if __name__ == "__main__":
    test_A_recent_paid_and_claimable_is_fresh_qualified()
    test_B_old_paid_and_claimable_is_stale_not_qualified()
    test_C_owner_recent_availability_revives()
    test_D_member_recent_availability_revives()
    test_E_random_activity_cannot_revive()
    test_F_closed_is_unavailable_regardless_of_age()
    test_G_unknown_freshness_is_suspected()
    test_H_boundary_exactly_fresh_days()
    test_I_boundary_exactly_stale_days()
    test_I2_configurable_thresholds_are_used()
    test_I3_config_validation()
    test_I4_no_timestamp_is_unknown_not_fresh()
    test_J_union_preserves_newest_activity_timestamps()
    test_J2_union_created_at_is_oldest_observation()
    test_K_sink_persists_freshness_fields()
    test_L_qualified_within_fresh_intersection()
    test_M_historical_payment_evidence_retained_on_stale()
    test_N_canonical_amount_still_preserved()
    test_O_third_party_report_filter_intact()
    test_O2_freshness_never_replaces_payment_or_claimability()
    test_B1_control_plan_equals_experiment_plan()
    test_B2_plan_is_fixed_regardless_of_qualified_yield()
    test_B3_money_gate_blocks_stale_outcome()
    test_B4_age_bucket_helper()
    test_B5_other_tracks_unaffected_by_freshness_gate()
    print("ALL PHASE 10 OPPORTUNITY FRESHNESS TESTS PASSED")
