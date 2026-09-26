"""Phase 4 tests: MONEY-ONLY runtime, payable types and the final authority gate.

A-F, H-K : money-only qualification semantics
G         : legacy friendly + money track merge
L, M      : default registry is money-only and performs zero friendly work
N, O      : identity rules under multiple money tracks
P, Q      : qualification helpers reject reputation / non-payable types
R-U       : track-aware authority (AI-only, random commenter, disclosure, funding)

All qualification tests drive the real Scanner path (registry -> discovery ->
CandidateUnion -> track planner -> per-track history/prefilter -> verifier ->
TrackOutcome -> canonical aggregation -> money gate -> ScanResult -> sink).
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

from discovery import (
    DeveloperGrantDiscoveryChannel,
    FriendlyRepositoryDiscoveryChannel,
    PaidIssueDiscoveryChannel,
    build_friendly_repo_queries,
    candidate_from_issue_node,
)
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
    ACTIVE_MONEY_TRACKS,
    MONEY_TRACK_NAMES,
    PAYABLE_OPPORTUNITY_TYPES,
    TRACK_FRIENDLY_REPO,
    TRACK_GRANT,
    TRACK_PAID_ISSUE,
    TRACK_PAID_REPO,
    TRACK_SECURITY,
    TrackGoal,
    TRACK_GOALS,
    evidence_is_authoritative_for_track,
    is_payable_opportunity_type,
    is_qualifying_money_outcome,
    verify_money_track_outcome,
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
SEC_DISCLOSURE = "Please report vulnerabilities privately to security@example.com."
SEC_PLATFORM = "See https://hackerone.com/acme for our program."
GRANT_OPEN = "Developers may apply for grants between $5,000 and $50,000. Applications are open."
GRANT_GENERIC = "We are interested in grants and funding."
GRANT_RECEIVED = "This project received a $100,000 grant from the foundation."
BOUNTY_POLICY = "Contributors receive $500 cash per merged PR."


# Phase 6: money-path fixtures use a CLAIMABLE issue (authorized availability).
def issue_node(num=7, body="$500 reward for fixing this issue\nAvailable to work on",
               assoc="OWNER", login="owner"):
    return {
        "id": f"I_NODE_{num}", "number": num, "title": f"Issue {num}",
        "url": f"{REPO}/issues/{num}", "body": body, "state": "OPEN",
        "createdAt": NOW, "updatedAt": NOW, "closedAt": None,
        "author": {"login": login}, "authorAssociation": assoc,
        "repository": {"id": NODE, "nameWithOwner": "acme/project", "url": REPO,
                       "stargazerCount": 10, "primaryLanguage": {"name": "Python"}},
        "labels": {"nodes": []}, "comments": {"nodes": []},
    }


def repo_node(node_id=NODE, readme=WELCOME, security_md="", contributing="",
              grants_md="", homepage=None, archived=False, merged_prs=200, url=REPO):
    return {
        "id": node_id, "url": url, "nameWithOwner": url.replace("https://github.com/", ""),
        "description": "a project", "homepageUrl": homepage,
        "stargazerCount": 100, "forkCount": 20, "updatedAt": NOW,
        "isArchived": archived, "isDisabled": False,
        "primaryLanguage": {"name": "Python"},
        "mergedPRs": {"totalCount": merged_prs}, "closed_prs": {"totalCount": 30},
        "readme_md": {"text": readme}, "readme_rst": {"text": ""},
        "security_md": {"text": security_md}, "security_github_md": {"text": ""},
        "contributing": {"text": contributing}, "governance": {"text": ""},
        "code_of_conduct": {"text": ""}, "grants_md": {"text": grants_md},
    }


class FakeGitHub:
    """One fake GitHub client covering every discovery channel's search method."""

    def __init__(self, macro=None, paid=None, friendly=None, security=None, grant=None):
        self.macro = macro or []
        self.paid = paid or []
        self.friendly = friendly or []
        self.security = security or []
        self.grant = grant or []
        self.calls = {k: 0 for k in (
            "macro", "paid", "friendly", "security", "grant")}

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
            reasoning="fake AI verdict",
            requires_deep_review=self.status == VERIFICATION_SUSPECTED,
        ) for b in batch]


def macro_target(merged_prs=200, bounty_policy=BOUNTY_POLICY, node_id=NODE, url=REPO):
    return MacroTargetData(
        repo_url=url, repo_name_with_owner=url.replace("https://github.com/", ""),
        repo_node_id=node_id, description="a project", readme="a project",
        stars=100, merged_prs=merged_prs, closed_prs=30, updated_at=NOW,
        has_bounty_md=bool(bounty_policy), bounty_policy=bounty_policy or "")


def make_scanner(tmp, gh, ai=None, with_friendly=False, **cfg):
    cfg.setdefault("min_qualified_repos", 1)
    cfg.setdefault("dry_run", False)
    s = Scanner(make_config(output_dir=tmp, **cfg))
    for ch in s.discovery_channels:
        ch.github_client = gh
    if with_friendly:
        s.discovery_channels.append(FriendlyRepositoryDiscoveryChannel(
            gh, max_queries_per_run=len(build_friendly_repo_queries())))
    s.ai_orchestrator = ai if ai is not None else FakeAI()
    return s


def read_sink(tmp):
    p = Path(tmp) / "target_repo.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def run(prefix, gh, ai=None, with_friendly=False, **cfg):
    tmp = tempfile.mkdtemp(prefix=f"gitscan_p4_{prefix}_")
    try:
        s = make_scanner(tmp, gh, ai=ai, with_friendly=with_friendly, **cfg)
        res = s.run_scan()
        return s, res, read_sink(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── L. default registry is money-only ────────────────────────────────────────

def test_L_default_registry_is_money_only():
    tmp = tempfile.mkdtemp(prefix="gitscan_p4_L_")
    try:
        s = Scanner(make_config(output_dir=tmp))
        names = [c.name for c in s.discovery_channels]
        check("L exactly four money channels", names == [
            "macro_repository", "paid_issue", "security_bounty", "developer_grant"])
        check("L friendly_repository absent", "friendly_repository" not in names)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── M. fresh default scan performs zero friendly work ────────────────────────

def test_M_zero_friendly_cost_in_default_scan():
    tmp = tempfile.mkdtemp(prefix="gitscan_p4_M_")
    try:
        gh = FakeGitHub(paid=[issue_node()])
        s = make_scanner(tmp, gh)
        res = s.run_scan()

        check("M no friendly API requests", gh.calls["friendly"] == 0)
        cov = json.loads((Path(tmp) / ".discovery_coverage.json").read_text(encoding="utf-8"))
        friendly_keys = [k for k in cov["coverage_shards"] if k.startswith("friendly_repository|")]
        check("M no new friendly coverage", friendly_keys == [])
        friendly_history = [k for k in s._scanned_history if k.startswith("friendly_repo:")]
        check("M no friendly history writes", friendly_history == [])
        check("M money channels executed",
              gh.calls["macro"] >= 1 and gh.calls["paid"] >= 1)
        check("M security/grant discover too",
              gh.calls["security"] >= 1 and gh.calls["grant"] >= 1)
        check("M issue qualified", len(res.qualified) == 1)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_M2_historical_friendly_coverage_is_preserved():
    tmp = tempfile.mkdtemp(prefix="gitscan_p4_M2_")
    try:
        legacy = {"coverage_shards": {"friendly_repository|contribution_signals|\"help wanted\"|all|2025-01-01": {
            "channel": "friendly_repository", "end_cursor": "old", "has_next_page": False}}}
        (Path(tmp) / ".discovery_coverage.json").write_text(json.dumps(legacy), encoding="utf-8")
        gh = FakeGitHub(paid=[issue_node()])
        s = make_scanner(tmp, gh)
        s.run_scan()
        cov = json.loads((Path(tmp) / ".discovery_coverage.json").read_text(encoding="utf-8"))
        check("M2 legacy friendly coverage kept",
              any(k.startswith("friendly_repository|") for k in cov["coverage_shards"]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── A. friendly-only cannot qualify ──────────────────────────────────────────

def test_A_friendly_only_not_qualified():
    node = repo_node(readme=WELCOME, contributing=CONTRIB)
    s, res, sink = run("A", FakeGitHub(friendly=[node]), with_friendly=True)
    check("A qualified == 0", len(res.qualified) == 0)
    check("A no sink record", sink == [])
    entry = s._canonical_entries[f"github:repo:{NODE}"]
    check("A friendly track evaluated", entry.track_outcomes[TRACK_FRIENDLY_REPO].verification_status == VERIFICATION_VERIFIED)
    check("A not confirmed paid", entry.is_confirmed_paid is False)


# ── B. paid issue qualifies ──────────────────────────────────────────────────

def test_B_paid_issue_qualified():
    s, res, sink = run("B", FakeGitHub(paid=[issue_node()]))
    check("B qualified == 1", len(res.qualified) == 1)
    entry = res.qualified[0]
    check("B entry_type issue", entry.entry_type == "issue")
    check("B is_confirmed_paid", entry.is_confirmed_paid is True)
    check("B ISSUE_BOUNTY", OpportunityType.ISSUE_BOUNTY in entry.opportunity_types)
    check("B one sink record", len(sink) == 1)


# ── C. security qualifies ────────────────────────────────────────────────────

def test_C_security_qualified():
    s, res, sink = run("C", FakeGitHub(security=[repo_node(security_md=SEC_BOUNTY)]))
    check("C qualified == 1", len(res.qualified) == 1)
    entry = res.qualified[0]
    check("C is_confirmed_paid", entry.is_confirmed_paid is True)
    check("C SECURITY_BOUNTY", OpportunityType.SECURITY_BOUNTY in entry.opportunity_types)
    check("C security outcome VERIFIED",
          entry.track_outcomes[TRACK_SECURITY].verification_status == VERIFICATION_VERIFIED)


# ── D. grant qualifies ───────────────────────────────────────────────────────

def test_D_grant_qualified():
    s, res, sink = run("D", FakeGitHub(grant=[repo_node(grants_md=GRANT_OPEN)]))
    check("D qualified == 1", len(res.qualified) == 1)
    entry = res.qualified[0]
    check("D is_confirmed_paid", entry.is_confirmed_paid is True)
    check("D DEVELOPER_GRANT", OpportunityType.DEVELOPER_GRANT in entry.opportunity_types)
    check("D grant outcome VERIFIED",
          entry.track_outcomes[TRACK_GRANT].verification_status == VERIFICATION_VERIFIED)


# ── E. AI-only paid_repo verdict cannot qualify ──────────────────────────────

def test_E_ai_only_paid_repo_cannot_qualify():
    gh = FakeGitHub(macro=[macro_target(bounty_policy="")])  # no BOUNTY.md policy
    ai = FakeAI(status=VERIFICATION_VERIFIED, legitimacy=10, confirmed_paid=True)
    s, res, sink = run("E", gh, ai=ai)
    check("E qualified == 0", len(res.qualified) == 0)
    check("E no sink record", sink == [])
    entry = s._canonical_entries[f"github:repo:{NODE}"]
    check("E paid outcome did not stay VERIFIED",
          entry.track_outcomes[TRACK_PAID_REPO].verification_status != VERIFICATION_VERIFIED)
    check("E not confirmed paid", entry.is_confirmed_paid is False)


# ── F. PROJECT_FUNDING only cannot qualify ───────────────────────────────────

def test_F_project_funding_only_not_qualified():
    s, res, sink = run("F", FakeGitHub(grant=[repo_node(grants_md=GRANT_RECEIVED)]))
    check("F qualified == 0", len(res.qualified) == 0)
    entry = s._canonical_entries[f"github:repo:{NODE}"]
    check("F grant NONE", entry.track_outcomes[TRACK_GRANT].verification_status == VERIFICATION_NONE)
    check("F PROJECT_FUNDING recorded", OpportunityType.PROJECT_FUNDING in entry.opportunity_types)
    check("F not payable", not any(is_payable_opportunity_type(t) for t in entry.opportunity_types))
    check("F no sink record", sink == [])


# ── G/H. legacy friendly data ────────────────────────────────────────────────

def test_G_legacy_friendly_plus_security_one_target():
    gh = FakeGitHub(friendly=[repo_node(readme=WELCOME, contributing=CONTRIB)],
                    security=[repo_node(readme=WELCOME, security_md=SEC_BOUNTY)])
    s, res, sink = run("G", gh, with_friendly=True)
    check("G one canonical target", len(s._canonical_entries) == 1)
    check("G qualified == 1", len(res.qualified) == 1)
    entry = res.qualified[0]
    check("G qualified via security not friendly",
          entry.track_outcomes[TRACK_SECURITY].verification_status == VERIFICATION_VERIFIED)
    check("G friendly outcome retained", TRACK_FRIENDLY_REPO in entry.track_outcomes)
    check("G one sink record", len(sink) == 1)


def test_H_legacy_friendly_only_not_qualified():
    gh = FakeGitHub(friendly=[repo_node(readme=WELCOME, contributing=CONTRIB)])
    s, res, sink = run("H", gh, with_friendly=True)
    check("H qualified == 0", len(res.qualified) == 0)
    check("H no sink record", sink == [])

    # Legacy friendly record (old sink/history shape) must still parse and must
    # not independently satisfy money qualification.
    legacy_outcome = TrackOutcome(
        track=TRACK_FRIENDLY_REPO, verification_status=VERIFICATION_VERIFIED,
        opportunity_types=[OpportunityType.FRIENDLY_ONLY], friendliness_score=9)
    check("H legacy friendly parses", legacy_outcome.track == TRACK_FRIENDLY_REPO)
    check("H legacy friendly not money-qualifying", is_qualifying_money_outcome(legacy_outcome) is False)


# ── I. security + grant + paid_repo NONE ─────────────────────────────────────

def test_I_three_money_tracks_one_target():
    gh = FakeGitHub(
        macro=[macro_target()],
        security=[repo_node(security_md=SEC_BOUNTY)],
        grant=[repo_node(grants_md=GRANT_OPEN)],
    )
    ai = FakeAI(status=VERIFICATION_NONE, legitimacy=0, confirmed_paid=False)
    s, res, sink = run("I", gh, ai=ai)
    check("I one target", len(res.qualified) == 1)
    entry = res.qualified[0]
    check("I money tracks retained",
          {TRACK_PAID_REPO, TRACK_SECURITY, TRACK_GRANT} <= set(entry.track_outcomes))
    check("I paid_repo NONE retained",
          entry.track_outcomes[TRACK_PAID_REPO].verification_status == VERIFICATION_NONE)
    check("I is_confirmed_paid", entry.is_confirmed_paid is True)
    check("I one sink record with three tracks",
          len(sink) == 1 and {TRACK_PAID_REPO, TRACK_SECURITY, TRACK_GRANT} <= set(sink[0]["track_outcomes"]))


# ── J/K. suspected money tracks do not qualify ───────────────────────────────

def test_J_security_suspected_only():
    s, res, sink = run("J", FakeGitHub(security=[repo_node(security_md=SEC_DISCLOSURE, homepage=None)]))
    check("J qualified == 0", len(res.qualified) == 0)
    check("J suspected == 1", len(res.suspected_review) == 1)
    check("J no sink", sink == [])


def test_K_grant_suspected_only():
    s, res, sink = run("K", FakeGitHub(grant=[repo_node(grants_md=GRANT_GENERIC)]))
    check("K qualified == 0", len(res.qualified) == 0)
    check("K no sink", sink == [])


def test_K2_platform_link_only_security_not_qualified():
    s, res, sink = run("K2", FakeGitHub(security=[repo_node(readme=SEC_PLATFORM, security_md="")]))
    check("K2 qualified == 0", len(res.qualified) == 0)
    entry = s._canonical_entries[f"github:repo:{NODE}"]
    check("K2 security SUSPECTED",
          entry.track_outcomes[TRACK_SECURITY].verification_status == VERIFICATION_SUSPECTED)


# ── N. two paid issues stay two targets ──────────────────────────────────────

def test_N_two_issues_two_targets():
    gh = FakeGitHub(paid=[issue_node(num=10), issue_node(num=20)])
    s, res, sink = run("N", gh)
    check("N two qualified targets", len(res.qualified) == 2)
    check("N two sink records", len(sink) == 2)
    check("N distinct issue targets", len({t.target for t in res.qualified}) == 2)


# ── O. one repo with paid_repo + security + grant is ONE target ──────────────

def test_O_multi_money_tracks_one_repo_target():
    gh = FakeGitHub(
        macro=[macro_target()],
        security=[repo_node(security_md=SEC_BOUNTY)],
        grant=[repo_node(grants_md=GRANT_OPEN)],
    )
    s, res, sink = run("O", gh)
    check("O one canonical entry", len(s._canonical_entries) == 1)
    check("O one qualified target", len(res.qualified) == 1)
    check("O one sink record", len(sink) == 1)
    entry = res.qualified[0]
    check("O entry_type repo", entry.entry_type == "repo")
    check("O all three money tracks", {TRACK_PAID_REPO, TRACK_SECURITY, TRACK_GRANT} <= set(entry.track_outcomes))
    check("O payable types include contributor+security+grant",
          {OpportunityType.CONTRIBUTOR_BOUNTY, OpportunityType.SECURITY_BOUNTY,
           OpportunityType.DEVELOPER_GRANT} <= set(entry.opportunity_types))


# ── P/Q. centralized qualification helpers ───────────────────────────────────

def test_P_reputation_cannot_satisfy_money_gate():
    honest = TrackOutcome(track=TRACK_FRIENDLY_REPO, verification_status=VERIFICATION_VERIFIED,
                          opportunity_types=[OpportunityType.FRIENDLY_ONLY], friendliness_score=9)
    check("P honest reputation outcome rejected", verify_money_track_outcome(honest) is False)

    falsified = TrackOutcome(track=TRACK_FRIENDLY_REPO, verification_status=VERIFICATION_VERIFIED,
                             opportunity_types=[OpportunityType.FRIENDLY_ONLY],
                             is_confirmed_paid=True, legitimacy_score=10)
    check("P falsified paid flag still rejected", is_qualifying_money_outcome(falsified) is False)


def test_Q_project_funding_cannot_satisfy_money_gate():
    funding_only = TrackOutcome(
        track=TRACK_GRANT, verification_status=VERIFICATION_VERIFIED,
        opportunity_types=[OpportunityType.PROJECT_FUNDING], is_confirmed_paid=True,
        legitimacy_score=9,
        evidences=[Evidence(evidence_type=EvidenceType.GRANT_PROGRAM.value,
                            source_kind="readme", extracted_claim="received a grant",
                            confidence=0.95, evidence_strength=EvidenceStrength.FIRST_PARTY,
                            supports_paid_claim=True, scope=EvidenceScope.GRANT)])
    check("Q PROJECT_FUNDING not payable", is_payable_opportunity_type(OpportunityType.PROJECT_FUNDING) is False)
    check("Q funding-only grant rejected", is_qualifying_money_outcome(funding_only) is False)
    check("Q payable set excludes friendly/funding",
          OpportunityType.FRIENDLY_ONLY not in PAYABLE_OPPORTUNITY_TYPES
          and OpportunityType.PROJECT_FUNDING not in PAYABLE_OPPORTUNITY_TYPES)


# ── R. paid_repo authority: AI verdict is not evidence ──────────────────────

def test_R_ai_verdict_evidence_is_not_authoritative():
    verdict_evidence = Evidence(
        evidence_type=EvidenceType.PAYOUT_POLICY.value, source_kind="verdict",
        extracted_claim="AI says this repo pays", confidence=0.95,
        evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
        supports_paid_claim=True, scope=EvidenceScope.PAID_REPO)
    check("R verdict evidence not authoritative",
          evidence_is_authoritative_for_track(verdict_evidence, TRACK_PAID_REPO) is False)

    outcome = TrackOutcome(track=TRACK_PAID_REPO, verification_status=VERIFICATION_VERIFIED,
                           opportunity_types=[OpportunityType.CONTRIBUTOR_BOUNTY],
                           is_confirmed_paid=True, legitimacy_score=10,
                           evidences=[verdict_evidence])
    check("R AI-only paid_repo outcome rejected", is_qualifying_money_outcome(outcome) is False)

    first_party = Evidence(
        evidence_type=EvidenceType.PAYOUT_POLICY.value, source_kind="bounty_md",
        extracted_claim="Contributors receive $500 cash per merged PR.", confidence=0.95,
        evidence_strength=EvidenceStrength.FIRST_PARTY,
        supports_paid_claim=True, scope=EvidenceScope.PAID_REPO)
    good = TrackOutcome(track=TRACK_PAID_REPO, verification_status=VERIFICATION_VERIFIED,
                        opportunity_types=[OpportunityType.CONTRIBUTOR_BOUNTY],
                        is_confirmed_paid=True, legitimacy_score=8, evidences=[first_party])
    check("R first-party BOUNTY.md accepted", is_qualifying_money_outcome(good) is True)


# ── S. paid_issue authority: random commenter cannot verify ──────────────────

def test_S_random_commenter_cannot_verify_issue():
    comment = {"author": {"login": "rando"}, "authorAssociation": "NONE",
               "body": "$500 reward for fixing this issue", "createdAt": NOW,
               "url": f"{REPO}/issues/1#c1"}
    node = issue_node(body="please fix this bug")
    node["comments"] = {"nodes": [comment]}
    s, res, sink = run("S", FakeGitHub(paid=[node]))
    check("S qualified == 0", len(res.qualified) == 0)
    entry = s._canonical_entries[f"github:issue:I_NODE_7"]
    check("S issue SUSPECTED",
          entry.track_outcomes[TRACK_PAID_ISSUE].verification_status == VERIFICATION_SUSPECTED)


# ── T. security authority ───────────────────────────────────────────────────

def test_T_security_authority_requirements():
    weak_disclosure = Evidence(
        evidence_type=EvidenceType.SECURITY_POLICY_PRESENT.value, source_kind="security_md",
        extracted_claim="Please report vulnerabilities privately.", confidence=0.8,
        evidence_strength=EvidenceStrength.FIRST_PARTY, scope=EvidenceScope.SECURITY)
    weak_link = Evidence(
        evidence_type=EvidenceType.PLATFORM_LINK.value, source_kind="readme",
        extracted_claim="https://hackerone.com/acme", confidence=0.75,
        evidence_strength=EvidenceStrength.FIRST_PARTY, scope=EvidenceScope.SECURITY)
    check("T disclosure not authoritative",
          evidence_is_authoritative_for_track(weak_disclosure, TRACK_SECURITY) is False)
    check("T platform link not authoritative",
          evidence_is_authoritative_for_track(weak_link, TRACK_SECURITY) is False)

    strong = Evidence(
        evidence_type=EvidenceType.SECURITY_BOUNTY_POLICY.value, source_kind="security_md",
        extracted_claim=SEC_BOUNTY, confidence=0.9,
        evidence_strength=EvidenceStrength.FIRST_PARTY,
        supports_paid_claim=True, scope=EvidenceScope.SECURITY)
    check("T first-party bounty policy authoritative",
          evidence_is_authoritative_for_track(strong, TRACK_SECURITY) is True)

    outcome = TrackOutcome(track=TRACK_SECURITY, verification_status=VERIFICATION_VERIFIED,
                           opportunity_types=[OpportunityType.SECURITY_BOUNTY],
                           is_confirmed_paid=True, legitimacy_score=8, evidences=[weak_link])
    check("T link-only security outcome rejected", is_qualifying_money_outcome(outcome) is False)


# ── U. grant authority ──────────────────────────────────────────────────────

def test_U_grant_authority_requirements():
    funding_yml = Evidence(
        evidence_type=EvidenceType.FUNDING_ONLY.value, source_kind="funding_yml",
        extracted_claim="FUNDING.yml present", confidence=0.9,
        evidence_strength=EvidenceStrength.FIRST_PARTY, scope=EvidenceScope.GRANT)
    generic = Evidence(
        evidence_type=EvidenceType.GRANT_PROGRAM.value, source_kind="readme",
        extracted_claim=GRANT_GENERIC, confidence=0.55,
        evidence_strength=EvidenceStrength.WEAK, scope=EvidenceScope.GRANT)
    check("U FUNDING.yml not authoritative",
          evidence_is_authoritative_for_track(funding_yml, TRACK_GRANT) is False)
    check("U weak generic grant not authoritative",
          evidence_is_authoritative_for_track(generic, TRACK_GRANT) is False)

    strong = Evidence(
        evidence_type=EvidenceType.GRANT_PROGRAM.value, source_kind="grants_md",
        extracted_claim=GRANT_OPEN, confidence=0.9,
        evidence_strength=EvidenceStrength.FIRST_PARTY,
        supports_paid_claim=True, scope=EvidenceScope.GRANT)
    check("U open grant program authoritative",
          evidence_is_authoritative_for_track(strong, TRACK_GRANT) is True)


def test_V_active_money_tracks_are_centralized():
    check("V active money tracks", ACTIVE_MONEY_TRACKS == frozenset(
        {TRACK_PAID_REPO, TRACK_PAID_ISSUE, TRACK_SECURITY, TRACK_GRANT}))
    check("V equals derived money tracks", ACTIVE_MONEY_TRACKS == MONEY_TRACK_NAMES)
    check("V friendly excluded", TRACK_FRIENDLY_REPO not in ACTIVE_MONEY_TRACKS)
    check("V friendly goal is reputation",
          TRACK_GOALS[TRACK_FRIENDLY_REPO] == TrackGoal.REPUTATION)


if __name__ == "__main__":
    test_L_default_registry_is_money_only()
    test_M_zero_friendly_cost_in_default_scan()
    test_M2_historical_friendly_coverage_is_preserved()
    test_A_friendly_only_not_qualified()
    test_B_paid_issue_qualified()
    test_C_security_qualified()
    test_D_grant_qualified()
    test_E_ai_only_paid_repo_cannot_qualify()
    test_F_project_funding_only_not_qualified()
    test_G_legacy_friendly_plus_security_one_target()
    test_H_legacy_friendly_only_not_qualified()
    test_I_three_money_tracks_one_target()
    test_J_security_suspected_only()
    test_K_grant_suspected_only()
    test_K2_platform_link_only_security_not_qualified()
    test_N_two_issues_two_targets()
    test_O_multi_money_tracks_one_repo_target()
    test_P_reputation_cannot_satisfy_money_gate()
    test_Q_project_funding_cannot_satisfy_money_gate()
    test_R_ai_verdict_evidence_is_not_authoritative()
    test_S_random_commenter_cannot_verify_issue()
    test_T_security_authority_requirements()
    test_U_grant_authority_requirements()
    test_V_active_money_tracks_are_centralized()
    print("ALL PHASE 4 MONEY-ONLY RUNTIME TESTS PASSED")
