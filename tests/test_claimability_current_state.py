"""Phase 7 tests: current-state claimability (temporal) + safe recall recovery.

A-P  : temporal precedence, source completeness, context-local language, recovery
P1-P5: production Scanner path (funnel + sink behaviour)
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

from discovery import candidate_from_issue_node
from models import (
    AIVerdict,
    ClaimabilitySignal,
    ClaimabilityStatus,
    ScanConfig,
    TRACK_PAID_ISSUE,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
)
from paid_issues import (
    evaluate_issue_claimability,
    extract_claimability_signals,
    parse_structured_claimability_state,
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


REPO = "https://github.com/acme/project"
NODE = "R_ACME"
NOW = datetime.now(timezone.utc).isoformat()
REWARD = "$500 reward for fixing this issue"

_CMT_SEQ = [0]


def cmt(body, at, assoc="OWNER", login="owner"):
    """Unique comment URL per comment (GitHub comment URLs are unique)."""
    _CMT_SEQ[0] += 1
    return {"author": {"login": login}, "authorAssociation": assoc, "body": body,
            "createdAt": at, "lastEditedAt": None,
            "url": f"{REPO}/issues/7#issuecomment-{_CMT_SEQ[0]}"}


def issue_node(body=REWARD, state="OPEN", comments=None, assignees=None, labels=None,
               assoc="OWNER", login="owner", updated=None, num=7, node_id="I_NODE_7",
               url=None, created=None):
    return {
        "id": node_id, "number": num, "title": f"Issue {num}",
        "url": url or f"{REPO}/issues/{num}", "body": body, "state": state,
        # Phase 10: recent creation keeps this suite focused on claimability.
        "createdAt": created or (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),
        "updatedAt": updated or NOW, "closedAt": None,
        "author": {"login": login}, "authorAssociation": assoc,
        "repository": {"id": NODE, "nameWithOwner": "acme/project", "url": REPO,
                       "stargazerCount": 10, "primaryLanguage": {"name": "Python"}},
        "labels": {"nodes": [{"name": n} for n in (labels or [])]},
        "assignees": {"nodes": [{"login": a} for a in (assignees or [])]},
        "latestComments": {"nodes": comments or []},
    }


def cand(node):
    return candidate_from_issue_node(node, "bounty_keywords", "q")


def status_of(node):
    return verify_paid_issue_candidate(cand(node)).verification_status


def claim_of(node):
    return evaluate_issue_claimability(cand(node))[0]


# ── A/B/C/D. temporal precedence ─────────────────────────────────────────────

def test_A_older_unavailable_then_newer_available():
    node = issue_node(comments=[cmt("Already claimed", "2026-01-01T00:00:00Z"),
                                cmt("Reopened and available to work on", "2026-01-10T00:00:00Z")])
    r = verify_paid_issue_candidate(cand(node))
    check("A CLAIMABLE", claim_of(node) == ClaimabilityStatus.CLAIMABLE)
    check("A VERIFIED", r.verification_status == VERIFICATION_VERIFIED)
    check("A payment verified", r.payment_verified is True)
    check("A reason cites latest signal", "2026-01-10" in r.claimability_reason)


def test_B_older_available_then_newer_claimed():
    node = issue_node(comments=[cmt("Available to work on", "2026-01-01T00:00:00Z"),
                                cmt("Already claimed", "2026-01-10T00:00:00Z")])
    r = verify_paid_issue_candidate(cand(node))
    check("B UNAVAILABLE", claim_of(node) == ClaimabilityStatus.UNAVAILABLE)
    check("B NONE", r.verification_status == VERIFICATION_NONE)
    check("B reason cites latest signal", "2026-01-10" in r.claimability_reason)


def test_C_same_timestamp_conflict():
    node = issue_node(comments=[cmt("Available to work on", "2026-01-01T00:00:00Z"),
                                cmt("Already claimed", "2026-01-01T00:00:00Z")])
    r = verify_paid_issue_candidate(cand(node))
    check("C CONFLICTED", claim_of(node) == ClaimabilityStatus.CONFLICTED)
    check("C SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED)
    check("C conflicts reported", "conflicting" in r.claimability_reason)


def test_D_closed_beats_newer_available():
    node = issue_node(state="CLOSED",
                      comments=[cmt("Available to work on", "2026-01-10T00:00:00Z")])
    check("D UNAVAILABLE", claim_of(node) == ClaimabilityStatus.UNAVAILABLE)
    check("D NONE", status_of(node) == VERIFICATION_NONE)


# ── E/F/G. source completeness ───────────────────────────────────────────────

def test_E_state_beyond_char_4000():
    body = ("padding line\n" * 400) + REWARD + "\nAvailable to work on"
    assert len(body) > 4000
    node = issue_node(body=body)
    c = cand(node)
    check("E full body retained", len(c.issue_body_full) == len(body))
    check("E display body truncated", len(c.body_content) <= 4000)
    check("E CLAIMABLE beyond 4000", claim_of(node) == ClaimabilityStatus.CLAIMABLE)


def test_F_unavailable_in_late_comment():
    comments = [cmt(f"comment {i}", f"2026-01-{i:02d}T00:00:00Z") for i in range(1, 25)]
    comments.append(cmt("Already claimed", "2026-02-01T00:00:00Z"))
    node = issue_node(comments=comments)
    check("F UNAVAILABLE", claim_of(node) == ClaimabilityStatus.UNAVAILABLE)
    check("F NONE", status_of(node) == VERIFICATION_NONE)


def test_G_current_body_available_wins():
    """Old unavailable comment is not in the retained window; body says available."""
    node = issue_node(body=REWARD + "\nAvailable to work on", comments=[])
    check("G CLAIMABLE", claim_of(node) == ClaimabilityStatus.CLAIMABLE)
    check("G VERIFIED", status_of(node) == VERIFICATION_VERIFIED)


# ── H/I. authority vs unauthorized commenters ────────────────────────────────

def test_H_random_claim_then_owner_available():
    node = issue_node(comments=[
        cmt("I am working on it", "2026-01-01T00:00:00Z", assoc="NONE", login="rando"),
        cmt("Available to work on", "2026-01-10T00:00:00Z")])
    check("H CLAIMABLE", claim_of(node) == ClaimabilityStatus.CLAIMABLE)


def test_I_random_claim_cannot_veto_owner():
    node = issue_node(comments=[
        cmt("Available to work on", "2026-01-01T00:00:00Z"),
        cmt("I am working on it", "2026-01-10T00:00:00Z", assoc="NONE", login="rando")])
    check("I CLAIMABLE", claim_of(node) == ClaimabilityStatus.CLAIMABLE)
    check("I VERIFIED", status_of(node) == VERIFICATION_VERIFIED)


# ── J/K/L. safe recall recovery ──────────────────────────────────────────────

def test_J_open_unassigned_payment_only():
    node = issue_node()
    check("J UNKNOWN", claim_of(node) == ClaimabilityStatus.UNKNOWN)
    check("J SUSPECTED", status_of(node) == VERIFICATION_SUSPECTED)


def test_K_single_bounty_label_not_enough():
    node = issue_node(labels=["bounty"])
    check("K not CLAIMABLE", claim_of(node) != ClaimabilityStatus.CLAIMABLE)
    check("K SUSPECTED", status_of(node) == VERIFICATION_SUSPECTED)


def test_L_two_independent_labels_recover():
    node = issue_node(labels=["bounty", "help wanted"])
    r = verify_paid_issue_candidate(cand(node))
    check("L CLAIMABLE", claim_of(node) == ClaimabilityStatus.CLAIMABLE)
    check("L VERIFIED", r.verification_status == VERIFICATION_VERIFIED)
    check("L reason documents rule",
          "unassigned" in r.claimability_reason and "bounty" in r.claimability_reason)


def test_L2_openness_label_without_bounty_label():
    node = issue_node(labels=["help wanted"])
    check("L2 not CLAIMABLE", claim_of(node) != ClaimabilityStatus.CLAIMABLE)


def test_L3_assigned_with_labels_still_conflicted():
    node = issue_node(labels=["bounty", "help wanted"], assignees=["alice"])
    check("L3 CONFLICTED", claim_of(node) == ClaimabilityStatus.CONFLICTED)


# ── M/N. context-local generic language ──────────────────────────────────────

def test_M_unrelated_not_available_ignored():
    node = issue_node(body=REWARD + "\nThis API is no longer available on Windows.")
    check("M not UNAVAILABLE", claim_of(node) != ClaimabilityStatus.UNAVAILABLE)
    check("M UNKNOWN", claim_of(node) == ClaimabilityStatus.UNKNOWN)


def test_N_bounty_no_longer_available_blocks():
    node = issue_node(body=REWARD + "\nThis bounty is no longer available.")
    check("N UNAVAILABLE", claim_of(node) == ClaimabilityStatus.UNAVAILABLE)
    check("N NONE", status_of(node) == VERIFICATION_NONE)


# ── O/P. structured state (markdown tolerant) ────────────────────────────────

def test_O_structured_available():
    node = issue_node(body=REWARD + "\n**Current work state:** `available`")
    check("O CLAIMABLE", claim_of(node) == ClaimabilityStatus.CLAIMABLE)


def test_P_structured_unavailable():
    node = issue_node(body=REWARD + "\n**Current work state:** `unavailable`")
    check("P UNAVAILABLE", claim_of(node) == ClaimabilityStatus.UNAVAILABLE)
    check("P NONE", status_of(node) == VERIFICATION_NONE)


def test_Q_variants_of_structured_parser():
    for text, expected in (
        ("Current work state: unavailable", ClaimabilityStatus.UNAVAILABLE),
        ("- **Current work state:** `unavailable`", ClaimabilityStatus.UNAVAILABLE),
        ("work_state = available", ClaimabilityStatus.CLAIMABLE),
        ("Work State — claimed", ClaimabilityStatus.UNAVAILABLE),
        ("**Current work state:** `available`", ClaimabilityStatus.CLAIMABLE),
    ):
        status, _ = parse_structured_claimability_state(text)
        check(f"Q {text[:34]!r}", status == expected)
    check("Q unrelated text -> None", parse_structured_claimability_state("hello world")[0] is None)


def test_R_assignees_resolved_by_later_authoritative_availability():
    node = issue_node(assignees=["alice"],
                      comments=[cmt("Still open to contributors", "2026-01-10T00:00:00Z")])
    check("R CLAIMABLE", claim_of(node) == ClaimabilityStatus.CLAIMABLE)


def test_S_assignees_alone_conflicted():
    node = issue_node(assignees=["alice"])
    check("S CONFLICTED", claim_of(node) == ClaimabilityStatus.CONFLICTED)


def test_T_signals_are_typed_and_authoritative():
    node = issue_node(comments=[cmt("Already claimed", "2026-01-10T00:00:00Z")])
    signals = extract_claimability_signals(cand(node))
    check("T one signal", len(signals) == 1)
    sig = signals[0]
    check("T typed signal", isinstance(sig, ClaimabilitySignal))
    check("T status", sig.status == ClaimabilityStatus.UNAVAILABLE)
    check("T authoritative", sig.is_authoritative is True)
    check("T timestamp retained", sig.timestamp == "2026-01-10T00:00:00Z")
    check("T claim retained", sig.extracted_claim == "Already claimed")


# ── P1-P5. production path ───────────────────────────────────────────────────

class FakeGitHub:
    def __init__(self, paid=None):
        self.paid = paid or []
        self.calls = {k: 0 for k in ("macro", "paid", "friendly", "security", "grant")}

    def search_macro_ecosystems(self, *a, **k):
        self.calls["macro"] += 1
        return []

    def search_paid_issues(self, *a, **k):
        self.calls["paid"] += 1
        return {"nodes": self.paid, "end_cursor": "c1", "has_next_page": False,
                "total_found": len(self.paid), "pages_fetched": 1}

    def search_friendly_repositories(self, *a, **k):
        self.calls["friendly"] += 1
        return {"nodes": [], "end_cursor": None, "has_next_page": False,
                "total_found": 0, "pages_fetched": 0}

    def search_security_repositories(self, *a, **k):
        self.calls["security"] += 1
        return {"nodes": [], "end_cursor": None, "has_next_page": False,
                "total_found": 0, "pages_fetched": 0}

    def search_grant_repositories(self, *a, **k):
        self.calls["grant"] += 1
        return {"nodes": [], "end_cursor": None, "has_next_page": False,
                "total_found": 0, "pages_fetched": 0}


class FakeAI:
    def __init__(self):
        self.calls = 0

    def analyze_batch(self, batch):
        self.calls += 1
        return [AIVerdict(ref_id=b.ref_id, target_url=b.repo_url,
                          verification_status=VERIFICATION_SUSPECTED,
                          requires_deep_review=True) for b in batch]


def scan(prefix, paid_nodes):
    tmp = tempfile.mkdtemp(prefix=f"gitscan_p7_{prefix}_")
    try:
        s = Scanner(make_config(output_dir=tmp, dry_run=False, min_qualified_repos=1))
        for ch in s.discovery_channels:
            ch.github_client = FakeGitHub(paid=paid_nodes)
        s.ai_orchestrator = FakeAI()
        res = s.run_scan()
        sink = json.loads((Path(tmp) / "target_repo.json").read_text(encoding="utf-8")) \
            if (Path(tmp) / "target_repo.json").exists() else []
        return s, res, sink
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_P1_latest_available_reaches_sink():
    node = issue_node(comments=[cmt("Already claimed", "2026-01-01T00:00:00Z"),
                                cmt("Available to work on", "2026-01-10T00:00:00Z")])
    s, res, sink = scan("P1", [node])
    check("P1 qualified", len(res.qualified) == 1)
    entry = res.qualified[0]
    outcome = entry.track_outcomes[TRACK_PAID_ISSUE]
    check("P1 claimability claimable", outcome.claimability_status == ClaimabilityStatus.CLAIMABLE)
    check("P1 sink claimability persisted",
          sink[0]["track_outcomes"][TRACK_PAID_ISSUE]["claimability_status"] == "claimable")
    check("P1 sink status VERIFIED", sink[0]["verification_status"] == VERIFICATION_VERIFIED)


def test_P2_latest_claimed_never_reaches_sink():
    node = issue_node(comments=[cmt("Available to work on", "2026-01-01T00:00:00Z"),
                                cmt("Already claimed", "2026-01-10T00:00:00Z")])
    s, res, sink = scan("P2", [node])
    check("P2 no qualified", len(res.qualified) == 0)
    check("P2 no sink record", sink == [])
    entry = s._canonical_entries["github:issue:I_NODE_7"]
    check("P2 outcome NONE", entry.track_outcomes[TRACK_PAID_ISSUE].verification_status == VERIFICATION_NONE)


def test_P3_body_beyond_4000_reaches_sink():
    body = ("padding\n" * 600) + REWARD + "\n**Current work state:** `available`"
    node = issue_node(body=body)
    s, res, sink = scan("P3", [node])
    check("P3 qualified", len(res.qualified) == 1)
    check("P3 one sink record", len(sink) == 1)


def test_P4_unknown_goes_suspected_and_funnel_counts():
    nodes = [
        issue_node(num=1, node_id="I_NODE_1",
                   comments=[cmt("Available to work on", "2026-01-10T00:00:00Z")]),
        issue_node(num=2, node_id="I_NODE_2"),
        issue_node(num=3, node_id="I_NODE_3", labels=["bounty", "help wanted"]),
        issue_node(num=4, node_id="I_NODE_4", body=REWARD + "\nThis bounty is no longer available."),
    ]
    s, res, sink = scan("P4", nodes)
    m = res.track_metrics[TRACK_PAID_ISSUE]
    # payment_verified is the funnel population (payment is independent of claimability)
    check("P4 funnel payment_verified", m["payment_verified"] == 4)
    check("P4 funnel claimable", m["claimable"] == 2)
    check("P4 funnel unavailable", m["unavailable"] == 1)
    check("P4 funnel unknown", m["unknown"] == 1)
    check("P4 funnel qualified", m["qualified"] == 2)
    check("P4 ratio claimable/payment", m["claimable_per_payment_verified"] == 0.5)
    check("P4 ratio qualified/payment", m["qualified_per_payment_verified"] == 0.5)
    check("P4 exactly two sink records", len(sink) == 2)
    check("P4 no unavailable in sink",
          all("no longer available" not in (e.get("reasoning") or "") for e in sink))


def test_P5_funnel_zero_payment_safe():
    node = issue_node(body="just a plain issue with no money at all")
    s, res, sink = scan("P5", [node])
    m = res.track_metrics[TRACK_PAID_ISSUE]
    check("P5 no division by zero", m["claimable_per_payment_verified"] == 0.0
          and m["qualified_per_payment_verified"] == 0.0)
    check("P5 nothing qualified", len(res.qualified) == 0)


if __name__ == "__main__":
    test_A_older_unavailable_then_newer_available()
    test_B_older_available_then_newer_claimed()
    test_C_same_timestamp_conflict()
    test_D_closed_beats_newer_available()
    test_E_state_beyond_char_4000()
    test_F_unavailable_in_late_comment()
    test_G_current_body_available_wins()
    test_H_random_claim_then_owner_available()
    test_I_random_claim_cannot_veto_owner()
    test_J_open_unassigned_payment_only()
    test_K_single_bounty_label_not_enough()
    test_L_two_independent_labels_recover()
    test_L2_openness_label_without_bounty_label()
    test_L3_assigned_with_labels_still_conflicted()
    test_M_unrelated_not_available_ignored()
    test_N_bounty_no_longer_available_blocks()
    test_O_structured_available()
    test_P_structured_unavailable()
    test_Q_variants_of_structured_parser()
    test_R_assignees_resolved_by_later_authoritative_availability()
    test_S_assignees_alone_conflicted()
    test_T_signals_are_typed_and_authoritative()
    test_P1_latest_available_reaches_sink()
    test_P2_latest_claimed_never_reaches_sink()
    test_P3_body_beyond_4000_reaches_sink()
    test_P4_unknown_goes_suspected_and_funnel_counts()
    test_P5_funnel_zero_payment_safe()
    print("ALL PHASE 7 CLAIMABILITY CURRENT-STATE TESTS PASSED")
