"""Phase 9 tests: canonical payment evidence coherence + actionable paid discovery.

A-Q   : canonical amount / winning evidence / provenance / metrics
P1-P6 : production Scanner path through to the sink
I1-I2 : isolated audit state (benchmark must not touch production state)
"""

import hashlib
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
    DiscoveryCoverageState,
    DiscoveryQueryProgress,
    PAID_ISSUE_QUERY_FAMILIES,
    build_paid_issue_queries,
    candidate_from_issue_node,
)
from models import (
    AIVerdict,
    ClaimabilityStatus,
    ScanConfig,
    TRACK_PAID_ISSUE,
    VERIFICATION_NONE,
    VERIFICATION_SUSPECTED,
    VERIFICATION_VERIFIED,
)
from paid_issues import (
    extract_amount_from_evidence,
    extract_payment_signals,
    select_winning_positive_signal,
    verify_paid_issue_candidate,
)
from scanner import Scanner

REPO = "https://github.com/acme/project"
ROOT = _REPO_ROOT
_CMT_SEQ = [0]


def check(name, cond):
    assert cond, f"FAILED: {name}"
    print(f"  ok: {name}")


def cmt(body, at, assoc="OWNER", login="owner"):
    _CMT_SEQ[0] += 1
    return {"author": {"login": login}, "authorAssociation": assoc, "body": body,
            "createdAt": at, "lastEditedAt": None,
            "url": f"{REPO}/issues/7#issuecomment-{_CMT_SEQ[0]}"}


def issue_node(title="Issue", body="", state="OPEN", assoc="OWNER", login="owner",
               comments=None, labels=None, assignees=None, num=7, node_id="I_NODE_7",
               created=None, updated="2026-06-01T00:00:00Z", edited=None):
    return {
        "id": node_id, "number": num, "title": title, "url": f"{REPO}/issues/{num}",
        "body": body, "state": state,
        # Phase 10: recent creation keeps output-amount cases on the qualifying path.
        "createdAt": created or (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),
        "updatedAt": updated, "lastEditedAt": edited, "closedAt": None,
        "author": {"login": login}, "authorAssociation": assoc,
        "repository": {"id": "R_ACME", "nameWithOwner": "acme/project", "url": REPO,
                       "stargazerCount": 10, "primaryLanguage": {"name": "Python"}},
        "labels": {"nodes": [{"name": n} for n in (labels or [])]},
        "assignees": {"nodes": [{"login": a} for a in (assignees or [])]},
        "latestComments": {"nodes": comments or []},
    }


def cand(node, family="bounty_keywords"):
    return candidate_from_issue_node(node, family, "q")


def verify(node, family="bounty_keywords"):
    return verify_paid_issue_candidate(cand(node, family))


def make_config(**kwargs):
    d = {"github_tokens": ["dummy"], "target_languages": ["python"],
         "star_range_min": 10, "star_range_max": 1000, "dry_run": True}
    d.update(kwargs)
    return ScanConfig(**d)


# ── A. multiple money tokens, winning evidence amount retained ───────────────

def test_A_winning_evidence_amount_only():
    node = issue_node(body="Estimated implementation cost: $10\n"
                           "Testing budget: $50\nReal Reward:\n$200")
    r = verify(node)
    check("A payment verified", r.payment_verified is True)
    check("A amount is $200", r.funding_scale == "$200")
    check("A evidence retained", r.winning_payment_evidence is not None)
    check("A amount == evidence claim amount",
          extract_amount_from_evidence(r.winning_payment_evidence) == "$200")
    check("A not $10/$50", r.funding_scale not in ("$10", "$50"))


def test_A2_amount_helper_is_claim_local():
    node = issue_node(body="$10 cost\n$50 budget")
    c = cand(node)
    sigs = [s for s in extract_payment_signals(c) if s.state == "positive"]
    check("A2 no positive evidence", sigs == [])
    check("A2 unknown for empty claim",
          extract_amount_from_evidence(None) == "unknown")


# ── B. newer payout beats historical amount ──────────────────────────────────

def test_B_newer_payment_wins_amount():
    # Phase 10: explicit creation date keeps the body older than the comment, so
    # the comment really is the newest payment statement (the fixture's intent).
    node = issue_node(body="$100 bounty", created="2026-01-01T00:00:00Z",
                      comments=[cmt("$500 bounty reopened — available to work on",
                                    "2026-01-10T00:00:00Z")])
    r = verify(node)
    check("B verified", r.payment_verified is True)
    check("B amount $500", r.funding_scale == "$500")
    check("B winning ts is newest", r.payment_timestamp == "2026-01-10T00:00:00Z")
    check("B source is comment", r.payment_source == "issue_comment")


# ── C. withdrawn latest exposes no stale amount ──────────────────────────────

def test_C_withdrawn_latest_has_no_current_amount():
    # Phase 10: explicit creation date keeps the body older than the withdrawal.
    node = issue_node(body="$500 reward", created="2026-01-01T00:00:00Z",
                      comments=[cmt("Bounty withdrawn", "2026-01-10T00:00:00Z")])
    r = verify(node)
    check("C NONE", r.verification_status == VERIFICATION_NONE)
    check("C amount unknown", r.funding_scale == "unknown")
    check("C no winning evidence", r.winning_payment_evidence is None)
    check("C historical evidence still raw", any(
        e.supports_paid_claim for e in r.evidences))


# ── D/E/F. source-specific winner ────────────────────────────────────────────

def test_D_title_winner_amount():
    r = verify(issue_node(title="$750 bounty — implement X"))
    check("D amount", r.funding_scale == "$750")
    check("D source", r.payment_source == "issue_title")
    check("D evidence type", r.payment_evidence_type == "explicit_reward")


def test_E_comment_winner_amount():
    r = verify(issue_node(comments=[cmt("$300 reward", "2026-01-05T00:00:00Z")]))
    check("E amount", r.funding_scale == "$300")
    check("E source", r.payment_source == "issue_comment")


def test_F_structured_adjacent_amount():
    r = verify(issue_node(body="Reward:\n$500"))
    check("F amount", r.funding_scale == "$500")
    check("F claim carries joined text", "500" in r.payment_claim and "eward" in r.payment_claim)


def test_F2_observed_bilingual_structured_format():
    r = verify(issue_node(body="### 真实赏金（USD）/ Real Reward\n$200\n\nmore text"))
    check("F2 verified", r.payment_verified is True)
    check("F2 amount $200", r.funding_scale == "$200")


# ── G/H. determinism and merge ───────────────────────────────────────────────

def test_G_equal_time_winner_is_order_independent():
    a = cmt("$500 reward", "2026-01-10T00:00:00Z")
    b = cmt("$700 reward", "2026-01-10T00:00:00Z")
    r1 = verify(issue_node(comments=[a, b]))
    r2 = verify(issue_node(comments=[b, a]))
    check("G same amount either order", r1.funding_scale == r2.funding_scale)
    check("G deterministic winner", r1.payment_claim == r2.payment_claim)


def test_H_union_preserves_winning_timestamp():
    older = issue_node(body="$100 reward", created="2026-01-01T00:00:00Z", edited=None)
    newer = issue_node(body="$100 reward", created="2026-01-01T00:00:00Z",
                       edited="2026-03-01T00:00:00Z",
                       comments=[cmt("$500 reward", "2026-04-01T00:00:00Z")])
    u = CandidateUnion()
    u.add(cand(newer))
    u.add(cand(older))
    merged = u.values()[0]
    check("H one candidate", len(u) == 1)
    sigs = extract_payment_signals(merged)
    winner = select_winning_positive_signal(sigs)
    check("H winner is newest", winner is not None and winner.timestamp == "2026-04-01T00:00:00Z")
    check("H merged amount", extract_amount_from_evidence(winner.evidence) == "$500")
    check("H newest body effective time kept",
          merged.issue_body_effective_at == "2026-03-01T00:00:00Z")


# ── I/J/K. output coherence ──────────────────────────────────────────────────

class FakeGitHub:
    def __init__(self, paid=None):
        self.paid = paid or []
        self.paid_calls = 0

    def search_macro_ecosystems(self, *a, **k):
        return []

    def search_paid_issues(self, *a, **k):
        self.paid_calls += 1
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
                          verification_status=VERIFICATION_SUSPECTED,
                          requires_deep_review=True) for b in batch]


def scan(prefix, paid_nodes, output_dir=None):
    tmp = output_dir or tempfile.mkdtemp(prefix=f"gitscan_p9_{prefix}_")
    try:
        s = Scanner(make_config(output_dir=tmp, dry_run=False, min_qualified_repos=1))
        for ch in s.discovery_channels:
            ch.github_client = FakeGitHub(paid=paid_nodes)
        s.ai_orchestrator = FakeAI()
        res = s.run_scan()
        p = Path(tmp) / "target_repo.json"
        sink = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
        return s, res, sink
    finally:
        if output_dir is None:
            shutil.rmtree(tmp, ignore_errors=True)


def test_I_target_entry_amount_from_track_outcome():
    node = issue_node(body="Estimated implementation cost: $10\n"
                           "Testing budget: $50\nReal Reward:\n$200",
                      labels=["bounty", "help wanted"])
    s, res, sink = scan("I", [node])
    entry = s._canonical_entries["github:issue:I_NODE_7"]
    check("I outcome amount", entry.track_outcomes[TRACK_PAID_ISSUE].amount == "$200")
    check("I entry bounty_amount", entry.bounty_amount == "$200")


def test_J_sink_amount_matches_winning_evidence():
    node = issue_node(body="Estimated implementation cost: $10\n"
                           "Testing budget: $50\nReal Reward:\n$200",
                      labels=["bounty", "help wanted"])
    s, res, sink = scan("J", [node])
    check("J qualified", len(res.qualified) == 1)
    check("J sink amount $200", sink[0]["bounty_amount"] == "$200")
    out = sink[0]["track_outcomes"][TRACK_PAID_ISSUE]
    check("J sink outcome amount $200", out["amount"] == "$200")
    check("J sink payment_claim retained", "$200" in out["payment_claim"])
    check("J sink not legacy amount", sink[0]["bounty_amount"] not in ("$10", "$50"))


def test_K_unknown_cannot_overwrite_known():
    node = issue_node(title="$500 bounty", labels=["bounty", "help wanted"])
    s, res, sink = scan("K", [node])
    check("K known amount", sink[0]["bounty_amount"] == "$500")
    # Re-apply the same track outcome twice; known must survive.
    from models import merge_track_outcome_maps, aggregate_money_metadata
    entry = s._canonical_entries["github:issue:I_NODE_7"]
    merged = merge_track_outcome_maps(entry.track_outcomes, entry.track_outcomes)
    agg = aggregate_money_metadata(merged)
    check("K aggregate keeps known amount", agg["bounty_amount"] == "$500")
    order_swapped = merge_track_outcome_maps(entry.track_outcomes, {})
    check("K order-independent", aggregate_money_metadata(order_swapped)["bounty_amount"] == "$500")


# ── L/M/N. actionable_paid is discovery only ─────────────────────────────────

def test_L_actionable_hit_without_payment_does_not_verify():
    node = issue_node(title="CLAIM YOUR REWARD HERE", body="go to https://example.com",
                      labels=["bounty", "help wanted"])
    r = verify(node, family="actionable_paid")
    check("L discovered by actionable family", any(
        p.query_family == "actionable_paid" for p in cand(node, "actionable_paid").discovery_provenance))
    check("L not payment verified", r.payment_verified is False)
    check("L not VERIFIED", r.verification_status != VERIFICATION_VERIFIED)


def test_M_actionable_hit_paid_but_unavailable_does_not_qualify():
    node = issue_node(title="$500 bounty", body="$500 reward",
                      comments=[cmt("Already claimed", "2026-01-10T00:00:00Z")],
                      labels=["bounty", "help wanted"])
    r = verify(node, family="actionable_paid")
    check("M payment verified", r.payment_verified is True)
    check("M NONE (unavailable)", r.verification_status == VERIFICATION_NONE)


def test_N_actionable_hit_paid_and_claimable_qualifies():
    node = issue_node(title="$500 bounty", labels=["bounty", "help wanted"])
    r = verify(node, family="actionable_paid")
    check("N claimable", r.claimability_status == ClaimabilityStatus.CLAIMABLE)
    check("N VERIFIED", r.verification_status == VERIFICATION_VERIFIED)


def test_O_union_keeps_actionable_provenance():
    node = issue_node(title="$500 bounty", labels=["bounty", "help wanted"])
    u = CandidateUnion()
    u.add(cand(node, "bounty_keywords"))
    u.add(cand(node, "actionable_paid"))
    u.add(cand(node, "platform_terms"))
    merged = u.values()[0]
    families = {p.query_family for p in merged.discovery_provenance}
    check("O one candidate", len(u) == 1)
    check("O all families kept", {"bounty_keywords", "actionable_paid",
                                  "platform_terms"} <= families)


# ── P/Q. metrics and invariants ──────────────────────────────────────────────

def test_P_metrics_intersection_and_actionable():
    nodes = [
        issue_node(num=1, node_id="I_NODE_1", title="$500 bounty",
                   labels=["bounty", "help wanted"]),
        issue_node(num=2, node_id="I_NODE_2", title="$400 bounty"),  # paid, unknown
        issue_node(num=3, node_id="I_NODE_3", labels=["bounty", "help wanted"]),  # claimable, unpaid
        issue_node(num=4, node_id="I_NODE_4", title="$500 bounty",
                   comments=[cmt("Already claimed", "2026-01-10T00:00:00Z")],
                   labels=["bounty", "help wanted"]),  # paid, unavailable
    ]
    tmp = tempfile.mkdtemp(prefix="gitscan_p9_P_")
    try:
        s = Scanner(make_config(output_dir=tmp, dry_run=False, min_qualified_repos=1))
        from discovery import PaidIssueDiscoveryChannel
        for ch in s.discovery_channels:
            ch.github_client = FakeGitHub(paid=nodes)
            if isinstance(ch, PaidIssueDiscoveryChannel):
                # Mark half the batch as actionable-family discoveries.
                real = ch.discover

                def wrapped(context, real=real):
                    batch = real(context)
                    for c in batch.candidates:
                        if c.issue_number in (1, 4):
                            c.discovery_provenance.append(
                                type(c.discovery_provenance[0])(
                                    channel="paid_issue", query_family="actionable_paid",
                                    query="q", discovered_at="now", source_ref=None))
                    return batch

                ch.discover = wrapped
        s.ai_orchestrator = FakeAI()
        res = s.run_scan()
        m = res.track_metrics[TRACK_PAID_ISSUE]
        check("P payment_verified", m["payment_verified"] == 3)
        check("P claimable_all", m["claimable_all"] == 2)
        check("P payment_and_claimable == 1", m["payment_and_claimable"] == 1)
        check("P qualified == 1", m["qualified"] == 1)
        check("P actionable discovered", m["discovered_actionable_paid"] == 2)
        check("P actionable payment_verified", m["payment_verified_actionable_paid"] == 2)
        check("P actionable claimable", m["claimable_actionable_paid"] == 1)
        check("P actionable qualified", m["qualified_actionable_paid"] == 1)
        check("P ratio present", m["payment_and_claimable_per_discovered"] == round(1 / 4, 3))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_Q_qualified_never_exceeds_intersection():
    nodes = [
        issue_node(num=1, node_id="I_NODE_1", title="$500 bounty",
                   labels=["bounty", "help wanted"]),
        issue_node(num=2, node_id="I_NODE_2", labels=["bounty", "help wanted"]),
        issue_node(num=3, node_id="I_NODE_3", title="$500 bounty"),
    ]
    s, res, sink = scan("Q", nodes)
    m = res.track_metrics[TRACK_PAID_ISSUE]
    check("Q qualified <= payment_and_claimable",
          m["qualified"] <= m["payment_and_claimable"])
    check("Q qualified <= claimable_all", m["qualified"] <= m["claimable_all"])
    check("Q qualified <= payment_verified", m["qualified"] <= m["payment_verified"])


# ── R. query family shape ────────────────────────────────────────────────────

def test_R_actionable_family_exists_and_is_bounded():
    check("R family present", "actionable_paid" in PAID_ISSUE_QUERY_FAMILIES)
    variants = PAID_ISSUE_QUERY_FAMILIES["actionable_paid"]
    check("R <= 8 variants", len(variants) <= 8)
    check("R variants non-empty", all(v.strip() for v in variants))
    for legacy in ("bounty_keywords", "monetary_signals", "platform_terms",
                   "bounty_labels", "bot_command_signals"):
        check(f"R legacy family preserved {legacy}", legacy in PAID_ISSUE_QUERY_FAMILIES)
    queries = [q for f, _, q in build_paid_issue_queries("2024-09-22") if f == "actionable_paid"]
    check("R q include state:open", all("state:open" in q for q in queries))
    check("R q include date window", all("updated:>=2024-09-22" in q for q in queries))
    check("R one query per variant", len(queries) == len(variants))
    check("R pairing is bounded 2-term", all(q.count('"') <= 4 for q in queries))


# ── I1/I2. isolated audit state ──────────────────────────────────────────────

def test_I1_isolated_state_is_fresh():
    a = DiscoveryCoverageState()
    a.record_query_progress("paid_issue", DiscoveryQueryProgress(
        query_family="actionable_paid", query_variant='"bounty" "help wanted"',
        query="q", end_cursor="CURSOR_A", has_next_page=True, total_found=42))
    tmp_a = Path(tempfile.mkdtemp(prefix="gitscan_p9_state_a_"))
    tmp_b = Path(tempfile.mkdtemp(prefix="gitscan_p9_state_b_"))
    try:
        a.save_to_file(tmp_a / ".discovery_coverage.json")
        loaded_a = DiscoveryCoverageState.load_from_file(tmp_a / ".discovery_coverage.json")
        loaded_b = DiscoveryCoverageState.load_from_file(tmp_b / ".discovery_coverage.json")
        got_a = loaded_a.get_query_progress("paid_issue", "actionable_paid",
                                            '"bounty" "help wanted"')
        got_b = loaded_b.get_query_progress("paid_issue", "actionable_paid",
                                            '"bounty" "help wanted"')
        check("I1 state A resumes cursor", got_a is not None and got_a.get("end_cursor") == "CURSOR_A")
        check("I1 state B is fresh", got_b is None)
    finally:
        shutil.rmtree(tmp_a, ignore_errors=True)
        shutil.rmtree(tmp_b, ignore_errors=True)


def test_I2_audit_does_not_touch_repo_state():
    watched = [ROOT / "scanned_history.json", ROOT / ".discovery_coverage.json",
               ROOT / "target_repo.json"]
    before = {p: (hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None)
              for p in watched}
    node = issue_node(title="$500 bounty", labels=["bounty", "help wanted"])
    s, res, sink = scan("I2", [node])
    after = {p: (hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None)
             for p in watched}
    check("I2 repo state untouched", before == after)
    check("I2 scan used isolated sink", len(sink) == 1)


if __name__ == "__main__":
    test_A_winning_evidence_amount_only()
    test_A2_amount_helper_is_claim_local()
    test_B_newer_payment_wins_amount()
    test_C_withdrawn_latest_has_no_current_amount()
    test_D_title_winner_amount()
    test_E_comment_winner_amount()
    test_F_structured_adjacent_amount()
    test_F2_observed_bilingual_structured_format()
    test_G_equal_time_winner_is_order_independent()
    test_H_union_preserves_winning_timestamp()
    test_I_target_entry_amount_from_track_outcome()
    test_J_sink_amount_matches_winning_evidence()
    test_K_unknown_cannot_overwrite_known()
    test_L_actionable_hit_without_payment_does_not_verify()
    test_M_actionable_hit_paid_but_unavailable_does_not_qualify()
    test_N_actionable_hit_paid_and_claimable_qualifies()
    test_O_union_keeps_actionable_provenance()
    test_P_metrics_intersection_and_actionable()
    test_Q_qualified_never_exceeds_intersection()
    test_R_actionable_family_exists_and_is_bounded()
    test_I1_isolated_state_is_fresh()
    test_I2_audit_does_not_touch_repo_state()
    print("ALL PHASE 9 PAYMENT EVIDENCE COHERENCE TESTS PASSED")
