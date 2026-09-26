"""Phase 5 tests: money output truth, diversity ordering and yield metrics.

A-O  : money metadata per track, aggregation truth, legacy loading, activation,
       diversity ordering, dominant-repo share, yield counters, friendly dormancy
P1-P6: production Scanner path for each money track + multi-track repo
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

from discovery import diversify_by_repo
from models import (
    AIVerdict,
    Candidate,
    CandidateKind,
    Evidence,
    EvidenceScope,
    EvidenceStrength,
    EvidenceType,
    MacroTargetData,
    OpportunityType,
    ScanConfig,
    TrackOutcome,
    TrackGoal,
    TRACK_FRIENDLY_REPO,
    TRACK_GOALS,
    TRACK_GRANT,
    TRACK_PAID_ISSUE,
    TRACK_PAID_REPO,
    TRACK_SECURITY,
    PRODUCTION_MONEY_TRACKS,
    ACTIVE_MONEY_TRACKS,
    MONEY_TRACK_RULES,
    aggregate_money_metadata,
    candidate_repo_identity,
    is_qualifying_money_outcome,
    merge_track_outcome_maps,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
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

WELCOME = "# Project\nWe welcome external contributions from everyone."
CONTRIB = "Contribution guidelines for new contributors."
SEC_BOUNTY = "Our bug bounty program pays eligible security vulnerabilities from $500 to $10,000."
# Deterministic platform fixture: the platform name lives in the same sentence as
# the program + money language so the verifier can detect it.
SEC_BOUNTY_PLATFORM = ("Our bug bounty program on HackerOne pays eligible security "
                       "vulnerabilities from $500 to $10,000. See https://hackerone.com/acme")
SEC_DISCLOSURE = "Please report vulnerabilities privately to security@example.com."
GRANT_OPEN = "Developers may apply for grants between $5,000 and $50,000. Applications are open."
BOUNTY_POLICY = "Contributors receive $500 cash per merged PR."


# Phase 6: fixtures that test money metadata use a CLAIMABLE issue (authorized
# availability) so they keep exercising the paid-issue money path.
ISSUE_BODY = "$500 reward for fixing this issue\nAvailable to work on"


def issue_node(num=7, body=ISSUE_BODY, assoc="OWNER", login="owner",
               node_id="I_NODE_7"):
    return {
        "id": node_id, "number": num, "title": f"Issue {num}",
        "url": f"{REPO}/issues/{num}", "body": body, "state": "OPEN",
        "createdAt": NOW, "updatedAt": NOW, "closedAt": None,
        "author": {"login": login}, "authorAssociation": assoc,
        "repository": {"id": NODE, "nameWithOwner": "acme/project", "url": REPO,
                       "stargazerCount": 10, "primaryLanguage": {"name": "Python"}},
        "labels": {"nodes": []}, "comments": {"nodes": []},
    }


def repo_node(node_id=NODE, readme=WELCOME, security_md="", contributing="",
              grants_md="", homepage=None, merged_prs=200, url=REPO, name="acme/project"):
    return {
        "id": node_id, "url": url, "nameWithOwner": name,
        "description": "a project", "homepageUrl": homepage,
        "stargazerCount": 100, "forkCount": 20, "updatedAt": NOW,
        "isArchived": False, "isDisabled": False,
        "primaryLanguage": {"name": "Python"},
        "mergedPRs": {"totalCount": merged_prs}, "closed_prs": {"totalCount": 30},
        "readme_md": {"text": readme}, "readme_rst": {"text": ""},
        "security_md": {"text": security_md}, "security_github_md": {"text": ""},
        "contributing": {"text": contributing}, "governance": {"text": ""},
        "code_of_conduct": {"text": ""}, "grants_md": {"text": grants_md},
    }


class FakeGitHub:
    def __init__(self, macro=None, paid=None, friendly=None, security=None, grant=None):
        self.macro = macro or []
        self.paid = paid or []
        self.friendly = friendly or []
        self.security = security or []
        self.grant = grant or []
        self.calls = {k: 0 for k in ("macro", "paid", "friendly", "security", "grant")}

    def search_macro_ecosystems(self, language, star_min, star_max, date_start, date_end):
        self.calls["macro"] += 1
        return self.macro

    def search_paid_issues(self, query_string, cursor=None, max_pages=None):
        self.calls["paid"] += 1
        return self._page(self.paid)

    def search_friendly_repositories(self, query_string, cursor=None, max_pages=None):
        self.calls["friendly"] += 1
        return self._page(self.friendly)

    def search_security_repositories(self, query_string, cursor=None, max_pages=None):
        self.calls["security"] += 1
        return self._page(self.security)

    def search_grant_repositories(self, query_string, cursor=None, max_pages=None):
        self.calls["grant"] += 1
        return self._page(self.grant)

    def _page(self, nodes):
        return {"nodes": nodes, "end_cursor": "c1", "has_next_page": False,
                "total_found": len(nodes), "pages_fetched": 1}


class FakeAI:
    def __init__(self, status=VERIFICATION_VERIFIED, legitimacy=9, confirmed_paid=True):
        self.status = status
        self.legitimacy = legitimacy
        self.confirmed_paid = confirmed_paid
        self.calls = 0

    def analyze_batch(self, batch):
        self.calls += 1
        return [AIVerdict(
            ref_id=b.ref_id, target_url=b.repo_url, verification_status=self.status,
            legitimacy_score=self.legitimacy, is_confirmed_paid=self.confirmed_paid,
            opportunity_types=[OpportunityType.CONTRIBUTOR_BOUNTY],
            reasoning="fake AI verdict", payout_platform="Algora", funding_scale="$500",
            evidence_url=REPO, roi_summary="fake roi",
            requires_deep_review=self.status == VERIFICATION_SUSPECTED,
        ) for b in batch]


def macro_target(merged_prs=200, bounty_policy=BOUNTY_POLICY, node_id=NODE, url=REPO):
    return MacroTargetData(
        repo_url=url, repo_name_with_owner=url.replace("https://github.com/", ""),
        repo_node_id=node_id, description="a project", readme="a project",
        stars=100, merged_prs=merged_prs, closed_prs=30, updated_at=NOW,
        has_bounty_md=bool(bounty_policy), bounty_policy=bounty_policy or "")


def make_scanner(tmp, gh, ai=None, **cfg):
    cfg.setdefault("min_qualified_repos", 1)
    cfg.setdefault("dry_run", False)
    s = Scanner(make_config(output_dir=tmp, **cfg))
    for ch in s.discovery_channels:
        ch.github_client = gh
    s.ai_orchestrator = ai if ai is not None else FakeAI()
    return s


def read_sink(tmp):
    p = Path(tmp) / "target_repo.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def run(prefix, gh, ai=None, **cfg):
    tmp = tempfile.mkdtemp(prefix=f"gitscan_p5_{prefix}_")
    try:
        s = make_scanner(tmp, gh, ai=ai, **cfg)
        res = s.run_scan()
        return s, res, read_sink(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


_AUTH_EVIDENCE = {
    TRACK_SECURITY: (EvidenceType.SECURITY_BOUNTY_POLICY.value, EvidenceScope.SECURITY, None),
    TRACK_GRANT: (EvidenceType.GRANT_PROGRAM.value, EvidenceScope.GRANT, None),
    TRACK_PAID_REPO: (EvidenceType.PAYOUT_POLICY.value, EvidenceScope.PAID_REPO, None),
    TRACK_PAID_ISSUE: (EvidenceType.EXPLICIT_REWARD.value, EvidenceScope.PAID_ISSUE, "OWNER"),
}


def auth_evidence(track, url="https://example.com/evidence"):
    etype, scope, assoc = _AUTH_EVIDENCE[track]
    return Evidence(
        evidence_type=etype, source_kind="readme", source_url=url,
        actor="maintainer" if assoc else None, actor_association=assoc,
        extracted_claim="authoritative money evidence", confidence=0.9,
        evidence_strength=EvidenceStrength.FIRST_PARTY,
        supports_paid_claim=True, scope=scope)


def money_outcome(track, **kw):
    base = dict(
        track=track, verification_status=VERIFICATION_VERIFIED,
        is_confirmed_paid=True, legitimacy_score=8,
        payout_platform="unknown", amount="unknown", evidence_url="",
        suggested_rule="", roi_summary="", evaluated_at=NOW,
        evidences=[auth_evidence(track)],
    )
    base.update(kw)
    return TrackOutcome(**base)


# ── A/B. security & grant rule truth ─────────────────────────────────────────

def test_A_security_rule():
    s, res, sink = run("A", FakeGitHub(security=[repo_node(security_md=SEC_BOUNTY_PLATFORM)]))
    entry = res.qualified[0]
    check("A rule is security-bounty", entry.rule == "security-bounty")
    check("A not friendly-contribution", entry.rule != "friendly-contribution")
    # Real path: security verifier detects the platform -> TrackOutcome ->
    # aggregate TargetEntry -> sink (no self-comparison).
    check("A verifier detected platform",
          entry.track_outcomes[TRACK_SECURITY].payout_platform == "HackerOne")
    check("A target platform from outcome", entry.payout_platform == "HackerOne")
    check("A sink platform persisted", sink[0]["payout_platform"] == "HackerOne")
    # Evidence URL is the real evidence source (the SECURITY.md document at the repo),
    # and the platform was read from that evidence's claim text.
    check("A evidence url is the policy document",
          entry.evidence_url == REPO and sink[0]["evidence_url"] == REPO)
    check("A platform came from evidence text",
          any("HackerOne" in (e.extracted_claim or "")
              for e in entry.track_outcomes[TRACK_SECURITY].evidences))
    check("A sink rule", sink[0]["rule"] == "security-bounty")


def test_B_grant_rule():
    s, res, sink = run("B", FakeGitHub(grant=[repo_node(grants_md=GRANT_OPEN)]))
    entry = res.qualified[0]
    check("B rule is developer-grant", entry.rule == "developer-grant")
    check("B outcome rule", entry.track_outcomes[TRACK_GRANT].suggested_rule == "developer-grant")
    check("B sink rule", sink[0]["rule"] == "developer-grant")


# ── C. paid issue amount/evidence truth ──────────────────────────────────────

def test_C_paid_issue_metadata():
    s, res, sink = run("C", FakeGitHub(paid=[issue_node(body=ISSUE_BODY)]))
    entry = res.qualified[0]
    outcome = entry.track_outcomes[TRACK_PAID_ISSUE]
    check("C rule is issue-bounty", entry.rule == "issue-bounty")
    check("C outcome rule", outcome.suggested_rule == "issue-bounty")
    check("C amount retained on outcome", "$500" in outcome.amount)
    check("C amount retained on target", "$500" in entry.bounty_amount)
    check("C evidence url retained", outcome.evidence_url == f"{REPO}/issues/7")
    check("C target evidence url retained", entry.evidence_url == f"{REPO}/issues/7")
    check("C sink preserves amount", "$500" in sink[0]["bounty_amount"])


# ── D. paid repo rule reflects contributor payout ────────────────────────────

def test_D_paid_repo_rule():
    s, res, sink = run("D", FakeGitHub(macro=[macro_target()]))
    entry = res.qualified[0]
    check("D rule reflects contributor payout",
          entry.rule in ("contributor-bounty", "paid-pr", "contributor-bounty+paid-pr"))
    check("D not friendly rule", entry.rule != "friendly-contribution")
    check("D platform retained", entry.payout_platform == "Algora")
    check("D amount retained", entry.bounty_amount == "$500")


# ── E/F. platform precedence: known survives, unknown never overwrites ───────

def test_E_known_platform_survives():
    outcomes = {
        TRACK_SECURITY: money_outcome(TRACK_SECURITY, payout_platform="HackerOne",
                                      opportunity_types=[OpportunityType.SECURITY_BOUNTY],
                                      evidence_url="https://hackerone.com/acme"),
        TRACK_GRANT: money_outcome(TRACK_GRANT, payout_platform="Gitcoin",
                                   opportunity_types=[OpportunityType.DEVELOPER_GRANT],
                                   evidence_url="https://gitcoin.co/acme"),
    }
    meta = aggregate_money_metadata(outcomes)
    check("E platforms preserved", "HackerOne" in meta["payout_platform"] and "Gitcoin" in meta["payout_platform"])
    check("E rule combined deterministically",
          meta["rule"] in ("developer-grant+security-bounty", "security-bounty+developer-grant"))


def test_F_unknown_never_overwrites_known():
    known = {"track": TRACK_SECURITY, "verification_status": VERIFICATION_VERIFIED,
             "is_confirmed_paid": True, "legitimacy_score": 8, "payout_platform": "HackerOne",
             "amount": "$500", "evidence_url": "https://hackerone.com/acme", "evaluated_at": NOW,
             "evidences": [auth_evidence(TRACK_SECURITY, "https://hackerone.com/acme")],
             "opportunity_types": [OpportunityType.SECURITY_BOUNTY]}
    unknown = dict(known, payout_platform="unknown", amount="unknown", evidence_url="")
    merged = merge_track_outcome_maps(
        {TRACK_SECURITY: TrackOutcome(**known)}, {TRACK_SECURITY: TrackOutcome(**unknown)})
    meta = aggregate_money_metadata(merged)
    check("F known platform survived", meta["payout_platform"] == "HackerOne")
    check("F known amount survived", meta["bounty_amount"] == "$500")
    check("F known url survived", meta["evidence_url"] == "https://hackerone.com/acme")


def test_F2_unknown_alone_stays_unknown():
    meta = aggregate_money_metadata({
        TRACK_SECURITY: money_outcome(TRACK_SECURITY, payout_platform="unknown", amount="unknown",
                                      opportunity_types=[OpportunityType.SECURITY_BOUNTY])})
    check("F2 unknown platform stays unknown", meta["payout_platform"] == "unknown")
    check("F2 unknown amount stays unknown", meta["bounty_amount"] == "unknown")


# ── G. write-order independence ──────────────────────────────────────────────

def test_G_order_independence():
    sec = money_outcome(TRACK_SECURITY, payout_platform="HackerOne", amount="$500",
                        opportunity_types=[OpportunityType.SECURITY_BOUNTY],
                        evidence_url="https://hackerone.com/acme", suggested_rule="security-bounty")
    grant = money_outcome(TRACK_GRANT, payout_platform="Gitcoin", amount="$50,000",
                          opportunity_types=[OpportunityType.DEVELOPER_GRANT],
                          evidence_url="https://gitcoin.co/acme", suggested_rule="developer-grant")

    fwd = aggregate_money_metadata(merge_track_outcome_maps({TRACK_SECURITY: sec}, {TRACK_GRANT: grant}))
    rev = aggregate_money_metadata(merge_track_outcome_maps({TRACK_GRANT: grant}, {TRACK_SECURITY: sec}))
    for key in ("rule", "payout_platform", "bounty_amount", "evidence_url"):
        check(f"G equivalent {key}", fwd[key] == rev[key])
    check("G amounts not summed", "$500" in fwd["bounty_amount"] and "$50,000" in fwd["bounty_amount"])

    repo = money_outcome(TRACK_PAID_REPO, payout_platform="Algora", amount="$500",
                         opportunity_types=[OpportunityType.CONTRIBUTOR_BOUNTY],
                         evidence_url="https://console.algora.io/acme", suggested_rule="contributor-bounty")
    fwd2 = aggregate_money_metadata(merge_track_outcome_maps({TRACK_PAID_REPO: repo}, {TRACK_SECURITY: sec}))
    rev2 = aggregate_money_metadata(merge_track_outcome_maps({TRACK_SECURITY: sec}, {TRACK_PAID_REPO: repo}))
    check("G paid_repo order independence", fwd2 == rev2)


# ── H. legacy TrackOutcome loads ─────────────────────────────────────────────

def test_H_legacy_outcome_loads():
    legacy = {"track": "security", "verification_status": "VERIFIED",
              "opportunity_types": ["security_bounty"], "is_confirmed_paid": True,
              "legitimacy_score": 8}
    outcome = TrackOutcome.model_validate(legacy)
    check("H legacy loads", outcome.track == TRACK_SECURITY)
    check("H legacy metadata defaults", outcome.payout_platform == "unknown"
          and outcome.amount == "unknown" and outcome.evidence_url == "")
    # Evidence is mandatory, so an evidence-less legacy payload must NOT qualify.
    check("H legacy without evidence does not qualify", is_qualifying_money_outcome(outcome) is False)

    legacy_with_evidence = dict(legacy, evidences=[auth_evidence(TRACK_SECURITY)])
    check("H legacy with evidence qualifies",
          is_qualifying_money_outcome(TrackOutcome.model_validate(legacy_with_evidence)) is True)
    check("H legacy metadata never invented",
          aggregate_money_metadata({TRACK_SECURITY: TrackOutcome.model_validate(legacy_with_evidence)})
          ["payout_platform"] == "unknown")


# ── I. explicit production activation ────────────────────────────────────────

def test_I_production_activation_is_explicit():
    check("I production set is explicit", PRODUCTION_MONEY_TRACKS == frozenset(
        {TRACK_PAID_REPO, TRACK_PAID_ISSUE, TRACK_SECURITY, TRACK_GRANT}))
    check("I every production track is MONEY",
          all(TRACK_GOALS[t] == TrackGoal.MONEY for t in PRODUCTION_MONEY_TRACKS))
    check("I active alias matches", ACTIVE_MONEY_TRACKS == PRODUCTION_MONEY_TRACKS)

    # A future MONEY track is NOT production-active just because of its goal.
    future = TrackOutcome(
        track="future_money_track", verification_status=VERIFICATION_VERIFIED,
        opportunity_types=[OpportunityType.DEVELOPER_GRANT], is_confirmed_paid=True,
        legitimacy_score=9, evaluated_at=NOW,
        evidence_url="https://example.com/x", suggested_rule="future-rule",
        payout_platform="Future",
        evidences=[Evidence(evidence_type=EvidenceType.GRANT_PROGRAM.value,
                            source_kind="readme", source_url="https://example.com/x",
                            extracted_claim="future program", confidence=0.95,
                            evidence_strength=EvidenceStrength.FIRST_PARTY,
                            supports_paid_claim=True, scope=EvidenceScope.GRANT)])
    TRACK_GOALS["future_money_track"] = TrackGoal.MONEY
    try:
        check("I goal is money", TRACK_GOALS["future_money_track"] == TrackGoal.MONEY)
        check("I but not production-active", is_qualifying_money_outcome(future) is False)
        check("I not in production set", "future_money_track" not in PRODUCTION_MONEY_TRACKS)
    finally:
        TRACK_GOALS.pop("future_money_track", None)


# ── J/K. diversity ordering ──────────────────────────────────────────────────

def _cand(cid, node_id=None, repo_url=None, repo_name=None):
    return Candidate(
        candidate_id=cid, candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner=repo_name or f"org/{cid[0].lower()}",
        repo_url=repo_url or f"https://github.com/org/{cid[0].lower()}",
        repo_node_id=node_id or f"R_{cid[0]}",
        issue_node_id=f"I_{cid}", issue_number=int(cid[1:]),
        issue_url=f"{repo_url or 'https://github.com/org/' + cid[0].lower()}/issues/{cid[1:]}")


def test_J_fair_ordering_first_window():
    ordered = [c.candidate_id for c in diversify_by_repo(
        [_cand("A1"), _cand("A2"), _cand("A3"), _cand("B1"), _cand("C1")])]
    check("J first window includes A, B, C", set(ordered[:3]) == {"A1", "B1", "C1"})
    check("J golden order", ordered == ["A1", "B1", "C1", "A2", "A3"])


def test_K_fair_ordering_never_drops():
    source = [_cand("A1"), _cand("A2"), _cand("A3"), _cand("A4"), _cand("B1"), _cand("C1"), _cand("C2")]
    ordered = diversify_by_repo(source)
    check("K same count", len(ordered) == len(source))
    check("K same set", [c.candidate_id for c in ordered] == ["A1", "B1", "C1", "A2", "C2", "A3", "A4"])
    check("K identity preserved", {c.canonical_id for c in ordered} == {c.canonical_id for c in source})


# ── L. issue identity remains independent ────────────────────────────────────

def test_L_two_issues_two_targets():
    gh = FakeGitHub(paid=[issue_node(num=10, node_id="I_NODE_10"),
                          issue_node(num=20, node_id="I_NODE_20")])
    s, res, sink = run("L", gh)
    check("L two targets", len(res.qualified) == 2)
    check("L distinct canonical ids", len({t.canonical_id for t in res.qualified}) == 2)
    check("L two sink records", len(sink) == 2)


# ── M. dominant-repo share metric ────────────────────────────────────────────

def test_M_dominant_repo_share():
    gh = FakeGitHub(paid=[issue_node(num=n, node_id=f"I_NODE_{n}") for n in (1, 2, 3)] +
                         [{"id": "I_OTHER", "number": 9, "title": "t",
                           "url": "https://github.com/other/repo/issues/9",
                           "body": ISSUE_BODY, "state": "OPEN",
                           "createdAt": NOW, "updatedAt": NOW, "closedAt": None,
                           "author": {"login": "owner"}, "authorAssociation": "OWNER",
                           "repository": {"id": "R_OTHER", "nameWithOwner": "other/repo",
                                          "url": "https://github.com/other/repo",
                                          "stargazerCount": 5, "primaryLanguage": {"name": "Python"}},
                           "labels": {"nodes": []}, "comments": {"nodes": []}}])
    s, res, sink = run("M", gh)
    m = res.track_metrics[TRACK_PAID_ISSUE]
    check("M total discovered", m["discovered"] == 4)
    check("M unique issue repositories", m["unique_issue_repositories"] == 2)
    check("M max from single repo", m["max_candidates_from_single_repo"] == 3)
    check("M dominant share", abs(m["dominant_repo_share"] - 0.75) < 0.001)
    check("M any ratio", m["dominant_repo_share"] > 0.5)
    check("M nothing rejected for ratio", len(res.qualified) == 4)


# ── N. track yield counters ──────────────────────────────────────────────────

def test_N_track_yield_counters():
    gh = FakeGitHub(security=[repo_node(security_md=SEC_BOUNTY)],
                    grant=[repo_node(grants_md=GRANT_OPEN)],
                    paid=[issue_node()])
    s, res, sink = run("N", gh)
    metrics = res.track_metrics
    check("N security metrics exist", TRACK_SECURITY in metrics)
    check("N grant metrics exist", TRACK_GRANT in metrics)
    check("N issue metrics exist", TRACK_PAID_ISSUE in metrics)
    sec = metrics[TRACK_SECURITY]
    check("N security unique targets 1", sec["unique_targets"] == 1)
    check("N security verified 1", sec["verified"] == 1)
    check("N security qualified 1", sec["qualified"] == 1)
    check("N security qualified ratio", sec["qualified_ratio"] == 1.0)
    check("N issue verified 1", metrics[TRACK_PAID_ISSUE]["verified"] == 1)
    check("N issue qualified 1", metrics[TRACK_PAID_ISSUE]["qualified"] == 1)
    check("N metrics use deterministic counts",
          all(isinstance(v["discovered"], int) for v in metrics.values()))


# ── O. friendly remains non-qualified ────────────────────────────────────────

def test_O_friendly_not_qualified():
    friendly = TrackOutcome(
        track=TRACK_FRIENDLY_REPO, verification_status=VERIFICATION_VERIFIED,
        is_confirmed_paid=False, opportunity_types=[OpportunityType.FRIENDLY_ONLY],
        friendliness_score=9)
    check("O friendly not money-qualifying", is_qualifying_money_outcome(friendly) is False)
    falsified = friendly.model_copy(update={"is_confirmed_paid": True})
    check("O falsified friendly still rejected", is_qualifying_money_outcome(falsified) is False)
    check("O friendly not in production tracks", TRACK_FRIENDLY_REPO not in PRODUCTION_MONEY_TRACKS)
    check("O no default rule for friendly", TRACK_FRIENDLY_REPO not in MONEY_TRACK_RULES)


# ── P. production path per track ─────────────────────────────────────────────

def test_P1_production_paid_issue():
    s, res, sink = run("P1", FakeGitHub(paid=[issue_node()]))
    entry = res.qualified[0]
    check("P1 qualified", len(res.qualified) == 1)
    check("P1 rule", entry.rule == "issue-bounty")
    check("P1 amount", "$500" in entry.bounty_amount)
    check("P1 evidence url", entry.evidence_url.endswith("/issues/7"))
    check("P1 sink persisted", sink[0]["rule"] == "issue-bounty")


def test_P2_production_paid_repo():
    s, res, sink = run("P2", FakeGitHub(macro=[macro_target()]))
    entry = res.qualified[0]
    check("P2 qualified", len(res.qualified) == 1)
    check("P2 rule is contributor payout", entry.rule.startswith("contributor-bounty"))
    check("P2 metadata from outcome", entry.track_outcomes[TRACK_PAID_REPO].amount == "$500")


def test_P3_production_security():
    s, res, sink = run("P3", FakeGitHub(security=[repo_node(security_md=SEC_BOUNTY)]))
    check("P3 qualified", len(res.qualified) == 1)
    check("P3 rule", res.qualified[0].rule == "security-bounty")
    check("P3 outcome rule", res.qualified[0].track_outcomes[TRACK_SECURITY].suggested_rule == "security-bounty")


def test_P4_production_grant():
    s, res, sink = run("P4", FakeGitHub(grant=[repo_node(grants_md=GRANT_OPEN)]))
    check("P4 qualified", len(res.qualified) == 1)
    check("P4 rule", res.qualified[0].rule == "developer-grant")
    check("P4 outcome rule", res.qualified[0].track_outcomes[TRACK_GRANT].suggested_rule == "developer-grant")


def test_P5_production_multitrack_repo():
    gh = FakeGitHub(macro=[macro_target()],
                    security=[repo_node(security_md=SEC_BOUNTY)],
                    grant=[repo_node(grants_md=GRANT_OPEN)])
    s, res, sink = run("P5", gh)
    check("P5 one target", len(res.qualified) == 1)
    entry = res.qualified[0]
    check("P5 three money tracks", {TRACK_PAID_REPO, TRACK_SECURITY, TRACK_GRANT} <= set(entry.track_outcomes))
    check("P5 combined rule", "+" in entry.rule)
    check("P5 combined platform", "Algora" in entry.payout_platform)
    check("P5 one sink record", len(sink) == 1)
    check("P5 money metadata from outcomes, not base",
          entry.rule != "" and entry.bounty_amount != "unknown")


def test_P6_multitrack_order_independence_in_production():
    """Same repo discovered with tracks evaluated in either order → same money output."""
    def scan(prefix, macro_first):
        gh = FakeGitHub(macro=[macro_target()], security=[repo_node(security_md=SEC_BOUNTY)])
        tmp = tempfile.mkdtemp(prefix=f"gitscan_p5_{prefix}_")
        try:
            s = make_scanner(tmp, gh)
            if not macro_first:
                # reverse the registry order so the security route runs first
                s.discovery_channels = list(reversed(s.discovery_channels))
            res = s.run_scan()
            return res.qualified[0]
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    fwd = scan("fwd", True)
    rev = scan("rev", False)
    for field in ("rule", "payout_platform", "bounty_amount", "evidence_url"):
        check(f"P6 equivalent {field}", getattr(fwd, field) == getattr(rev, field))


if __name__ == "__main__":
    test_A_security_rule()
    test_B_grant_rule()
    test_C_paid_issue_metadata()
    test_D_paid_repo_rule()
    test_E_known_platform_survives()
    test_F_unknown_never_overwrites_known()
    test_F2_unknown_alone_stays_unknown()
    test_G_order_independence()
    test_H_legacy_outcome_loads()
    test_I_production_activation_is_explicit()
    test_J_fair_ordering_first_window()
    test_K_fair_ordering_never_drops()
    test_L_two_issues_two_targets()
    test_M_dominant_repo_share()
    test_N_track_yield_counters()
    test_O_friendly_not_qualified()
    test_P1_production_paid_issue()
    test_P2_production_paid_repo()
    test_P3_production_security()
    test_P4_production_grant()
    test_P5_production_multitrack_repo()
    test_P6_multitrack_order_independence_in_production()
    print("ALL PHASE 5 MONEY OUTPUT/DIVERSITY TESTS PASSED")
