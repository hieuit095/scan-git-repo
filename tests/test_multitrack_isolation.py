"""Phase 3C.1 tests: multi-track isolation & canonical outcome aggregation.

A-L: adversarial multi-track semantics (scope isolation, order independence,
per-track history/prefilter, unique qualification).
M-O: backward compatibility + paid-issue regression.
All production-path tests drive the real Scanner (planner -> history -> prefilter
-> route -> TrackOutcome -> aggregate -> ScanResult -> sink).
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
    FRIENDLY_TRACK,
    FriendlyRepositoryDiscoveryChannel,
    MacroRepositoryDiscoveryChannel,
    PaidIssueDiscoveryChannel,
    build_friendly_repo_queries,
    build_paid_issue_queries,
    candidate_from_issue_node,
    candidate_from_repo_node,
)
from friendly_repos import verify_friendly_repository
from models import (
    AIVerdict,
    ActivityMetrics,
    Candidate,
    CandidateKind,
    Evidence,
    EvidenceScope,
    EvidenceStrength,
    EvidenceType,
    MacroTargetData,
    OpportunitySignals,
    OpportunityType,
    ScanConfig,
    TargetEntry,
    TrackOutcome,
    VerificationResult,
    aggregate_track_outcomes,
    merge_track_outcome_maps,
    target_entry_identity,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
)
from scanner import Scanner, TrackPlanItem, _merge_sink_records


def make_config(**kwargs) -> ScanConfig:
    d = {"github_tokens": ["dummy"], "target_languages": ["python"],
         "star_range_min": 10, "star_range_max": 1000, "dry_run": True}
    d.update(kwargs)
    return ScanConfig(**d)


def check(name, cond):
    assert cond, f"FAILED: {name}"
    print(f"  ok: {name}")


REPO = "https://github.com/welcoming/project"
NODE = "R_WELCOME"
NOW = datetime.now(timezone.utc).isoformat()


# ── fixtures ──────────────────────────────────────────────────────────────────

def repo_node(node_id=NODE, url=REPO, readme="# Project\nA welcoming project.",
              contributing="", coc="", archived=False, updated_at=NOW,
              merged_prs=40, closed_prs=10):
    return {
        "id": node_id, "url": url, "nameWithOwner": url.replace("https://github.com/", ""),
        "description": "A welcoming project", "stargazerCount": 120, "forkCount": 30,
        "updatedAt": updated_at, "isArchived": archived, "isDisabled": False,
        "primaryLanguage": {"name": "Python"},
        "mergedPRs": {"totalCount": merged_prs}, "closed_prs": {"totalCount": closed_prs},
        "readme_md": {"text": readme},
        "contributing": {"text": contributing},
        "code_of_conduct": {"text": coc},
        "governance": {"text": ""},
    }


WELCOME_README = "# Project\nWe welcome external contributions from everyone."
CONTRIB = "Contribution guidelines for new contributors."


class FakeFriendlyClient:
    def __init__(self, nodes=None):
        self.nodes = nodes or []
        self.calls = []

    def search_friendly_repositories(self, query_string, cursor=None, max_pages=None):
        self.calls.append({"query": query_string, "cursor": cursor})
        return {"nodes": self.nodes, "end_cursor": "c1", "has_next_page": False,
                "total_found": len(self.nodes), "pages_fetched": 1}


class FakeMacroClient:
    def __init__(self, targets=None):
        self.targets = targets or []
        self.calls = 0

    def search_macro_ecosystems(self, language, star_min, star_max, date_start, date_end):
        self.calls += 1
        return self.targets


class FakePaidClient:
    def __init__(self, nodes=None):
        self.nodes = nodes or []
        self.calls = 0

    def search_paid_issues(self, query_string, cursor=None, max_pages=None):
        self.calls += 1
        return {"nodes": self.nodes, "end_cursor": "p1", "has_next_page": False,
                "total_found": len(self.nodes), "pages_fetched": 1}


class FakeAI:
    """Returns a fixed verdict and counts invocations."""

    def __init__(self, status=VERIFICATION_VERIFIED, legitimacy=9, confirmed_paid=True,
                 opp_types=None):
        self.status = status
        self.legitimacy = legitimacy
        self.confirmed_paid = confirmed_paid
        self.opp_types = opp_types if opp_types is not None else [OpportunityType.CONTRIBUTOR_BOUNTY]
        self.calls = 0

    def analyze_batch(self, batch):
        self.calls += 1
        return [AIVerdict(
            ref_id=b.ref_id, target_url=b.repo_url, verification_status=self.status,
            legitimacy_score=self.legitimacy, is_confirmed_paid=self.confirmed_paid,
            opportunity_types=list(self.opp_types),
            reasoning="fake verdict", requires_deep_review=self.status == VERIFICATION_SUSPECTED,
        ) for b in batch]


def macro_target(node_id=NODE, url=REPO, merged_prs=200, closed_prs=30,
                 bounty_policy="Contributors receive $500 cash per merged PR."):
    return MacroTargetData(
        repo_url=url, repo_name_with_owner=url.replace("https://github.com/", ""),
        repo_node_id=node_id, description="A welcoming project",
        readme="A welcoming project.", stars=120, merged_prs=merged_prs,
        closed_prs=closed_prs, updated_at=NOW,
        has_bounty_md=bool(bounty_policy), bounty_policy=bounty_policy or "",
    )


def build_scanner(tmp, macro=None, friendly=None, paid=None, ai=None, **cfg):
    cfg.setdefault("min_qualified_repos", 1)
    cfg.setdefault("dry_run", False)
    s = Scanner(make_config(output_dir=tmp, **cfg))
    channels = []
    if macro is not None:
        channels.append(MacroRepositoryDiscoveryChannel(macro))
    if paid is not None:
        channels.append(PaidIssueDiscoveryChannel(paid, max_queries_per_run=1))
    if friendly is not None:
        channels.append(FriendlyRepositoryDiscoveryChannel(
            friendly, max_queries_per_run=len(build_friendly_repo_queries())))
    s.discovery_channels = channels
    s.ai_orchestrator = ai if ai is not None else FakeAI()
    return s


def read_sink(tmp):
    p = Path(tmp) / "target_repo.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def outcomes_of(entry) -> dict:
    return entry.track_outcomes


def run(tmp_prefix, **kwargs):
    tmp = tempfile.mkdtemp(prefix=f"gitscan_3c1_{tmp_prefix}_")
    try:
        s = build_scanner(tmp, **kwargs)
        res = s.run_scan()
        return s, res, read_sink(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── A. friendly welcome + discontinued BOUNTY.md ──────────────────────────────

def canonical_entry(s, node=NODE):
    """The ONE canonical entry for a repo (Phase 4: may not be qualified)."""
    return s._canonical_entries.get(f"github:repo:{node}")


# ── A. friendly welcome + discontinued BOUNTY.md ──────────────────────────────

def test_A_paid_negative_does_not_invalidate_friendly():
    friendly = FakeFriendlyClient([repo_node(readme=WELCOME_README, contributing=CONTRIB)])
    macro = FakeMacroClient([macro_target(bounty_policy="We no longer offer monetary bounties.")])
    ai = FakeAI(status=VERIFICATION_VERIFIED, legitimacy=9, confirmed_paid=True)
    s, res, sink = run("A", macro=macro, friendly=friendly, ai=ai)

    entry = canonical_entry(s)
    check("A runs", res is not None)
    check("A friendly outcome VERIFIED",
          entry is not None and entry.track_outcomes[FRIENDLY_TRACK].verification_status == VERIFICATION_VERIFIED)
    check("A paid not confirmed", entry.is_confirmed_paid is False)
    check("A no paid opportunity type", OpportunityType.CONTRIBUTOR_BOUNTY not in entry.opportunity_types)
    check("A FRIENDLY_ONLY retained", OpportunityType.FRIENDLY_ONLY in entry.opportunity_types)
    # Phase 4: a friendly-only target is no longer a money opportunity.
    check("A friendly-only not qualified", len(res.qualified) == 0)
    check("A no money sink record", sink == [])


# ── B. friendly reject policy must not invalidate an active paid bounty ───────

def test_B_friendly_negative_does_not_invalidate_paid():
    friendly = FakeFriendlyClient([repo_node(
        readme=WELCOME_README,
        contributing="Contribution guidelines.\nWe do not accept external pull requests.")])
    macro = FakeMacroClient([macro_target(bounty_policy="Contributors receive $500 cash per merged PR.")])
    ai = FakeAI(status=VERIFICATION_VERIFIED, legitimacy=9, confirmed_paid=True)
    s, res, sink = run("B", macro=macro, friendly=friendly, ai=ai)

    entry = res.qualified[0] if res.qualified else None
    check("B friendly NONE",
          entry is not None and entry.track_outcomes[FRIENDLY_TRACK].verification_status == VERIFICATION_NONE)
    check("B paid stays VERIFIED",
          entry.track_outcomes["paid_repo"].verification_status == VERIFICATION_VERIFIED)
    check("B confirmed paid True", entry.is_confirmed_paid is True)
    check("B overall VERIFIED", entry.verification_status == VERIFICATION_VERIFIED)


# ── C. friendly VERIFIED + paid VERIFIED ─────────────────────────────────────

def test_C_friendly_and_paid_verified_one_canonical_entry():
    friendly = FakeFriendlyClient([repo_node(readme=WELCOME_README, contributing=CONTRIB)])
    macro = FakeMacroClient([macro_target(merged_prs=200)])
    ai = FakeAI(status=VERIFICATION_VERIFIED, legitimacy=9, confirmed_paid=True)
    s, res, sink = run("C", macro=macro, friendly=friendly, ai=ai)

    check("C exactly one qualified entry", len(res.qualified) == 1)
    entry = res.qualified[0]
    check("C overall VERIFIED", entry.verification_status == VERIFICATION_VERIFIED)
    check("C is_confirmed_paid True", entry.is_confirmed_paid is True)
    check("C friendliness_score > 0", entry.friendliness_score > 0)
    check("C both opportunity types",
          OpportunityType.FRIENDLY_ONLY in entry.opportunity_types
          and OpportunityType.CONTRIBUTOR_BOUNTY in entry.opportunity_types)
    check("C both track outcomes",
          set(entry.track_outcomes) == {FRIENDLY_TRACK, "paid_repo"})
    check("C sink single record", len(sink) == 1)
    check("C sink has both tracks", set(sink[0]["track_outcomes"]) == {FRIENDLY_TRACK, "paid_repo"})


# ── D. reverse write order equivalence ───────────────────────────────────────

def _entry_dict(track, status, types, paid, friendliness, evidence_type):
    entry = TargetEntry(
        entry_type="repo", repo_url=REPO, target=REPO, canonical_id=f"github:repo:{NODE}",
        verification_status=status, opportunity_types=types, is_confirmed_paid=paid,
        friendliness_score=friendliness, legitimacy_score=9 if paid else 0,
        track_outcomes={track: TrackOutcome(
            track=track, verification_status=status, opportunity_types=types,
            is_confirmed_paid=paid, friendliness_score=friendliness,
            legitimacy_score=9 if paid else 0,
            evidences=[Evidence(evidence_type=evidence_type, source_kind="readme",
                                extracted_claim=f"{track} claim", confidence=0.9)],
            evaluated_at=NOW)},
    )
    return entry.model_dump(mode="json")


def test_D_reverse_write_order_equivalent():
    friendly = _entry_dict(FRIENDLY_TRACK, VERIFICATION_VERIFIED, [OpportunityType.FRIENDLY_ONLY],
                           False, 8, EvidenceType.CONTRIBUTIONS_WELCOME.value)
    paid = _entry_dict("paid_repo", VERIFICATION_VERIFIED, [OpportunityType.CONTRIBUTOR_BOUNTY],
                       True, 0, EvidenceType.PAYOUT_POLICY.value)

    forward = _merge_sink_records(friendly, paid)
    backward = _merge_sink_records(paid, friendly)

    for key in ("verification_status", "is_confirmed_paid", "friendliness_score"):
        check(f"D equivalent {key}", forward[key] == backward[key])
    check("D both types", set(forward["opportunity_types"]) == set(backward["opportunity_types"])
          == {"friendly_only", "contributor_bounty"})
    check("D both tracks", set(forward["track_outcomes"]) == set(backward["track_outcomes"])
          == {FRIENDLY_TRACK, "paid_repo"})
    check("D forward aggregate correct",
          forward["verification_status"] == VERIFICATION_VERIFIED
          and forward["is_confirmed_paid"] is True
          and forward["friendliness_score"] > 0)


# ── E. friendly VERIFIED + paid SUSPECTED ────────────────────────────────────

def test_E_verified_plus_suspected():
    friendly = FakeFriendlyClient([repo_node(readme=WELCOME_README, contributing=CONTRIB)])
    macro = FakeMacroClient([macro_target(merged_prs=200)])
    ai = FakeAI(status=VERIFICATION_SUSPECTED, legitimacy=3, confirmed_paid=False)
    s, res, sink = run("E", macro=macro, friendly=friendly, ai=ai)

    # Phase 4: friendly VERIFIED no longer qualifies; the paid SUSPECTED track
    # places the target in review instead.
    check("E not qualified (money-only)", len(res.qualified) == 0)
    check("E suspected", len(res.suspected_review) == 1)
    entry = canonical_entry(s)
    check("E overall VERIFIED", entry.verification_status == VERIFICATION_VERIFIED)
    check("E requires_deep_review True", entry.requires_deep_review is True)
    check("E friendly VERIFIED", entry.track_outcomes[FRIENDLY_TRACK].verification_status == VERIFICATION_VERIFIED)
    check("E paid SUSPECTED", entry.track_outcomes["paid_repo"].verification_status == VERIFICATION_SUSPECTED)
    check("E not confirmed paid", entry.is_confirmed_paid is False)


# ── F. paid fresh + friendly due ─────────────────────────────────────────────

def test_F_fresh_paid_does_not_block_friendly():
    friendly = FakeFriendlyClient([repo_node(readme=WELCOME_README, contributing=CONTRIB)])
    macro = FakeMacroClient([macro_target(merged_prs=200)])
    ai = FakeAI()
    tmp = tempfile.mkdtemp(prefix="gitscan_3c1_F_")
    try:
        s = build_scanner(tmp, macro=macro, friendly=friendly, ai=ai)
        cid = f"github:repo:{NODE}"
        s._scanned_history[f"paid_repo:{cid}"] = {
            "verification_status": VERIFICATION_VERIFIED, "requires_deep_review": False,
            "last_scanned_at": NOW, "updated_at": NOW}
        res = s.run_scan()
        # Discovery is channel-level (recall); the paid ROUTE must not run.
        check("F paid route skipped (no AI burn)", ai.calls == 0)
        # Phase 4: the friendly track still evaluated, but cannot qualify.
        check("F friendly track evaluated",
              FRIENDLY_TRACK in canonical_entry(s).track_outcomes)
        check("F friendly-only not qualified", len(res.qualified) == 0)
        check("F only friendly outcome",
              set(canonical_entry(s).track_outcomes) == {FRIENDLY_TRACK})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── G. friendly fresh + paid due ─────────────────────────────────────────────

def test_G_fresh_friendly_does_not_block_paid():
    friendly = FakeFriendlyClient([repo_node(readme=WELCOME_README, contributing=CONTRIB)])
    macro = FakeMacroClient([macro_target(merged_prs=200)])
    ai = FakeAI()
    tmp = tempfile.mkdtemp(prefix="gitscan_3c1_G_")
    try:
        s = build_scanner(tmp, macro=macro, friendly=friendly, ai=ai)
        cid = f"github:repo:{NODE}"
        s._scanned_history[f"{FRIENDLY_TRACK}:{cid}"] = {
            "verification_status": VERIFICATION_VERIFIED, "requires_deep_review": False,
            "last_scanned_at": NOW, "updated_at": NOW}
        res = s.run_scan()
        check("G macro track ran", macro.calls >= 1)
        check("G AI called", ai.calls >= 1)
        check("G only paid outcome", set(res.qualified[0].track_outcomes) == {"paid_repo"})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── H. below PR threshold: friendly runs, paid prefilter rejects ─────────────

def test_H_paid_prefilter_blocks_paid_route_no_ai_burn():
    friendly = FakeFriendlyClient([repo_node(readme=WELCOME_README, contributing=CONTRIB,
                                             merged_prs=3, closed_prs=2)])
    macro = FakeMacroClient([macro_target(merged_prs=3, closed_prs=2)])
    ai = FakeAI()
    tmp = tempfile.mkdtemp(prefix="gitscan_3c1_H_")
    try:
        s = build_scanner(tmp, macro=macro, friendly=friendly, ai=ai)
        converted = []
        orig = Candidate.to_macro_target

        def spy(self):
            converted.append(self.canonical_id)
            return orig(self)

        Candidate.to_macro_target = spy
        try:
            res = s.run_scan()
        finally:
            Candidate.to_macro_target = orig

        # Phase 4: friendly still evaluated (no paid AI burn) but never qualifies.
        entry = canonical_entry(s)
        check("H friendly outcome present", FRIENDLY_TRACK in entry.track_outcomes)
        check("H paid track absent", "paid_repo" not in entry.track_outcomes)
        check("H friendly-only not qualified", len(res.qualified) == 0)
        check("H to_macro_target NOT called", converted == [])
        check("H AI NOT called", ai.calls == 0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── I. above threshold: both tracks execute ──────────────────────────────────

def test_I_both_tracks_execute_above_threshold():
    friendly = FakeFriendlyClient([repo_node(readme=WELCOME_README, contributing=CONTRIB)])
    macro = FakeMacroClient([macro_target(merged_prs=200)])
    ai = FakeAI()
    s, res, sink = run("I", macro=macro, friendly=friendly, ai=ai)
    check("I macro ran", macro.calls >= 1)
    check("I AI ran", ai.calls >= 1)
    check("I both tracks", set(res.qualified[0].track_outcomes) == {FRIENDLY_TRACK, "paid_repo"})


# ── J/K/L. unique canonical qualification ────────────────────────────────────

def test_J_two_tracks_one_qualified_target():
    friendly = FakeFriendlyClient([repo_node(readme=WELCOME_README, contributing=CONTRIB)])
    macro = FakeMacroClient([macro_target(merged_prs=200)])
    ai = FakeAI()
    s, res, sink = run("J", macro=macro, friendly=friendly, ai=ai)
    check("J qualified == 1", len(res.qualified) == 1)
    check("J qualified_count == 1", res.qualified_count == 1)
    check("J sink == 1", len(sink) == 1)


def test_K_min_qualified_counts_unique_targets():
    friendly = FakeFriendlyClient([repo_node(readme=WELCOME_README, contributing=CONTRIB)])
    macro = FakeMacroClient([macro_target(merged_prs=200)])
    ai = FakeAI()
    tmp = tempfile.mkdtemp(prefix="gitscan_3c1_K_")
    try:
        s = build_scanner(tmp, macro=macro, friendly=friendly, ai=ai, min_qualified_repos=2)
        advances = []
        orig = s.sharder.commit_and_advance
        s.sharder.commit_and_advance = lambda n: (advances.append(n), orig(n))[1]
        res = s.run_scan()
        check("K qualified counts 1", len(res.qualified) == 1)
        check("K scan did not stop as if 2 found", len(advances) > 1)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_L_two_repos_two_targets():
    friendly = FakeFriendlyClient([
        repo_node(node_id="R_A", url="https://github.com/a/a", readme=WELCOME_README, contributing=CONTRIB),
        repo_node(node_id="R_B", url="https://github.com/b/b", readme=WELCOME_README, contributing=CONTRIB),
    ])
    macro = FakeMacroClient([
        macro_target(node_id="R_A", url="https://github.com/a/a", merged_prs=200),
        macro_target(node_id="R_B", url="https://github.com/b/b", merged_prs=200),
    ])
    ai = FakeAI()
    s, res, sink = run("L", macro=macro, friendly=friendly, ai=ai)
    check("L qualified == 2", len(res.qualified) == 2)
    check("L sink == 2", len(sink) == 2)
    check("L each has both tracks",
          all(set(e.track_outcomes) == {FRIENDLY_TRACK, "paid_repo"} for e in res.qualified))


# ── M/N. backward compatibility ──────────────────────────────────────────────

def test_M_old_target_entry_loads():
    old = {"repo_url": REPO, "target": REPO, "entry_type": "repo",
           "verification_status": VERIFICATION_VERIFIED, "opportunity_types": ["friendly_only"]}
    entry = TargetEntry.model_validate(old)
    check("M old TargetEntry loads", entry.track_outcomes == {})
    check("M identity preserved", target_entry_identity(entry) == REPO)


def test_N_old_evidence_loads():
    old = {"evidence_type": EvidenceType.PAYOUT_POLICY.value, "source_kind": "bounty_md",
           "extracted_claim": "pays $100", "confidence": 0.9}
    ev = Evidence.model_validate(old)
    check("N old Evidence loads", ev.scope == EvidenceScope.PAID_REPO)

    legacy_negative = Evidence.model_validate({
        "evidence_type": EvidenceType.NEGATIVE_POLICY.value, "source_kind": "bounty_md",
        "extracted_claim": "bounties discontinued", "confidence": 0.9})
    check("N legacy negative stays GENERAL", legacy_negative.scope == EvidenceScope.GENERAL)


# ── O. paid issue behaviour unchanged ────────────────────────────────────────

def test_O_paid_issue_behaviour_unchanged():
    # Phase 6: a claimable issue (authorized availability) keeps this test about
    # paid-issue routing/identity rather than claimability.
    issue_node = {
        "id": "I_X", "number": 7, "title": "Fix bug", "url": "https://github.com/x/y/issues/7",
        "body": "$500 reward for fixing this issue\nAvailable to work on", "state": "OPEN",
        "createdAt": NOW, "updatedAt": NOW, "closedAt": None,
        "author": {"login": "owner"}, "authorAssociation": "OWNER",
        "repository": {"id": "R_X", "nameWithOwner": "x/y", "url": "https://github.com/x/y",
                       "stargazerCount": 5, "primaryLanguage": {"name": "Python"}},
        "labels": {"nodes": []}, "comments": {"nodes": []},
    }
    tmp = tempfile.mkdtemp(prefix="gitscan_3c1_O_")
    try:
        s = build_scanner(tmp, paid=FakePaidClient([issue_node]))
        res = s.run_scan()
        check("O issue qualified", len(res.qualified) == 1)
        entry = res.qualified[0]
        check("O entry_type issue", entry.entry_type == "issue")
        check("O confirmed paid", entry.is_confirmed_paid is True)
        check("O ISSUE_BOUNTY", OpportunityType.ISSUE_BOUNTY in entry.opportunity_types)
        check("O paid_issue track outcome", entry.track_outcomes["paid_issue"].verification_status == VERIFICATION_VERIFIED)
        check("O issue fields real", entry.issue_info["number"] == 7 and entry.issue_info["title"] == "Fix bug")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── evidence scope isolation unit checks ─────────────────────────────────────

def test_scope_isolation_helpers():
    friendly_neg = Evidence(evidence_type=EvidenceType.NEGATIVE_POLICY.value, source_kind="readme",
                            extracted_claim="We do not accept external pull requests.",
                            confidence=0.9, scope=EvidenceScope.FRIENDLY_REPO)
    paid_neg = Evidence(evidence_type=EvidenceType.NEGATIVE_POLICY.value, source_kind="bounty_md",
                        extracted_claim="We no longer offer monetary bounties.", confidence=0.9,
                        scope=EvidenceScope.PAID_REPO)
    from paid_issues import verify_paid_issue_candidate
    from friendly_repos import is_friendly_rejection

    check("scope paid negative not friendly", is_friendly_rejection(paid_neg) is False)
    check("scope friendly negative is friendly", is_friendly_rejection(friendly_neg) is True)

    cand = Candidate(
        candidate_id="C", candidate_kind=CandidateKind.REPO, repo_name_with_owner="o/r",
        repo_url=REPO, repo_node_id=NODE, issue_state=None,
        evidences=[paid_neg])
    # paid negative still disqualifies the paid track
    verdict = VerificationResult(candidate_id="C", target_url=REPO,
                                 verification_status=VERIFICATION_VERIFIED,
                                 opportunity_types=[OpportunityType.CONTRIBUTOR_BOUNTY],
                                 evidences=[paid_neg])
    check("scope paid negative still blocks paid", verdict.is_confirmed_paid is False)

    friendly_cand = Candidate(
        candidate_id="C2", candidate_kind=CandidateKind.REPO, repo_name_with_owner="o/r",
        repo_url=REPO, repo_node_id=NODE, evidences=[friendly_neg])
    check("scope friendly negative blocks friendly",
          verify_friendly_repository(friendly_cand).verification_status == VERIFICATION_NONE)


if __name__ == "__main__":
    test_A_paid_negative_does_not_invalidate_friendly()
    test_B_friendly_negative_does_not_invalidate_paid()
    test_C_friendly_and_paid_verified_one_canonical_entry()
    test_D_reverse_write_order_equivalent()
    test_E_verified_plus_suspected()
    test_F_fresh_paid_does_not_block_friendly()
    test_G_fresh_friendly_does_not_block_paid()
    test_H_paid_prefilter_blocks_paid_route_no_ai_burn()
    test_I_both_tracks_execute_above_threshold()
    test_J_two_tracks_one_qualified_target()
    test_K_min_qualified_counts_unique_targets()
    test_L_two_repos_two_targets()
    test_M_old_target_entry_loads()
    test_N_old_evidence_loads()
    test_O_paid_issue_behaviour_unchanged()
    test_scope_isolation_helpers()
    print("ALL PHASE 3C.1 MULTITRACK TESTS PASSED")
