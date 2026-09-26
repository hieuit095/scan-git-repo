"""Phase 3D tests: security-bounty + developer-grant tracks.

Sections:
  A-G   : cross-domain isolation (security vs friendly vs grant vs project funding)
  H-L   : multi-track aggregation (NONE retention, order independence, determinism)
  1-15  : production Scanner path (registry, channels, routing, history, coverage)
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
    CandidateUnion,
    DiscoveryContext,
    DiscoveryCoverageState,
    DeveloperGrantDiscoveryChannel,
    FriendlyRepositoryDiscoveryChannel,
    MacroRepositoryDiscoveryChannel,
    PaidIssueDiscoveryChannel,
    SecurityBountyDiscoveryChannel,
    build_friendly_repo_queries,
    build_grant_repo_queries,
    build_security_repo_queries,
    candidate_from_grant_node,
    candidate_from_repo_node,
    candidate_from_security_node,
    prefilter_candidate,
)
from friendly_repos import verify_friendly_repository
from grants import verify_developer_grant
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
    merge_track_outcome_maps,
    aggregate_track_outcomes,
    TRACK_FRIENDLY_REPO,
    TRACK_GRANT,
    TRACK_PAID_REPO,
    TRACK_SECURITY,
    TRACK_GOALS,
    TrackGoal,
    MONEY_TRACK_NAMES,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
)
from scanner import Scanner, _merge_sink_records, _coerce_outcome_map
from security_bounties import verify_security_bounty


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
REJECT = "We do not accept external pull requests."
SEC_BOUNTY = "Our bug bounty program pays eligible security vulnerabilities from $500 to $10,000."
SEC_UNPAID = "We do not offer monetary rewards. Reports are unpaid."
SEC_DISCLOSURE = "Please report vulnerabilities privately to security@example.com."
SEC_PLATFORM = "See https://hackerone.com/acme for our program."
GRANT_OPEN = "Developers may apply for grants between $5,000 and $50,000. Applications are open."
GRANT_CLOSED = "Grant applications are closed."
GRANT_RECEIVED = "This project received a $100,000 grant from the foundation."


# ── fixtures ──────────────────────────────────────────────────────────────────

def sec_node(readme="", security_md="", homepage=None, merged_prs=200, archived=False,
             node_id=NODE, url=REPO):
    return {
        "id": node_id, "url": url, "nameWithOwner": url.replace("https://github.com/", ""),
        "description": "security project", "homepageUrl": homepage,
        "stargazerCount": 100, "forkCount": 20, "updatedAt": NOW,
        "isArchived": archived, "isDisabled": False,
        "primaryLanguage": {"name": "Python"},
        "mergedPRs": {"totalCount": merged_prs}, "closed_prs": {"totalCount": 10},
        "readme_md": {"text": readme}, "readme_rst": {"text": ""},
        "security_md": {"text": security_md}, "security_github_md": {"text": ""},
    }


def grant_node(readme="", contributing="", governance="", grants_md="",
               merged_prs=200, archived=False, node_id=NODE, url=REPO):
    return {
        "id": node_id, "url": url, "nameWithOwner": url.replace("https://github.com/", ""),
        "description": "grant project", "homepageUrl": None,
        "stargazerCount": 100, "forkCount": 20, "updatedAt": NOW,
        "isArchived": archived, "isDisabled": False,
        "primaryLanguage": {"name": "Python"},
        "mergedPRs": {"totalCount": merged_prs}, "closed_prs": {"totalCount": 10},
        "readme_md": {"text": readme}, "readme_rst": {"text": ""},
        "contributing": {"text": contributing}, "governance": {"text": governance},
        "grants_md": {"text": grants_md},
    }


def friendly_node(readme=WELCOME, contributing=CONTRIB, merged_prs=200, archived=False):
    return {
        "id": NODE, "url": REPO, "nameWithOwner": "acme/project",
        "description": "friendly project", "stargazerCount": 100, "forkCount": 20,
        "updatedAt": NOW, "isArchived": archived, "isDisabled": False,
        "primaryLanguage": {"name": "Python"},
        "mergedPRs": {"totalCount": merged_prs}, "closed_prs": {"totalCount": 10},
        "readme_md": {"text": readme}, "contributing": {"text": contributing},
        "code_of_conduct": {"text": ""}, "governance": {"text": ""},
    }


class FakeSecurityClient:
    def __init__(self, nodes=None, has_next=True):
        self.nodes = nodes or []
        self.has_next = has_next
        self.calls = []

    def search_security_repositories(self, query_string, cursor=None, max_pages=None):
        self.calls.append({"query": query_string, "cursor": cursor})
        return {"nodes": self.nodes, "end_cursor": f"sec:{query_string[:20]}",
                "has_next_page": self.has_next, "total_found": len(self.nodes), "pages_fetched": 1}


class FakeGrantClient:
    def __init__(self, nodes=None, has_next=True):
        self.nodes = nodes or []
        self.has_next = has_next
        self.calls = []

    def search_grant_repositories(self, query_string, cursor=None, max_pages=None):
        self.calls.append({"query": query_string, "cursor": cursor})
        return {"nodes": self.nodes, "end_cursor": f"grant:{query_string[:20]}",
                "has_next_page": self.has_next, "total_found": len(self.nodes), "pages_fetched": 1}


class FakeFriendlyClient:
    def __init__(self, nodes=None, has_next=True):
        self.nodes = nodes or []
        self.has_next = has_next
        self.calls = []

    def search_friendly_repositories(self, query_string, cursor=None, max_pages=None):
        self.calls.append({"query": query_string, "cursor": cursor})
        return {"nodes": self.nodes, "end_cursor": f"fri:{query_string[:20]}",
                "has_next_page": self.has_next, "total_found": len(self.nodes), "pages_fetched": 1}


class FakeMacroClient:
    def __init__(self, targets=None):
        self.targets = targets or []
        self.calls = 0

    def search_macro_ecosystems(self, language, star_min, star_max, date_start, date_end):
        self.calls += 1
        return self.targets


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
            reasoning="fake verdict",
            requires_deep_review=self.status == VERIFICATION_SUSPECTED,
        ) for b in batch]


def macro_target(merged_prs=200):
    return MacroTargetData(
        repo_url=REPO, repo_name_with_owner="acme/project", repo_node_id=NODE,
        description="macro project", readme="macro project", stars=100,
        merged_prs=merged_prs, closed_prs=30, updated_at=NOW,
        has_bounty_md=True, bounty_policy="Contributors receive $500 cash per merged PR.")


def build_scanner(tmp, macro=None, friendly=None, security=None, grant=None, paid=None,
                  ai=None, **cfg):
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
    if security is not None:
        channels.append(SecurityBountyDiscoveryChannel(
            security, max_queries_per_run=len(build_security_repo_queries())))
    if grant is not None:
        channels.append(DeveloperGrantDiscoveryChannel(
            grant, max_queries_per_run=len(build_grant_repo_queries())))
    s.discovery_channels = channels
    s.ai_orchestrator = ai if ai is not None else FakeAI()
    return s


def read_sink(tmp):
    p = Path(tmp) / "target_repo.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def run(tmp_prefix, **kwargs):
    tmp = tempfile.mkdtemp(prefix=f"gitscan_3d_{tmp_prefix}_")
    try:
        s = build_scanner(tmp, **kwargs)
        res = s.run_scan()
        return s, res, read_sink(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── A. friendly welcome + unpaid security policy ─────────────────────────────

def test_A_unpaid_security_does_not_block_friendly():
    sec_cand = candidate_from_security_node(sec_node(readme=WELCOME, security_md=SEC_UNPAID),
                                            "security_policy_terms", "q")
    friend_cand = candidate_from_repo_node(friendly_node(), "contribution_signals", "q")
    union = CandidateUnion()
    union.extend([sec_cand, friend_cand])
    merged = union.values()[0]

    check("A friendly VERIFIED", verify_friendly_repository(merged).verification_status == VERIFICATION_VERIFIED)
    check("A security NONE", verify_security_bounty(merged).verification_status == VERIFICATION_NONE)
    sec_neg = [e for e in merged.evidences
               if e.evidence_type == EvidenceType.NEGATIVE_POLICY.value]
    check("A negative is SECURITY scoped", all(e.scope == EvidenceScope.SECURITY for e in sec_neg))


# ── B. friendly reject policy must not erase a security bounty ───────────────

def test_B_security_bounty_survives_friendly_reject():
    sec_cand = candidate_from_security_node(sec_node(readme=WELCOME, security_md=SEC_BOUNTY),
                                            "security_policy_terms", "q")
    friend_cand = candidate_from_repo_node(friendly_node(readme=WELCOME, contributing=REJECT),
                                           "contribution_signals", "q")
    union = CandidateUnion()
    union.extend([sec_cand, friend_cand])
    merged = union.values()[0]

    sec_res = verify_security_bounty(merged)
    check("B security VERIFIED", sec_res.verification_status == VERIFICATION_VERIFIED)
    check("B security confirmed paid", sec_res.is_confirmed_paid is True)
    check("B friendly NONE", verify_friendly_repository(merged).verification_status == VERIFICATION_NONE)


# ── C/D/E. grant semantics ───────────────────────────────────────────────────

def test_C_project_funding_is_not_a_grant():
    r = verify_developer_grant(candidate_from_grant_node(grant_node(readme=GRANT_RECEIVED),
                                                         "grant_application", "q"))
    check("C not VERIFIED", r.verification_status != VERIFICATION_VERIFIED)
    check("C not confirmed paid", r.is_confirmed_paid is False)
    check("C PROJECT_FUNDING", OpportunityType.PROJECT_FUNDING in r.opportunity_types)
    check("C no DEVELOPER_GRANT", OpportunityType.DEVELOPER_GRANT not in r.opportunity_types)


def test_D_open_grant_program_verified():
    r = verify_developer_grant(candidate_from_grant_node(grant_node(readme=GRANT_OPEN),
                                                         "grant_application", "q"))
    check("D VERIFIED", r.verification_status == VERIFICATION_VERIFIED)
    check("D DEVELOPER_GRANT", OpportunityType.DEVELOPER_GRANT in r.opportunity_types)
    check("D confirmed paid", r.is_confirmed_paid is True)


def test_E_closed_grant_is_none():
    r = verify_developer_grant(candidate_from_grant_node(grant_node(readme=GRANT_CLOSED),
                                                         "grant_application", "q"))
    check("E NONE", r.verification_status == VERIFICATION_NONE)
    check("E not confirmed paid", r.is_confirmed_paid is False)


# ── F/G. security disclosure vs platform link ────────────────────────────────

def test_F_security_md_alone_not_verified():
    cand = candidate_from_security_node(sec_node(security_md=SEC_DISCLOSURE),
                                        "security_files", "q")
    types = {e.evidence_type for e in cand.evidences}
    check("F SECURITY_POLICY_PRESENT", EvidenceType.SECURITY_POLICY_PRESENT.value in types)
    check("F no bounty policy", EvidenceType.SECURITY_BOUNTY_POLICY.value not in types)
    r = verify_security_bounty(cand)
    check("F not VERIFIED", r.verification_status != VERIFICATION_VERIFIED)
    check("F not confirmed paid", r.is_confirmed_paid is False)


def test_G_platform_link_only_suspected():
    r = verify_security_bounty(candidate_from_security_node(sec_node(readme=SEC_PLATFORM),
                                                            "platform_terms", "q"))
    check("G SUSPECTED", r.verification_status == VERIFICATION_SUSPECTED)
    check("G not confirmed paid", r.is_confirmed_paid is False)


# ── H. four tracks: security + grant + friendly VERIFIED, paid NONE ──────────

def test_H_four_tracks_one_target():
    ai = FakeAI(status=VERIFICATION_NONE, legitimacy=0, confirmed_paid=False)
    s, res, sink = run(
        "H",
        macro=FakeMacroClient([macro_target()]),
        friendly=FakeFriendlyClient([friendly_node()]),
        security=FakeSecurityClient([sec_node(readme=WELCOME, security_md=SEC_BOUNTY)]),
        grant=FakeGrantClient([grant_node(readme=GRANT_OPEN)]),
        ai=ai,
    )
    check("H one qualified target", len(res.qualified) == 1)
    entry = res.qualified[0]
    tracks = set(entry.track_outcomes)
    check("H all four tracks retained",
          tracks == {TRACK_FRIENDLY_REPO, TRACK_SECURITY, TRACK_GRANT, TRACK_PAID_REPO})
    check("H paid_repo NONE retained",
          entry.track_outcomes[TRACK_PAID_REPO].verification_status == VERIFICATION_NONE)
    check("H overall VERIFIED", entry.verification_status == VERIFICATION_VERIFIED)
    check("H is_confirmed_paid True", entry.is_confirmed_paid is True)
    check("H friendliness preserved", entry.friendliness_score > 0)
    check("H SECURITY_BOUNTY retained", OpportunityType.SECURITY_BOUNTY in entry.opportunity_types)
    check("H DEVELOPER_GRANT retained", OpportunityType.DEVELOPER_GRANT in entry.opportunity_types)
    check("H FRIENDLY_ONLY retained", OpportunityType.FRIENDLY_ONLY in entry.opportunity_types)
    check("H sink one record with four tracks",
          len(sink) == 1 and set(sink[0]["track_outcomes"]) == tracks)


# ── I. friendly VERIFIED + security SUSPECTED + grant NONE ───────────────────

def test_I_verified_plus_suspected_plus_none():
    s, res, sink = run(
        "I",
        friendly=FakeFriendlyClient([friendly_node()]),
        security=FakeSecurityClient([sec_node(readme=SEC_PLATFORM)]),
        grant=FakeGrantClient([grant_node(readme=GRANT_CLOSED)]),
    )
    # Phase 4: friendly VERIFIED no longer qualifies (money-only runtime); the
    # security SUSPECTED track keeps the target in review.
    check("I not qualified (money-only)", len(res.qualified) == 0)
    check("I suspected", len(res.suspected_review) == 1)
    entry = res.suspected_review[0]
    check("I friendly VERIFIED",
          entry.track_outcomes[TRACK_FRIENDLY_REPO].verification_status == VERIFICATION_VERIFIED)
    check("I security SUSPECTED",
          entry.track_outcomes[TRACK_SECURITY].verification_status == VERIFICATION_SUSPECTED)
    check("I grant NONE",
          entry.track_outcomes[TRACK_GRANT].verification_status == VERIFICATION_NONE)
    check("I overall VERIFIED", entry.verification_status == VERIFICATION_VERIFIED)
    check("I requires_deep_review True", entry.requires_deep_review is True)
    check("I not confirmed paid", entry.is_confirmed_paid is False)


# ── J. every evaluated NONE track is retained ────────────────────────────────

def test_J_none_track_outcomes_retained():
    s, res, sink = run(
        "J",
        security=FakeSecurityClient([sec_node(security_md=SEC_UNPAID)]),
        grant=FakeGrantClient([grant_node(readme=GRANT_CLOSED)]),
    )
    # Nothing qualifies, but both tracks were evaluated and must persist on history.
    cid = f"github:repo:{NODE}"
    check("J security history recorded", f"{TRACK_SECURITY}:{cid}" in s._scanned_history)
    check("J grant history recorded", f"{TRACK_GRANT}:{cid}" in s._scanned_history)

    cand = candidate_from_security_node(sec_node(security_md=SEC_UNPAID), "f", "q")
    entry = s._apply_track_outcomes(cand, {TRACK_SECURITY: TrackOutcome(
        track=TRACK_SECURITY, verification_status=VERIFICATION_NONE, reasoning="unpaid")})
    check("J NONE outcome retained after aggregation",
          entry.track_outcomes[TRACK_SECURITY].verification_status == VERIFICATION_NONE)


# ── K/L. order independence + deterministic equal-time merge ─────────────────

def _outcome(track, status, **kw):
    return TrackOutcome(track=track, verification_status=status, evaluated_at=NOW, **kw)


def test_K_reverse_order_equivalent():
    friendly = _outcome(TRACK_FRIENDLY_REPO, VERIFICATION_VERIFIED,
                        opportunity_types=[OpportunityType.FRIENDLY_ONLY], friendliness_score=8)
    security = _outcome(TRACK_SECURITY, VERIFICATION_VERIFIED, is_confirmed_paid=True,
                        legitimacy_score=8, opportunity_types=[OpportunityType.SECURITY_BOUNTY])

    fwd = aggregate_track_outcomes(merge_track_outcome_maps({TRACK_FRIENDLY_REPO: friendly}, {TRACK_SECURITY: security}))
    rev = aggregate_track_outcomes(merge_track_outcome_maps({TRACK_SECURITY: security}, {TRACK_FRIENDLY_REPO: friendly}))
    for key in ("verification_status", "is_confirmed_paid", "friendliness_score", "requires_deep_review"):
        check(f"K equivalent {key}", fwd[key] == rev[key])
    check("K types equal", set(fwd["opportunity_types"]) == set(rev["opportunity_types"]))


def test_L_equal_time_same_track_merge_deterministic():
    a = _outcome(TRACK_SECURITY, VERIFICATION_VERIFIED, legitimacy_score=8,
                 is_confirmed_paid=True, reasoning="alpha")
    b = _outcome(TRACK_SECURITY, VERIFICATION_SUSPECTED, legitimacy_score=2, reasoning="beta")
    ab = merge_track_outcome_maps({TRACK_SECURITY: a}, {TRACK_SECURITY: b})[TRACK_SECURITY]
    ba = merge_track_outcome_maps({TRACK_SECURITY: b}, {TRACK_SECURITY: a})[TRACK_SECURITY]
    check("L deterministic status", ab.verification_status == ba.verification_status)
    check("L deterministic reasoning", ab.reasoning == ba.reasoning)
    check("L strongest wins", ab.verification_status == VERIFICATION_VERIFIED)


# ── 1-15. production path ────────────────────────────────────────────────────

def test_P1_registry_has_four_money_channels():
    tmp = tempfile.mkdtemp(prefix="gitscan_3d_p1_")
    try:
        s = Scanner(make_config(output_dir=tmp))
        names = [c.name for c in s.discovery_channels]
        # Phase 4: money-only production registry (friendly_repository dormant).
        check("P1 four money channels", names == [
            "macro_repository", "paid_issue", "security_bounty", "developer_grant"])
        check("P1 friendly not in registry", "friendly_repository" not in names)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_P2_security_graphql_to_candidate():
    ch = SecurityBountyDiscoveryChannel(FakeSecurityClient([sec_node(security_md=SEC_BOUNTY)]),
                                        max_queries_per_run=1)
    b = ch.discover(DiscoveryContext(channel_name="security_bounty", query_family="security_bounty_search"))
    check("P2 one candidate", len(b.candidates) == 1)
    c = b.candidates[0]
    check("P2 kind REPO", c.candidate_kind == CandidateKind.REPO)
    check("P2 canonical id", c.canonical_id == f"github:repo:{NODE}")
    check("P2 security provenance", c.discovery_provenance[0].channel == "security_bounty")


def test_P3_grant_graphql_to_candidate():
    ch = DeveloperGrantDiscoveryChannel(FakeGrantClient([grant_node(readme=GRANT_OPEN)]),
                                        max_queries_per_run=1)
    b = ch.discover(DiscoveryContext(channel_name="developer_grant", query_family="developer_grant_search"))
    check("P3 one candidate", len(b.candidates) == 1)
    check("P3 canonical id", b.candidates[0].canonical_id == f"github:repo:{NODE}")
    check("P3 grant provenance", b.candidates[0].discovery_provenance[0].channel == "developer_grant")


def test_P4_P5_verifiers_reach_track_outcomes():
    s, res, sink = run(
        "P45",
        security=FakeSecurityClient([sec_node(security_md=SEC_BOUNTY)]),
        grant=FakeGrantClient([grant_node(readme=GRANT_OPEN)]),
    )
    check("P4/P5 one target", len(res.qualified) == 1)
    entry = res.qualified[0]
    check("P4 security outcome VERIFIED",
          entry.track_outcomes[TRACK_SECURITY].verification_status == VERIFICATION_VERIFIED)
    check("P5 grant outcome VERIFIED",
          entry.track_outcomes[TRACK_GRANT].verification_status == VERIFICATION_VERIFIED)
    check("P4/P5 confirmed paid", entry.is_confirmed_paid is True)


def test_P6_security_md_only_not_qualified():
    s, res, sink = run("P6", security=FakeSecurityClient([sec_node(security_md=SEC_DISCLOSURE)]))
    check("P6 not qualified", len(res.qualified) == 0)
    check("P6 suspected", len(res.suspected_review) == 1)
    check("P6 no sink", sink == [])


def test_P7_project_funding_not_grant():
    s, res, sink = run("P7", grant=FakeGrantClient([grant_node(readme=GRANT_RECEIVED)]))
    check("P7 not qualified", len(res.qualified) == 0)
    check("P7 no sink record", sink == [])


def test_P8_security_and_friendly_one_target():
    s, res, sink = run(
        "P8",
        friendly=FakeFriendlyClient([friendly_node()]),
        security=FakeSecurityClient([sec_node(readme=WELCOME, security_md=SEC_BOUNTY)]),
    )
    check("P8 one target", len(res.qualified) == 1)
    check("P8 one sink record", len(sink) == 1)
    check("P8 both tracks", set(res.qualified[0].track_outcomes) == {TRACK_FRIENDLY_REPO, TRACK_SECURITY})


def test_P9_grant_paid_friendly_one_target():
    s, res, sink = run(
        "P9",
        macro=FakeMacroClient([macro_target()]),
        friendly=FakeFriendlyClient([friendly_node()]),
        grant=FakeGrantClient([grant_node(readme=GRANT_OPEN)]),
    )
    check("P9 one target", len(res.qualified) == 1)
    check("P9 one sink record", len(sink) == 1)
    check("P9 three tracks",
          set(res.qualified[0].track_outcomes) == {TRACK_PAID_REPO, TRACK_FRIENDLY_REPO, TRACK_GRANT})


def test_P10_per_track_history():
    tmp = tempfile.mkdtemp(prefix="gitscan_3d_p10_")
    try:
        s = build_scanner(
            tmp,
            security=FakeSecurityClient([sec_node(security_md=SEC_BOUNTY)]),
            grant=FakeGrantClient([grant_node(readme=GRANT_OPEN)]),
        )
        cid = f"github:repo:{NODE}"
        s._scanned_history[f"{TRACK_SECURITY}:{cid}"] = {
            "verification_status": VERIFICATION_VERIFIED, "requires_deep_review": False,
            "last_scanned_at": NOW, "updated_at": NOW}
        res = s.run_scan()
        entry = res.qualified[0]
        check("P10 fresh security track skipped", TRACK_SECURITY not in entry.track_outcomes)
        check("P10 due grant track ran", TRACK_GRANT in entry.track_outcomes)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_P11_prefilter_isolation():
    sec_cand = candidate_from_security_node(sec_node(merged_prs=3), "f", "q")
    grant_cand = candidate_from_grant_node(grant_node(merged_prs=3), "f", "q")
    for label, cand, channel in (
        ("P11 security", sec_cand, "security_bounty"),
        ("P11 grant", grant_cand, "developer_grant"),
    ):
        passed, _ = prefilter_candidate(cand, channel=channel)
        check(f"{label} not blocked by PR threshold", passed is True)
        macro_passed, reason = prefilter_candidate(cand, channel="macro_repository")
        check(f"{label} macro prefilter would reject", macro_passed is False)
        check(f"{label} reason is PR threshold", "Low community activity" in reason)


def test_P12_cursor_persist_and_resume():
    for label, channel_cls, fake_cls, builder in (
        ("P12 security", SecurityBountyDiscoveryChannel, FakeSecurityClient, build_security_repo_queries),
        ("P12 grant", DeveloperGrantDiscoveryChannel, FakeGrantClient, build_grant_repo_queries),
    ):
        tmp = tempfile.mkdtemp(prefix=f"gitscan_3d_{label.split()[1]}_")
        try:
            cov_path = Path(tmp) / ".discovery_coverage.json"
            variants = len(builder())
            cov = DiscoveryCoverageState()
            ch = channel_cls(fake_cls(), max_queries_per_run=variants)
            ch.attach_coverage(cov)
            b1 = ch.discover(DiscoveryContext(channel_name=ch.name, query_family=ch.query_family))
            for p in b1.query_progress:
                cov.record_query_progress(ch.name, p)
            cov.save_to_file(cov_path)
            saved = {p.query: p.end_cursor for p in b1.query_progress}
            del ch, cov

            cov2 = DiscoveryCoverageState.load_from_file(cov_path)
            client2 = fake_cls()
            ch2 = channel_cls(client2, max_queries_per_run=variants)
            ch2.attach_coverage(cov2)
            ch2.discover(DiscoveryContext(channel_name=ch2.name, query_family=ch2.query_family))

            check(f"{label} variants resumed", len(client2.calls) == variants)
            check(f"{label} resumed saved cursors",
                  all(saved[c["query"]] == c["cursor"] for c in client2.calls))
            keys = [k for k in cov2.coverage_shards if k.startswith(ch2.name + "|")]
            check(f"{label} coverage keys", len(keys) == variants)
            check(f"{label} honest dimensions", all("|all|" in k for k in keys))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def test_P13_macro_sharder_unaffected():
    tmp = tempfile.mkdtemp(prefix="gitscan_3d_p13_")
    try:
        s = build_scanner(
            tmp,
            security=FakeSecurityClient([sec_node(security_md=SEC_BOUNTY)]),
            grant=FakeGrantClient([grant_node(readme=GRANT_OPEN)]),
        )
        seen = []
        orig = s.sharder.commit_and_advance
        s.sharder.commit_and_advance = lambda n: (seen.append(n), orig(n))[1]
        s.run_scan()
        check("P13 sharder saw only macro count (0)", seen and all(n == 0 for n in seen))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_P14_none_outcome_retained_on_sink():
    ai = FakeAI(status=VERIFICATION_NONE, legitimacy=0, confirmed_paid=False)
    s, res, sink = run(
        "P14",
        macro=FakeMacroClient([macro_target()]),
        security=FakeSecurityClient([sec_node(security_md=SEC_BOUNTY)]),
        ai=ai,
    )
    entry = res.qualified[0]
    check("P14 paid_repo NONE retained",
          entry.track_outcomes[TRACK_PAID_REPO].verification_status == VERIFICATION_NONE)
    check("P14 sink retains NONE track", TRACK_PAID_REPO in sink[0]["track_outcomes"])
    check("P14 security still confirms paid", entry.is_confirmed_paid is True)


def test_P15_no_macro_conversion_for_security_grant():
    tmp = tempfile.mkdtemp(prefix="gitscan_3d_p15_")
    try:
        s = build_scanner(
            tmp,
            security=FakeSecurityClient([sec_node(security_md=SEC_BOUNTY)]),
            grant=FakeGrantClient([grant_node(readme=GRANT_OPEN)]),
        )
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
        check("P15 no MacroTargetData conversion", converted == [])
        check("P15 one qualified target", len(res.qualified) == 1)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_P16_track_goal_semantics_centralized():
    check("P16 security is MONEY", TRACK_GOALS[TRACK_SECURITY] == TrackGoal.MONEY)
    check("P16 grant is MONEY", TRACK_GOALS[TRACK_GRANT] == TrackGoal.MONEY)
    check("P16 friendly is REPUTATION", TRACK_GOALS[TRACK_FRIENDLY_REPO] == TrackGoal.REPUTATION)
    check("P16 money tracks derived", {TRACK_SECURITY, TRACK_GRANT, TRACK_PAID_REPO} <= MONEY_TRACK_NAMES)
    sec_only = aggregate_track_outcomes({TRACK_SECURITY: _outcome(
        TRACK_SECURITY, VERIFICATION_VERIFIED, is_confirmed_paid=True, legitimacy_score=8)})
    check("P16 security confirms payment", sec_only["is_confirmed_paid"] is True)
    grant_only = aggregate_track_outcomes({TRACK_GRANT: _outcome(
        TRACK_GRANT, VERIFICATION_VERIFIED, is_confirmed_paid=True, legitimacy_score=8)})
    check("P16 grant confirms payment", grant_only["is_confirmed_paid"] is True)
    friendly_only = aggregate_track_outcomes({TRACK_FRIENDLY_REPO: _outcome(
        TRACK_FRIENDLY_REPO, VERIFICATION_VERIFIED, is_confirmed_paid=False, friendliness_score=7)})
    check("P16 friendly never confirms payment", friendly_only["is_confirmed_paid"] is False)


if __name__ == "__main__":
    test_A_unpaid_security_does_not_block_friendly()
    test_B_security_bounty_survives_friendly_reject()
    test_C_project_funding_is_not_a_grant()
    test_D_open_grant_program_verified()
    test_E_closed_grant_is_none()
    test_F_security_md_alone_not_verified()
    test_G_platform_link_only_suspected()
    test_H_four_tracks_one_target()
    test_I_verified_plus_suspected_plus_none()
    test_J_none_track_outcomes_retained()
    test_K_reverse_order_equivalent()
    test_L_equal_time_same_track_merge_deterministic()
    test_P1_registry_has_four_money_channels()
    test_P2_security_graphql_to_candidate()
    test_P3_grant_graphql_to_candidate()
    test_P4_P5_verifiers_reach_track_outcomes()
    test_P6_security_md_only_not_qualified()
    test_P7_project_funding_not_grant()
    test_P8_security_and_friendly_one_target()
    test_P9_grant_paid_friendly_one_target()
    test_P10_per_track_history()
    test_P11_prefilter_isolation()
    test_P12_cursor_persist_and_resume()
    test_P13_macro_sharder_unaffected()
    test_P14_none_outcome_retained_on_sink()
    test_P15_no_macro_conversion_for_security_grant()
    test_P16_track_goal_semantics_centralized()
    print("ALL PHASE 3D SECURITY/GRANT TESTS PASSED")
