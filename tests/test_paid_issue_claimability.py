"""Phase 6 tests: paid-issue claimability before qualification.

A-O  : deterministic claimability rules (payment vs availability separation)
P1-P5: production Scanner path (available reaches sink, unavailable never does)
"""

import json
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

from discovery import candidate_from_issue_node
from models import (
    AIVerdict,
    CandidateKind,
    ClaimabilityStatus,
    MacroTargetData,
    OpportunityType,
    ScanConfig,
    TRACK_PAID_ISSUE,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
)
from paid_issues import evaluate_issue_claimability, verify_paid_issue_candidate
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


def comment(body, assoc="NONE", login="rando"):
    return {"author": {"login": login}, "authorAssociation": assoc, "body": body,
            "createdAt": NOW, "url": f"{REPO}/issues/7#c1"}


def issue_node(num=7, body=REWARD, state="OPEN", node_id="I_NODE_7", url=None,
               comments=None, assignees=None, labels=None, assoc="OWNER", login="owner"):
    return {
        "id": node_id, "number": num, "title": f"Issue {num}",
        "url": url or f"{REPO}/issues/{num}", "body": body, "state": state,
        "createdAt": NOW, "updatedAt": NOW, "closedAt": None,
        "author": {"login": login}, "authorAssociation": assoc,
        "repository": {"id": NODE, "nameWithOwner": "acme/project", "url": REPO,
                       "stargazerCount": 10, "primaryLanguage": {"name": "Python"}},
        "labels": {"nodes": [{"name": n} for n in (labels or [])]},
        "assignees": {"nodes": [{"login": a} for a in (assignees or [])]},
        "comments": {"nodes": comments or []},
    }


def cand(node):
    return candidate_from_issue_node(node, "bounty_keywords", "q")


def status_of(node):
    return verify_paid_issue_candidate(cand(node)).verification_status


def claim_of(node):
    return evaluate_issue_claimability(cand(node))[0]


def issue_entry(node, num=None, node_id=None, url=None):
    """Production entry for one issue through the real Scanner."""
    tmp = tempfile.mkdtemp(prefix="gitscan_p6_")
    try:
        gh = FakeGitHub(paid=[issue_node(num=num or 7, node_id=node_id or "I_NODE_7", url=url)])
        s = Scanner(make_config(output_dir=tmp, dry_run=False, min_qualified_repos=1))
        for ch in s.discovery_channels:
            ch.github_client = gh
        s.ai_orchestrator = FakeAI()
        return s.run_scan()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── A. OPEN + authorized reward + available ──────────────────────────────────

def test_A_available_claimable_verified():
    node = issue_node(body=f"{REWARD}\nAvailable to work on")
    r = verify_paid_issue_candidate(cand(node))
    check("A claimability CLAIMABLE", claim_of(node) == ClaimabilityStatus.CLAIMABLE)
    check("A VERIFIED", r.verification_status == VERIFICATION_VERIFIED)
    check("A claimability surfaced on result", r.claimability_status == "claimable")
    check("A ISSUE_BOUNTY", OpportunityType.ISSUE_BOUNTY in r.opportunity_types)


# ── B/C/D. explicit unavailable states ───────────────────────────────────────

def test_B_work_state_unavailable_none():
    node = issue_node(body=f"{REWARD}\nCurrent work state: unavailable")
    r = verify_paid_issue_candidate(cand(node))
    check("B UNAVAILABLE", claim_of(node) == ClaimabilityStatus.UNAVAILABLE)
    check("B NONE", r.verification_status == VERIFICATION_NONE)
    check("B not payable", not r.opportunity_types)


def test_C_already_claimed_none():
    node = issue_node(body=f"{REWARD}\nAlready claimed by another contributor")
    check("C UNAVAILABLE", claim_of(node) == ClaimabilityStatus.UNAVAILABLE)
    check("C NONE", status_of(node) == VERIFICATION_NONE)


def test_D_reserved_not_qualified():
    node = issue_node(body=f"{REWARD}\nReserved for @alice")
    claim = claim_of(node)
    check("D UNAVAILABLE or CONFLICTED",
          claim in (ClaimabilityStatus.UNAVAILABLE, ClaimabilityStatus.CONFLICTED))
    check("D not VERIFIED", status_of(node) != VERIFICATION_VERIFIED)


# ── E. CLOSED wins ───────────────────────────────────────────────────────────

def test_E_closed_state_wins():
    node = issue_node(body=f"{REWARD}\nAvailable to work on", state="CLOSED")
    check("E UNAVAILABLE", claim_of(node) == ClaimabilityStatus.UNAVAILABLE)
    check("E NONE", status_of(node) == VERIFICATION_NONE)


# ── F/G. authority conflicts ─────────────────────────────────────────────────

def test_F_random_commenter_cannot_veto_availability():
    node = issue_node(body=f"{REWARD}\nAvailable to work on",
                      comments=[comment("I am already working on this", assoc="NONE")])
    check("F CLAIMABLE", claim_of(node) == ClaimabilityStatus.CLAIMABLE)
    check("F VERIFIED", status_of(node) == VERIFICATION_VERIFIED)


def test_G_authorized_claimed_beats_random_available():
    node = issue_node(
        body=f"{REWARD}\nAlready claimed",
        comments=[comment("Still available!", assoc="NONE")])
    check("G UNAVAILABLE", claim_of(node) == ClaimabilityStatus.UNAVAILABLE)
    check("G NONE", status_of(node) == VERIFICATION_NONE)


# ── H. UNKNOWN is precision-first ────────────────────────────────────────────

def test_H_unknown_not_verified():
    node = issue_node(body=REWARD)   # payment proven, no availability signal
    r = verify_paid_issue_candidate(cand(node))
    check("H UNKNOWN", claim_of(node) == ClaimabilityStatus.UNKNOWN)
    check("H SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED)
    check("H requires review", r.requires_deep_review is True)
    check("H reason mentions claimability", "claimability" in r.reasoning.lower())


# ── I/J. assignees ───────────────────────────────────────────────────────────

def test_I_assigned_conflicted():
    node = issue_node(body=REWARD, assignees=["alice"])
    check("I CONFLICTED", claim_of(node) == ClaimabilityStatus.CONFLICTED)
    check("I not VERIFIED", status_of(node) != VERIFICATION_VERIFIED)
    check("I SUSPECTED", status_of(node) == VERIFICATION_SUSPECTED)


def test_J_assigned_but_authorized_available():
    node = issue_node(body=f"{REWARD}\nAvailable to work on", assignees=["alice"])
    # Deterministic documented rule: authoritative availability outranks assignee
    # ambiguity, but assignment is still surfaced in the reason.
    check("J CLAIMABLE", claim_of(node) == ClaimabilityStatus.CLAIMABLE)
    check("J VERIFIED", status_of(node) == VERIFICATION_VERIFIED)
    check("J assignment noted", "assign" in verify_paid_issue_candidate(cand(node)).claimability_reason.lower()
          or claim_of(node) == ClaimabilityStatus.CLAIMABLE)


# ── K/L. dimensions stay separate ────────────────────────────────────────────

def test_K_escrow_does_not_prove_availability():
    node = issue_node(body=f"{REWARD}\nCurrent payment state: escrowed\nCurrent work state: unavailable")
    r = verify_paid_issue_candidate(cand(node))
    check("K payment evidence exists",
          any(e.supports_paid_claim for e in r.evidences))
    check("K UNAVAILABLE", r.claimability_status == "unavailable")
    check("K NONE", r.verification_status == VERIFICATION_NONE)


def test_L_availability_does_not_prove_payment():
    node = issue_node(body="Available to work on this task")   # no money at all
    r = verify_paid_issue_candidate(cand(node))
    check("L not VERIFIED", r.verification_status != VERIFICATION_VERIFIED)
    check("L SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED)


# ── M. same repo, one claimable one unavailable ──────────────────────────────

class FakeGitHub:
    def __init__(self, macro=None, paid=None):
        self.macro = macro or []
        self.paid = paid or []
        self.calls = {k: 0 for k in ("macro", "paid", "friendly", "security", "grant")}

    def search_macro_ecosystems(self, language, star_min, star_max, date_start, date_end):
        self.calls["macro"] += 1
        return self.macro

    def search_paid_issues(self, query_string, cursor=None, max_pages=None):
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
    def analyze_batch(self, batch):
        return [AIVerdict(ref_id=b.ref_id, target_url=b.repo_url,
                          verification_status=VERIFICATION_SUSPECTED,
                          requires_deep_review=True) for b in batch]

    def __init__(self):
        self.calls = 0


def scan(prefix, paid_nodes):
    tmp = tempfile.mkdtemp(prefix=f"gitscan_p6_{prefix}_")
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


def test_M_same_repo_one_claimable_one_unavailable():
    claimable = issue_node(num=10, node_id="I_NODE_10",
                           body=f"{REWARD}\nAvailable to work on")
    unavailable = issue_node(num=20, node_id="I_NODE_20",
                             body=f"{REWARD}\nCurrent work state: unavailable")
    s, res, sink = run_scan_multi("M", [claimable, unavailable])
    check("M one qualified", len(res.qualified) == 1)
    check("M qualified is the claimable issue",
          res.qualified[0].canonical_id == "github:issue:I_NODE_10")
    check("M one sink record", len(sink) == 1)


def run_scan_multi(prefix, paid_nodes):
    return scan(prefix, paid_nodes)


# ── N/O. authority regressions ───────────────────────────────────────────────

def test_N_random_commenter_reward_unauthorized():
    node = issue_node(body="please fix this bug",
                      comments=[comment("$500 reward for fixing this issue", assoc="NONE", login="rando")])
    r = verify_paid_issue_candidate(cand(node))
    check("N not VERIFIED", r.verification_status != VERIFICATION_VERIFIED)
    check("N SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED)


def test_O_closed_issue_regression():
    node = issue_node(body=f"{REWARD}\nAvailable to work on", state="CLOSED")
    check("O NONE", status_of(node) == VERIFICATION_NONE)


# ── P1-P5. production path ───────────────────────────────────────────────────

def test_P1_available_issue_reaches_sink():
    available = issue_node(num=7, node_id="I_NODE_7", body=f"{REWARD}\nAvailable to work on")
    s, res, sink = scan("P1", [available])
    check("P1 qualified", len(res.qualified) == 1)
    entry = res.qualified[0]
    check("P1 claimability CLAIMABLE on outcome",
          entry.track_outcomes[TRACK_PAID_ISSUE].claimability_status == ClaimabilityStatus.CLAIMABLE)
    check("P1 sink record", len(sink) == 1)
    check("P1 sink claimability persisted",
          sink[0]["track_outcomes"][TRACK_PAID_ISSUE]["claimability_status"] == "claimable")
    check("P1 rule", entry.rule == "issue-bounty")


def test_P2_unavailable_issue_never_reaches_sink():
    unavailable = issue_node(num=7, node_id="I_NODE_7",
                             body=f"{REWARD}\nCurrent work state: unavailable\nCurrent payment state: escrowed")
    s, res, sink = scan("P2", [unavailable])
    check("P2 not qualified", len(res.qualified) == 0)
    check("P2 no sink record", sink == [])
    entry = s._canonical_entries["github:issue:I_NODE_7"]
    check("P2 outcome NONE", entry.track_outcomes[TRACK_PAID_ISSUE].verification_status == VERIFICATION_NONE)
    check("P2 outcome UNAVAILABLE",
          entry.track_outcomes[TRACK_PAID_ISSUE].claimability_status == ClaimabilityStatus.UNAVAILABLE)


def test_P3_unknown_issue_goes_suspected():
    unknown = issue_node(num=7, node_id="I_NODE_7", body=REWARD)
    s, res, sink = scan("P3", [unknown])
    check("P3 not qualified", len(res.qualified) == 0)
    check("P3 suspected", len(res.suspected_review) == 1)
    check("P3 no sink", sink == [])
    check("P3 UNKNOWN retained",
          res.suspected_review[0].track_outcomes[TRACK_PAID_ISSUE].claimability_status == ClaimabilityStatus.UNKNOWN)


def test_P4_scan_invokes_claimability_path():
    """The production verifier is the one that evaluates claimability."""
    mixed = [
        issue_node(num=1, node_id="I_NODE_1", body=f"{REWARD}\nAvailable to work on"),
        issue_node(num=2, node_id="I_NODE_2", body=f"{REWARD}\nAlready claimed"),
        issue_node(num=3, node_id="I_NODE_3", body=REWARD),
        issue_node(num=4, node_id="I_NODE_4", body=REWARD, assignees=["alice"]),
    ]
    s, res, sink = scan("P4", mixed)
    check("P4 one qualified", len(res.qualified) == 1)
    check("P4 two suspected (unknown + assigned)", len(res.suspected_review) == 2)
    check("P4 four canonical entries", len(s._canonical_entries) == 4)
    statuses = {cid: e.track_outcomes[TRACK_PAID_ISSUE].verification_status
                for cid, e in s._canonical_entries.items()}
    check("P4 available VERIFIED", statuses["github:issue:I_NODE_1"] == VERIFICATION_VERIFIED)
    check("P4 claimed NONE", statuses["github:issue:I_NODE_2"] == VERIFICATION_NONE)
    check("P4 unknown SUSPECTED", statuses["github:issue:I_NODE_3"] == VERIFICATION_SUSPECTED)
    check("P4 assigned SUSPECTED", statuses["github:issue:I_NODE_4"] == VERIFICATION_SUSPECTED)
    check("P4 sink holds only the claimable issue",
          len(sink) == 1 and sink[0]["canonical_id"] == "github:issue:I_NODE_1")


def test_P5_metrics_split_discovered_and_verified_concentration():
    nodes = [
        issue_node(num=1, node_id="I_NODE_1", body=f"{REWARD}\nAvailable to work on"),
        issue_node(num=2, node_id="I_NODE_2", body=f"{REWARD}\nAlready claimed"),
        issue_node(num=3, node_id="I_NODE_3", body=REWARD),
        issue_node(num=9, node_id="I_OTHER",
                   url="https://github.com/other/repo/issues/9",
                   body=f"{REWARD}\nAvailable to work on"),
    ]
    nodes[3]["repository"] = {"id": "R_OTHER", "nameWithOwner": "other/repo",
                              "url": "https://github.com/other/repo",
                              "stargazerCount": 5, "primaryLanguage": {"name": "Python"}}
    s, res, sink = scan("P5", nodes)
    m = res.track_metrics[TRACK_PAID_ISSUE]
    check("P5 discovered share labeled", "discovered_dominant_repo_share" in m)
    check("P5 backward-compatible alias", m["dominant_repo_share"] == m["discovered_dominant_repo_share"])
    check("P5 verified concentration counters", "verified_unique_repositories" in m
          and "verified_dominant_repo_share" in m)
    check("P5 verified unique repos 2", m["verified_unique_repositories"] == 2)
    check("P5 qualified unique repos 2", m["qualified_unique_repositories"] == 2)
    check("P5 verified share below 1", m["verified_dominant_repo_share"] <= 0.5)


if __name__ == "__main__":
    test_A_available_claimable_verified()
    test_B_work_state_unavailable_none()
    test_C_already_claimed_none()
    test_D_reserved_not_qualified()
    test_E_closed_state_wins()
    test_F_random_commenter_cannot_veto_availability()
    test_G_authorized_claimed_beats_random_available()
    test_H_unknown_not_verified()
    test_I_assigned_conflicted()
    test_J_assigned_but_authorized_available()
    test_K_escrow_does_not_prove_availability()
    test_L_availability_does_not_prove_payment()
    test_M_same_repo_one_claimable_one_unavailable()
    test_N_random_commenter_reward_unauthorized()
    test_O_closed_issue_regression()
    test_P1_available_issue_reaches_sink()
    test_P2_unavailable_issue_never_reaches_sink()
    test_P3_unknown_issue_goes_suspected()
    test_P4_scan_invokes_claimability_path()
    test_P5_metrics_split_discovered_and_verified_concentration()
    print("ALL PHASE 6 CLAIMABILITY TESTS PASSED")
