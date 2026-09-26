"""Phase 8 tests: current payment state + first-party evidence recovery.

A-P  : payment evidence sources, temporal precedence, zero-trust boundaries
Q-T  : payment + claimability temporal integration
P1-P5: production Scanner path (discovery -> union -> resolver -> sink)
C1   : body timestamp contract (GraphQL field + Candidate mapping)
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

from discovery import CandidateUnion, candidate_from_issue_node
from github_client import SEARCH_PAID_ISSUES_QUERY
from models import (
    AIVerdict,
    ClaimabilityStatus,
    PaymentSignal,
    ScanConfig,
    TRACK_PAID_ISSUE,
    VERIFICATION_NONE,
    VERIFICATION_SUSPECTED,
    VERIFICATION_VERIFIED,
)
from paid_issues import (
    PAYMENT_CONFLICTED,
    PAYMENT_NEGATIVE,
    PAYMENT_POSITIVE,
    extract_payment_signals,
    resolve_current_payment_state,
    verify_paid_issue_candidate,
    verify_paid_issue_payment,
)
from scanner import Scanner

REPO = "https://github.com/acme/project"
NOW = "2026-06-01T00:00:00Z"
_CMT_SEQ = [0]


def check(name, cond):
    assert cond, f"FAILED: {name}"
    print(f"  ok: {name}")


def cmt(body, at, assoc="OWNER", login="owner", edited=None):
    _CMT_SEQ[0] += 1
    return {"author": {"login": login}, "authorAssociation": assoc, "body": body,
            "createdAt": at, "lastEditedAt": edited,
            "url": f"{REPO}/issues/7#issuecomment-{_CMT_SEQ[0]}"}


def issue_node(title="Issue", body="", state="OPEN", assoc="OWNER", login="owner",
               comments=None, labels=None, assignees=None, num=7, node_id="I_NODE_7",
               created=None, updated=NOW, edited=None):
    return {
        "id": node_id, "number": num, "title": title, "url": f"{REPO}/issues/{num}",
        "body": body, "state": state,
        # Phase 10: recent creation keeps this suite focused on payment state.
        "createdAt": created or (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),
        "updatedAt": updated,
        "lastEditedAt": edited, "closedAt": None,
        "author": {"login": login}, "authorAssociation": assoc,
        "repository": {"id": "R_ACME", "nameWithOwner": "acme/project", "url": REPO,
                       "stargazerCount": 10, "primaryLanguage": {"name": "Python"}},
        "labels": {"nodes": [{"name": n} for n in (labels or [])]},
        "assignees": {"nodes": [{"login": a} for a in (assignees or [])]},
        "latestComments": {"nodes": comments or []},
    }


def cand(node):
    return candidate_from_issue_node(node, "bounty_keywords", "q")


def verify(node):
    return verify_paid_issue_candidate(cand(node))


def pay_state(node):
    c = cand(node)
    state, _, _ = resolve_current_payment_state(extract_payment_signals(c))
    return state


def make_config(**kwargs):
    d = {"github_tokens": ["dummy"], "target_languages": ["python"],
         "star_range_min": 10, "star_range_max": 1000, "dry_run": True}
    d.update(kwargs)
    return ScanConfig(**d)


# ── A/B/C. title as a first-party source ─────────────────────────────────────

def test_A_authorized_title_payment():
    r = verify(issue_node(title="$500 bounty — fix bug"))
    check("A payment verified", r.payment_verified is True)
    check("A state positive", r.payment_state == PAYMENT_POSITIVE)
    check("A source is title", r.payment_source == "issue_title")
    check("A not qualified (no claimability)", r.verification_status == VERIFICATION_SUSPECTED)
    check("A reason explains source", "issue_title" in r.reasoning)


def test_B_random_author_title_rejected():
    r = verify(issue_node(title="$500 bounty — fix bug", assoc="NONE", login="rando"))
    check("B not verified", r.payment_verified is False)
    check("B unauthorized reason", "unauthorized" in r.reasoning)
    check("B never VERIFIED", r.verification_status != VERIFICATION_VERIFIED)


def test_C_title_without_money_not_proof():
    r = verify(issue_node(title="Bounty — fix bug"))
    check("C not verified", r.payment_verified is False)
    check("C no evidence", r.payment_state != PAYMENT_POSITIVE)


# ── D/E. structured reward recovery ──────────────────────────────────────────

def test_D_structured_reward_forms():
    for body, want in (
        ("Reward:\n$500", "$500"),
        ("Bounty amount:\n200 USDC", "200 USDC"),
        ("Solver reward:\n90 USDC", "90 USDC"),
        ("Payout: $1,000", "$1,000"),
        ("**Reward:**\n`$750`", "$750"),
    ):
        r = verify(issue_node(body=body))
        check(f"D recovered {want!r}", r.payment_verified is True)
        check(f"D source body for {want!r}", r.payment_source == "issue_body")


def test_E_paragraph_gap_not_joined():
    r = verify(issue_node(body="Reward:\n\ndescription paragraph\n\n$500"))
    check("E not joined", r.payment_verified is False)
    check("E no positive state", r.payment_state != PAYMENT_POSITIVE)


def test_E2_money_without_field_not_joined():
    r = verify(issue_node(body="Reward:\nWe pay contributors with recognition badges.\n$500"))
    check("E2 not joined", r.payment_verified is False)


# ── F/G. temporal payment precedence ─────────────────────────────────────────

def test_F_newer_withdrawal_wins():
    node = issue_node(comments=[cmt("Reward: $500", "2026-01-01T00:00:00Z"),
                                cmt("Bounty withdrawn", "2026-01-10T00:00:00Z")])
    r = verify(node)
    check("F payment negative", r.payment_state == PAYMENT_NEGATIVE)
    check("F NONE", r.verification_status == VERIFICATION_NONE)
    check("F reason cites latest", "2026-01-10" in r.reasoning)


def test_G_historical_negative_does_not_block_newer_payout():
    node = issue_node(comments=[cmt("Bounty withdrawn", "2026-01-01T00:00:00Z"),
                                cmt("$500 bounty reopened", "2026-01-10T00:00:00Z")])
    r = verify(node)
    check("G payment verified", r.payment_verified is True)
    check("G reason cites newer signal", "2026-01-10" in r.reasoning)


def test_H_equal_time_conflict():
    node = issue_node(comments=[cmt("Reward: $500", "2026-01-01T00:00:00Z"),
                                cmt("Bounty withdrawn", "2026-01-01T00:00:00Z")])
    r = verify(node)
    check("H conflicted", r.payment_state == PAYMENT_CONFLICTED)
    check("H SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED)
    check("H not verified", r.payment_verified is False)


def test_I_title_body_same_document_conflict():
    r = verify(issue_node(title="$500 bounty", body="Bounty cancelled"))
    check("I conflicted", r.payment_state == PAYMENT_CONFLICTED)
    check("I SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED)


def test_I2_self_contradictory_body_fails_closed():
    r = verify(issue_node(body="Old bounty: $500\nUPDATE: bounty withdrawn"))
    check("I2 never verified", r.verification_status != VERIFICATION_VERIFIED)
    check("I2 not positive", r.payment_state != PAYMENT_POSITIVE)


# ── J/K. unauthorized actors cannot veto ─────────────────────────────────────

def test_J_random_negative_cannot_veto_title():
    node = issue_node(title="$500 bounty",
                      comments=[cmt("Bounty withdrawn", "2026-01-10T00:00:00Z",
                                    assoc="NONE", login="rando")])
    r = verify(node)
    check("J still verified", r.payment_verified is True)
    check("J positive", r.payment_state == PAYMENT_POSITIVE)


def test_K_random_negative_cannot_veto_body():
    node = issue_node(body="$500 reward",
                      comments=[cmt("Bounty withdrawn", "2026-01-10T00:00:00Z",
                                    assoc="NONE", login="rando")])
    r = verify(node)
    check("K still verified", r.payment_verified is True)


# ── L/M/N. zero-trust boundaries ─────────────────────────────────────────────

def test_L_single_bounty_label_is_not_payment():
    r = verify(issue_node(body="plain text", labels=["bounty"]))
    check("L not verified", r.payment_verified is False)


def test_M_labels_affect_claimability_not_payment():
    r = verify(issue_node(body="plain text", labels=["bounty", "help wanted"]))
    check("M claimable", r.claimability_status == ClaimabilityStatus.CLAIMABLE)
    check("M not paid", r.payment_verified is False)
    check("M not VERIFIED", r.verification_status != VERIFICATION_VERIFIED)


def test_N_platform_link_alone_is_not_payment():
    for body in ("See https://algora.io/acme/bounties/1",
                 "Tracked on polar.sh",
                 "https://app.opire.dev/issue/1"):
        r = verify(issue_node(body=body))
        check(f"N link only {body[:24]!r}", r.payment_verified is False)


def test_O_implausible_amounts_rejected():
    for title in ("$99,999,999 bounty — fix bug", "$0 bounty — fix bug",
                  "$10^80 bounty — fix bug"):
        r = verify(issue_node(title=title))
        check(f"O rejected {title[:22]!r}", r.payment_verified is False)


# ── P. body effective timestamp ──────────────────────────────────────────────

def test_P_body_effective_at_is_last_edited():
    node = issue_node(body="$500 reward", edited="2026-03-01T00:00:00Z",
                      comments=[cmt("Bounty withdrawn", "2026-02-01T00:00:00Z")])
    c = cand(node)
    check("P effective at lastEditedAt", c.issue_body_effective_at == "2026-03-01T00:00:00Z")
    check("P effective != updatedAt", c.issue_body_effective_at != c.issue_updated_at)
    r = verify(node)
    check("P current body wins over older withdrawal", r.payment_verified is True)


def test_P2_body_effective_at_falls_back_to_created():
    c = cand(issue_node(body="$500 reward", created="2026-01-05T00:00:00Z"))
    check("P2 falls back to createdAt", c.issue_body_effective_at == "2026-01-05T00:00:00Z")


def test_C1_body_timestamp_contract():
    check("C1 GraphQL requests Issue.lastEditedAt", "lastEditedAt" in SEARCH_PAID_ISSUES_QUERY)
    check("C1 GraphQL keeps updatedAt", "updatedAt" in SEARCH_PAID_ISSUES_QUERY)
    c = cand(issue_node(body="x", created="2026-01-01T00:00:00Z", updated=NOW,
                        edited="2026-04-01T00:00:00Z"))
    check("C1 mapped from lastEditedAt", c.issue_body_effective_at == "2026-04-01T00:00:00Z")
    check("C1 updatedAt is not body time", c.issue_updated_at == NOW)
    check("C1 signals typed", isinstance(extract_payment_signals(c), list))
    ev = [e for e in c.evidences if e.source_kind == "issue_title"]
    check("C1 title evidence typed", all(hasattr(e, "evidence_type") for e in ev))


# ── Q/R/S/T. integration ─────────────────────────────────────────────────────

def test_Q_withdrawal_then_reopened_is_qualified():
    # Payment temporality is what this proves; claimability comes from the
    # existing Phase 7 availability pattern (Phase 8 must not add new ones).
    node = issue_node(comments=[cmt("Bounty withdrawn", "2026-01-01T00:00:00Z"),
                                cmt("$500 bounty reopened — available to work on",
                                    "2026-01-10T00:00:00Z")])
    r = verify(node)
    check("Q payment verified", r.payment_verified is True)
    check("Q VERIFIED", r.verification_status == VERIFICATION_VERIFIED)
    check("Q claimable", r.claimability_status == ClaimabilityStatus.CLAIMABLE)


def test_R_payment_verified_but_claimed():
    node = issue_node(body="$500 reward",
                      comments=[cmt("Already claimed", "2026-01-10T00:00:00Z")])
    r = verify(node)
    check("R payment verified", r.payment_verified is True)
    check("R NONE", r.verification_status == VERIFICATION_NONE)


def test_S_labels_alone_are_not_qualified():
    r = verify(issue_node(body="plain text", labels=["bounty", "help wanted"]))
    check("S not qualified", r.verification_status != VERIFICATION_VERIFIED)


def test_T_title_payment_plus_label_claimability():
    r = verify(issue_node(title="$500 bounty — implement feature",
                          labels=["bounty", "help wanted"]))
    check("T payment from title", r.payment_source == "issue_title")
    check("T VERIFIED", r.verification_status == VERIFICATION_VERIFIED)
    check("T claimable", r.claimability_status == ClaimabilityStatus.CLAIMABLE)


# ── merge coherence ──────────────────────────────────────────────────────────

def test_U_union_preserves_body_timestamps():
    n1 = issue_node(body="$500 reward", created="2026-01-01T00:00:00Z", edited=None)
    n2 = issue_node(body="$500 reward", created="2026-01-01T00:00:00Z",
                    edited="2026-05-01T00:00:00Z")
    u = CandidateUnion()
    u.add(cand(n1))
    u.add(cand(n2))
    merged = u.values()[0]
    check("U identical body takes newest timestamp",
          merged.issue_body_effective_at == "2026-05-01T00:00:00Z")
    check("U body preserved", merged.issue_body_full == "$500 reward")
    check("U one candidate only", len(u) == 1)


def test_U2_union_pairs_different_bodies_with_own_timestamp():
    n1 = issue_node(body="Reward: $500", created="2026-01-01T00:00:00Z")
    n2 = issue_node(body="Reward: $500\nMore detail here", created="2026-01-01T00:00:00Z",
                    edited="2026-05-01T00:00:00Z")
    u = CandidateUnion()
    u.add(cand(n1))
    u.add(cand(n2))
    merged = u.values()[0]
    check("U2 longer body kept", merged.issue_body_full.endswith("More detail here"))
    check("U2 timestamp belongs to that body",
          merged.issue_body_effective_at == "2026-05-01T00:00:00Z")
    check("U2 no mismatched pairing",
          merged.issue_updated_at == NOW or merged.issue_updated_at is None)


def test_V_payment_signal_model_fields():
    node = issue_node(title="$500 bounty", body="$500 reward")
    signals = extract_payment_signals(cand(node))
    check("V signals produced", len(signals) >= 1)
    s = signals[0]
    check("V typed PaymentSignal", isinstance(s, PaymentSignal))
    check("V authoritative", s.is_authoritative is True)
    check("V timestamp retained", bool(s.timestamp))
    check("V evidence retained", s.evidence is not None)


# ── production path ──────────────────────────────────────────────────────────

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
                          verification_status=VERIFICATION_SUSPECTED,
                          requires_deep_review=True) for b in batch]


def scan(prefix, paid_nodes):
    tmp = tempfile.mkdtemp(prefix=f"gitscan_p8_{prefix}_")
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
        shutil.rmtree(tmp, ignore_errors=True)


def test_P1_title_payment_qualified_reaches_sink():
    node = issue_node(title="$500 bounty — implement feature",
                      labels=["bounty", "help wanted"])
    s, res, sink = scan("P1", [node])
    check("P1 qualified", len(res.qualified) == 1)
    check("P1 one sink record", len(sink) == 1)
    out = sink[0]["track_outcomes"][TRACK_PAID_ISSUE]
    check("P1 sink payment_source title", out["payment_source"] == "issue_title")
    check("P1 sink payment_state positive", out["payment_state"] == PAYMENT_POSITIVE)
    check("P1 sink status VERIFIED", sink[0]["verification_status"] == VERIFICATION_VERIFIED)


def test_P2_latest_withdrawal_rejected():
    node = issue_node(title="$500 bounty", created="2026-01-01T00:00:00Z",
                      comments=[cmt("Reward: $500", "2026-01-01T00:00:00Z"),
                                cmt("Bounty withdrawn", "2026-01-10T00:00:00Z")],
                      labels=["bounty", "help wanted"])
    s, res, sink = scan("P2", [node])
    check("P2 not qualified", len(res.qualified) == 0)
    check("P2 empty sink", sink == [])
    entry = s._canonical_entries["github:issue:I_NODE_7"]
    check("P2 outcome NONE",
          entry.track_outcomes[TRACK_PAID_ISSUE].verification_status == VERIFICATION_NONE)


def test_P3_duplicate_query_merge_preserves_timestamps():
    """Same issue from several query variants; newer body edit must win."""
    older = issue_node(title="$500 bounty", body="$500 reward",
                       created="2026-01-01T00:00:00Z", edited=None,
                       comments=[cmt("Bounty withdrawn", "2026-02-01T00:00:00Z")])
    newer = issue_node(title="$500 bounty", body="$500 reward",
                       created="2026-01-01T00:00:00Z", edited="2026-03-01T00:00:00Z",
                       comments=[cmt("Bounty withdrawn", "2026-02-01T00:00:00Z")])
    s, res, sink = scan("P3", [older, newer, older])
    entry = s._canonical_entries["github:issue:I_NODE_7"]
    outcome = entry.track_outcomes[TRACK_PAID_ISSUE]
    check("P3 payment verified after merge", outcome.payment_verified is True)
    check("P3 merged body timestamp is newest",
          entry.track_outcomes[TRACK_PAID_ISSUE].payment_state == PAYMENT_POSITIVE)


def test_P4_structured_reward_production():
    node = issue_node(body="Reward:\n$500", labels=["bounty", "help wanted"])
    s, res, sink = scan("P4", [node])
    check("P4 qualified", len(res.qualified) == 1)
    check("P4 source body",
          sink[0]["track_outcomes"][TRACK_PAID_ISSUE]["payment_source"] == "issue_body")


def test_P5_random_user_title_rejected_production():
    node = issue_node(title="$500 bounty — please fix", assoc="NONE", login="rando",
                      labels=["bounty", "help wanted"])
    s, res, sink = scan("P5", [node])
    check("P5 not qualified", len(res.qualified) == 0)
    check("P5 sink empty", sink == [])
    out = s._canonical_entries["github:issue:I_NODE_7"].track_outcomes[TRACK_PAID_ISSUE]
    check("P5 not payment verified", out.payment_verified is False)


def test_P6_metrics_breakdown():
    nodes = [
        issue_node(num=1, node_id="I_NODE_1", title="$500 bounty",
                   labels=["bounty", "help wanted"]),
        issue_node(num=2, node_id="I_NODE_2", body="$500 reward",
                   labels=["bounty", "help wanted"]),
        issue_node(num=3, node_id="I_NODE_3",
                   comments=[cmt("Reward: $500", "2026-01-01T00:00:00Z")],
                   labels=["bounty", "help wanted"]),
        issue_node(num=4, node_id="I_NODE_4", body="$500 reward",
                   created="2026-01-01T00:00:00Z",
                   comments=[cmt("Bounty withdrawn", "2026-01-10T00:00:00Z")]),
        issue_node(num=5, node_id="I_NODE_5", labels=["bounty", "help wanted"]),
    ]
    s, res, sink = scan("P6", nodes)
    m = res.track_metrics[TRACK_PAID_ISSUE]
    check("P6 payment_verified", m["payment_verified"] == 3)
    check("P6 from_title", m["payment_from_title"] == 1)
    check("P6 from_body", m["payment_from_body"] == 1)
    check("P6 from_comment", m["payment_from_comment"] == 1)
    check("P6 payment_negative", m["payment_negative"] == 1)
    check("P6 claimable_all", m["claimable_all"] == 4)
    check("P6 claimable_and_payment_verified", m["claimable_and_payment_verified"] == 3)
    check("P6 qualified", m["qualified"] == 3)
    check("P6 unique targets not double counted", m["payment_verified"] ==
          m["payment_from_title"] + m["payment_from_body"] + m["payment_from_comment"])


if __name__ == "__main__":
    test_A_authorized_title_payment()
    test_B_random_author_title_rejected()
    test_C_title_without_money_not_proof()
    test_D_structured_reward_forms()
    test_E_paragraph_gap_not_joined()
    test_E2_money_without_field_not_joined()
    test_F_newer_withdrawal_wins()
    test_G_historical_negative_does_not_block_newer_payout()
    test_H_equal_time_conflict()
    test_I_title_body_same_document_conflict()
    test_I2_self_contradictory_body_fails_closed()
    test_J_random_negative_cannot_veto_title()
    test_K_random_negative_cannot_veto_body()
    test_L_single_bounty_label_is_not_payment()
    test_M_labels_affect_claimability_not_payment()
    test_N_platform_link_alone_is_not_payment()
    test_O_implausible_amounts_rejected()
    test_P_body_effective_at_is_last_edited()
    test_P2_body_effective_at_falls_back_to_created()
    test_C1_body_timestamp_contract()
    test_Q_withdrawal_then_reopened_is_qualified()
    test_R_payment_verified_but_claimed()
    test_S_labels_alone_are_not_qualified()
    test_T_title_payment_plus_label_claimability()
    test_U_union_preserves_body_timestamps()
    test_U2_union_pairs_different_bodies_with_own_timestamp()
    test_V_payment_signal_model_fields()
    test_P1_title_payment_qualified_reaches_sink()
    test_P2_latest_withdrawal_rejected()
    test_P3_duplicate_query_merge_preserves_timestamps()
    test_P4_structured_reward_production()
    test_P5_random_user_title_rejected_production()
    test_P6_metrics_breakdown()
    print("ALL PHASE 8 PAYMENT CURRENT-STATE TESTS PASSED")
