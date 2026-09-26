"""Phase 3B.2 tests: sink identity per target + restart-safe paid-issue scheduling.

Sections:
  A-E   : sink data-loss regressions (multiple issues per repo, rescan, legacy)
  ID    : identity rules (repo / issue / fallbacks / TargetEntry carries canonical_id)
  SIG   : authority-aware active-bounty signal + honest repo_fund_status
  FAIR  : fairness across repeated NEW channel/Scanner instances (no RAM pointer)
  RESUME: incomplete cursor resumes after a full process restart (file round-trip)
"""

import json
import shutil
import sys
import tempfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


# Add repository root to sys.path for direct script and pytest execution
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from discovery import (
    DiscoveryContext,
    DiscoveryCoverageState,
    DiscoveryQueryProgress,
    PaidIssueDiscoveryChannel,
    build_paid_issue_queries,
    candidate_from_issue_node,
)
from models import (
    Candidate,
    CandidateKind,
    ScanConfig,
    TargetEntry,
    target_entry_identity,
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


REPO = "https://github.com/o/r"


def issue_entry(num, note=""):
    return TargetEntry(
        entry_type="issue",
        repo_url=REPO,
        target=f"{REPO}/issues/{num}",
        canonical_id=f"github:issue:I_NODE_{num}",
        issue_info={"number": num, "title": f"Issue {num}", "body": "b", "state": "OPEN"},
        reasoning=note or f"issue {num}",
    )


def repo_entry(name="o/r", node="R_NODE_1"):
    return TargetEntry(
        entry_type="repo", repo_url="https://github.com/o/r",
        canonical_id=f"github:repo:{node}", reasoning=f"repo {name}",
    )


def read_sink(tmp) -> list:
    return json.loads((Path(tmp) / "target_repo.json").read_text(encoding="utf-8"))


def write_sink(tmp, scanner, entries):
    scanner._target_results = list(entries)
    scanner._safe_write_sink()
    return read_sink(tmp)


# ── A. three paid issues from one repo persist separately ─────────────────────

def test_A_three_issues_same_repo():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b2_A_")
    try:
        s = Scanner(make_config(output_dir=tmp))
        out = write_sink(tmp, s, [issue_entry(1), issue_entry(2), issue_entry(3)])
        check("A three issue entries", len(out) == 3)
        check("A distinct targets", len({e["target"] for e in out}) == 3)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── B. repo + three issues from same repo → 4 entries ─────────────────────────

def test_B_repo_plus_three_issues():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b2_B_")
    try:
        s = Scanner(make_config(output_dir=tmp))
        out = write_sink(tmp, s, [repo_entry(), issue_entry(1), issue_entry(2), issue_entry(3)])
        check("B four entries", len(out) == 4)
        types = sorted(e["entry_type"] for e in out)
        check("B one repo + three issues", types == ["issue", "issue", "issue", "repo"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── C. rescan issue #2 updates only issue #2 ──────────────────────────────────

def test_C_rescan_updates_only_same_canonical():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b2_C_")
    try:
        s = Scanner(make_config(output_dir=tmp))
        write_sink(tmp, s, [repo_entry(), issue_entry(1), issue_entry(2), issue_entry(3)])

        s2 = Scanner(make_config(output_dir=tmp))
        out = write_sink(tmp, s2, [issue_entry(2, note="RESCANNED")])

        check("C count stable", len(out) == 4)
        by_target = {e["target"]: e for e in out}
        check("C issue2 updated", by_target[f"{REPO}/issues/2"]["reasoning"] == "RESCANNED")
        check("C issue1 untouched", by_target[f"{REPO}/issues/1"]["reasoning"] == "issue 1")
        check("C issue3 untouched", by_target[f"{REPO}/issues/3"]["reasoning"] == "issue 3")
        check("C repo untouched", by_target[REPO]["reasoning"] == "repo o/r")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── D. legacy issue records (no canonical_id) remain distinct ─────────────────

def test_D_legacy_issue_records_distinct():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b2_D_")
    try:
        legacy = [
            {"entry_type": "repo", "repo_url": REPO, "target": REPO},
            {"entry_type": "issue", "repo_url": REPO, "target": f"{REPO}/issues/10"},
            {"entry_type": "issue", "repo_url": REPO, "target": f"{REPO}/issues/20"},
        ]
        (Path(tmp) / "target_repo.json").write_text(json.dumps(legacy), encoding="utf-8")

        s = Scanner(make_config(output_dir=tmp))
        out = write_sink(tmp, s, [issue_entry(20, note="RESCANNED")])

        check("D legacy preserved", len(out) == 3)
        by_target = {e["target"]: e for e in out}
        check("D legacy issue 10 intact", by_target[f"{REPO}/issues/10"]["entry_type"] == "issue")
        check("D issue 20 updated in place", by_target[f"{REPO}/issues/20"]["reasoning"] == "RESCANNED")
        check("D legacy repo intact", by_target[REPO]["entry_type"] == "repo")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── E. different repos stay distinct ──────────────────────────────────────────

def test_E_two_repos_distinct():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b2_E_")
    try:
        s = Scanner(make_config(output_dir=tmp))
        other = TargetEntry(entry_type="repo", repo_url="https://github.com/x/y",
                            canonical_id="github:repo:R_NODE_2")
        out = write_sink(tmp, s, [repo_entry(), other])
        check("E two repos", len(out) == 2)
        check("E targets distinct", len({e["repo_url"] for e in out}) == 2)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── identity rules ────────────────────────────────────────────────────────────

def test_identity_rules():
    check("id canonical wins", target_entry_identity(issue_entry(1)) == "github:issue:I_NODE_1")
    check("id repo canonical", target_entry_identity(repo_entry()) == "github:repo:R_NODE_1")
    check("id legacy issue -> target",
          target_entry_identity({"entry_type": "issue", "repo_url": REPO, "target": f"{REPO}/issues/9"}) == f"{REPO}/issues/9")
    check("id legacy repo -> repo_url",
          target_entry_identity({"entry_type": "repo", "repo_url": REPO}) == REPO)
    check("id empty -> empty", target_entry_identity({"entry_type": "repo"}) == "")
    check("id same canonical despite different repo_url",
          target_entry_identity(issue_entry(1)) == target_entry_identity(
              {"canonical_id": "github:issue:I_NODE_1", "entry_type": "issue", "target": "x"}))


def test_entries_carry_canonical_id_from_factories():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b2_ID_")
    try:
        s = Scanner(make_config(output_dir=tmp))
        node = {
            "id": "I_NODE_77", "number": 77, "title": "t", "url": f"{REPO}/issues/77",
            "body": "$500 reward for fixing this issue", "state": "OPEN",
            "createdAt": "2026-09-20T00:00:00Z", "updatedAt": "2026-09-21T00:00:00Z",
            "closedAt": None, "author": {"login": "owner"}, "authorAssociation": "OWNER",
            "repository": {"id": "R_NODE_1", "nameWithOwner": "o/r", "url": REPO,
                           "stargazerCount": 5, "primaryLanguage": {"name": "Python"}},
            "labels": {"nodes": []}, "comments": {"nodes": []},
        }
        cand = candidate_from_issue_node(node, "bounty_keywords", "q")
        entry = s._create_issue_target_entry(cand)
        check("id issue factory canonical_id", entry.canonical_id == "github:issue:I_NODE_77")
        check("id issue factory target", entry.target == f"{REPO}/issues/77")

        from models import MacroTargetData
        macro = MacroTargetData(repo_url=REPO, repo_name_with_owner="o/r", repo_node_id="R_NODE_1")
        from models import AIVerdict
        repo_t = s._create_target_entry(macro, AIVerdict(target_url=REPO))
        check("id repo factory canonical_id", repo_t.canonical_id == "github:repo:R_NODE_1")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── signals ───────────────────────────────────────────────────────────────────

def _issue_node(body, assoc="OWNER", login="owner", comments=None):
    return {
        "id": "I_SIG", "number": 1, "title": "t", "url": f"{REPO}/issues/1",
        "body": body, "state": "OPEN",
        "createdAt": "2026-09-20T00:00:00Z", "updatedAt": "2026-09-21T00:00:00Z",
        "closedAt": None, "author": {"login": login}, "authorAssociation": assoc,
        "repository": {"id": "R_NODE_1", "nameWithOwner": "o/r", "url": REPO,
                       "stargazerCount": 5, "primaryLanguage": {"name": "Python"}},
        "labels": {"nodes": []}, "comments": {"nodes": comments or []},
    }


def test_active_bounty_signal_is_authority_aware():
    owner = candidate_from_issue_node(_issue_node("$500 reward for fixing this issue", "OWNER", "owner"), "f", "q")
    check("sig OWNER active bounty", owner.signals.has_active_issue_bounty is True)

    comment = {"author": {"login": "rando"}, "authorAssociation": "NONE",
               "body": "$500 reward for fixing this issue", "createdAt": "2026-09-21T00:00:00Z",
               "url": f"{REPO}/issues/1#c1"}
    random_user = candidate_from_issue_node(
        _issue_node("please fix this", "NONE", "random-user", comments=[comment]), "f", "q")
    check("sig random user NOT active bounty", random_user.signals.has_active_issue_bounty is False)


def test_issue_repo_fund_status_not_falsely_funded():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b2_FUND_")
    try:
        s = Scanner(make_config(output_dir=tmp))
        cand = candidate_from_issue_node(_issue_node("$500 reward for fixing this issue"), "f", "q")
        entry = s._create_issue_target_entry(cand)
        check("fund issue not marked Funded", entry.repo_fund_status == "unknown")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── fairness across process restarts ──────────────────────────────────────────

class FakeIssueClient:
    def __init__(self, has_next=True):
        self.has_next = has_next
        self.calls = []

    def search_paid_issues(self, query_string, cursor=None, max_pages=None):
        self.calls.append({"query": query_string, "cursor": cursor})
        return {"nodes": [], "end_cursor": f"cur:{query_string[:24]}",
                "has_next_page": self.has_next, "total_found": 1, "pages_fetched": 1}


def ctx(date_start="2026-01-01"):
    return DiscoveryContext(channel_name="paid_issue", query_family="paid_issue_search",
                            language="python", date_start=date_start, date_end="2026-09-22")


# Phase 9: derived variant total (the actionable_paid family added variants).
ALL_VARIANTS = len(build_paid_issue_queries(date_start="2026-01-01"))


def test_fairness_survives_process_restart():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b2_FAIR_")
    try:
        cov_path = Path(tmp) / ".discovery_coverage.json"
        all_variants = {v for _, v, _ in build_paid_issue_queries(date_start="2026-01-01")}
        reached, per_cycle = [], []

        # Phase 9: cycle count is derived so every variant is reachable after the
        # actionable_paid family added variants (3-variant cap per cycle).
        for _ in range(-(-len(all_variants) // 3)):
            # brand new instances every cycle - no shared RAM state
            cov = DiscoveryCoverageState.load_from_file(cov_path)
            ch = PaidIssueDiscoveryChannel(FakeIssueClient(), max_queries_per_run=3)
            ch.attach_coverage(cov)
            b = ch.discover(ctx())
            cycle = [p.query_variant for p in b.query_progress]
            per_cycle.append(cycle)
            reached += cycle
            for p in b.query_progress:
                cov.record_query_progress("paid_issue", p, date_end="2026-09-22")
            cov.save_to_file(cov_path)
            del ch, cov

        check("fair cap respected per cycle", all(len(c) == 3 for c in per_cycle))
        check("fair all variants reached", set(reached) == all_variants)
        check("fair no early monopoly",
              max(reached.count(v) for v in all_variants) <= 2)
        check("fair first cycle was only a subset", len(set(per_cycle[0])) == 3)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_incomplete_cursor_resumes_across_process_restart():
    tmp = tempfile.mkdtemp(prefix="gitscan_3b2_RESUME_")
    try:
        cov_path = Path(tmp) / ".discovery_coverage.json"

        # cycle 1: scan everything to completion (has_next_page=False)
        cov = DiscoveryCoverageState()
        ch = PaidIssueDiscoveryChannel(FakeIssueClient(has_next=False),
                                       max_queries_per_run=ALL_VARIANTS)
        ch.attach_coverage(cov)
        b = ch.discover(ctx())
        for p in b.query_progress:
            cov.record_query_progress("paid_issue", p, date_end="2026-09-22")

        # mark one variant incomplete with a saved cursor
        target = b.query_progress[1]
        cov.record_query_progress("paid_issue", DiscoveryQueryProgress(
            query_family=target.query_family, query_variant=target.query_variant,
            query=target.query, end_cursor="C1", has_next_page=True, total_found=1,
            language=None, date_start=target.date_start,
        ), date_end="2026-09-22")
        cov.save_to_file(cov_path)
        del ch, cov

        # "process restart": brand new coverage object + brand new channel
        cov2 = DiscoveryCoverageState.load_from_file(cov_path)
        client2 = FakeIssueClient(has_next=True)
        ch2 = PaidIssueDiscoveryChannel(client2, max_queries_per_run=1)
        ch2.attach_coverage(cov2)
        ch2.discover(ctx())

        check("resume scheduled the incomplete variant", client2.calls[0]["query"] == target.query)
        check("resume sent saved cursor C1", client2.calls[0]["cursor"] == "C1")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_A_three_issues_same_repo()
    test_B_repo_plus_three_issues()
    test_C_rescan_updates_only_same_canonical()
    test_D_legacy_issue_records_distinct()
    test_E_two_repos_distinct()
    test_identity_rules()
    test_entries_carry_canonical_id_from_factories()
    test_active_bounty_signal_is_authority_aware()
    test_issue_repo_fund_status_not_falsely_funded()
    test_fairness_survives_process_restart()
    test_incomplete_cursor_resumes_across_process_restart()
    print("ALL PHASE 3B.2 PERSISTENCE TESTS PASSED")
