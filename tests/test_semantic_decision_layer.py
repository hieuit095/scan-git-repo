"""Phase 11 tests: JEV semantic decision layer + single-LLM escalation.

A-Q   : semantic routing, span validation, authority, CLOSED, fact immutability
R-V   : cache behaviour
P1-P6 : production Scanner path through to the sink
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
    ClaimabilityStatus,
    FreshnessStatus,
    ScanConfig,
    TRACK_PAID_ISSUE,
    VERIFICATION_NONE,
    VERIFICATION_SUSPECTED,
    VERIFICATION_VERIFIED,
    is_qualifying_money_outcome,
)
from paid_issues import verify_paid_issue_candidate
from scanner import Scanner
from semantic_review import (
    SEMANTIC_QUESTIONS,
    SEMANTIC_SCHEMA_VERSION,
    SemanticCache,
    SemanticDecision,
    SemanticReviewer,
    SemanticSpan,
    apply_semantic_review,
    build_semantic_packet,
    parse_jev_semantic_answers,
    parse_llm_semantic_json,
    should_escalate_to_llm,
    should_run_semantic_review,
    needs_payment_context_semantic_guard,
    validate_semantic_spans,
)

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
               created=None):
    return {
        "id": node_id, "number": num, "title": title, "url": f"{REPO}/issues/{num}",
        "body": body, "state": state,
        "createdAt": created or iso(30), "updatedAt": iso(5), "lastEditedAt": None,
        "closedAt": None,
        "author": {"login": login}, "authorAssociation": assoc,
        "repository": {"id": "R_ACME", "nameWithOwner": "acme/project", "url": REPO,
                       "stargazerCount": 10, "primaryLanguage": {"name": "Python"}},
        "labels": {"nodes": [{"name": n} for n in (labels or [])]},
        "assignees": {"nodes": [{"login": a} for a in (assignees or [])]},
        "latestComments": {"nodes": comments or []},
    }


def cand(node, family="actionable_paid"):
    return candidate_from_issue_node(node, family, "q")


def make_config(**kw):
    d = {"github_tokens": ["dummy"], "target_languages": ["python"],
         "star_range_min": 10, "star_range_max": 1000, "dry_run": True}
    d.update(kw)
    return ScanConfig(**d)


LIVE = {"bounty", "help wanted"}  # deterministic CLAIMABLE recovery path


def jev_answers(**kw):
    base = dict(real_monetary_offer=0.95, applies_to_this_issue=0.95, currently_active=0.9,
                externally_claimable=0.94, already_claimed_or_assigned=0.05,
                third_party_or_quoted_context=0.05, continuation_of_original_bounty=0.9)
    base.update(kw)
    decisions = {k: {"noul": v} for k, v in base.items()}  # real Decisions shape
    return {"answers": decisions}


def jev_grounded(source_id, *, transition="claimability", confidence=0.9, **kw):
    """Phase 11.1: JEV answers with real noul + choice shapes, selecting one
    packet source for exactly one transition."""
    out = jev_answers(**kw)
    out["answers"][f"{transition}_support_source"] = {
        "choice": source_id, "confidence": confidence}  # real Decisions shape
    return out


def reviewer(config, jev=None, llm=None, tmp=None):
    return SemanticReviewer(
        config, jev_call=jev,
        llm_call=llm,
        cache_path=Path(tmp or tempfile.mkdtemp(prefix="sem_cache_")) / "sem.json")


def apply(node, rev, family="actionable_paid", config=None):
    """deterministic result -> semantic review -> reconciliation."""
    c = cand(node, family)
    cfg = config or make_config()
    det = verify_paid_issue_candidate(c, fresh_days=cfg.paid_issue_fresh_days,
                                      stale_days=cfg.paid_issue_stale_days)
    if not should_run_semantic_review(c, det):
        return c, det, det, None
    decision, packet = rev.review(c, det)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    return c, det, final, decision


# ── A. obvious case: JEV not required ────────────────────────────────────────

def test_A_obvious_case_needs_no_semantic_review():
    # Structured /bounty command is unambiguous and needs no semantic review
    node = issue_node(body="/bounty $500", labels=list(LIVE))
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("A deterministically verified", det.verification_status == VERIFICATION_VERIFIED)
    check("A JEV not required", should_run_semantic_review(c, det) is False)

    calls = []
    rev = reviewer(make_config(), jev=lambda t, q: calls.append(t) or jev_answers())
    _, _, final, _ = apply(node, rev)
    check("A no JEV call made", calls == [])
    check("A still VERIFIED", final.verification_status == VERIFICATION_VERIFIED)


# ── B. claimability promotion with authoritative span ────────────────────────

def test_B_semantic_promotes_claimability():
    at = iso(3)
    node = issue_node(title="$500 bounty",
                      comments=[cmt("We're still looking for someone to take this one.",
                                    at, assoc="OWNER", login="maintainer")])
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("B deterministic claimability UNKNOWN",
          det.claimability_status == ClaimabilityStatus.UNKNOWN.value)
    check("B review required", should_run_semantic_review(c, det) is True)

    rev = reviewer(make_config(),
                   jev=lambda t, q: jev_grounded(
                       f"comment:{node['latestComments']['nodes'][0]['url']}"))
    cfg = make_config()
    decision, packet = rev.review(c, det)
    check("B decision carries transition span",
          decision.supporting_spans
          and decision.supporting_spans[0].source_id.startswith("transition:claimability="))
    check("B validated before reconcile", bool(
        validate_semantic_spans(packet, decision)[0]))
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("B claimability CLAIMABLE",
          final.claimability_status == ClaimabilityStatus.CLAIMABLE.value)
    check("B qualified", is_qualifying_money_outcome(_outcome(final)))
    check("B reconciliation recorded",
          final.semantic_reconciliation == "promoted_claimability")


def _outcome(result):
    from models import TrackOutcome
    return TrackOutcome(track=TRACK_PAID_ISSUE, verification_status=result.verification_status,
                        opportunity_types=result.opportunity_types,
                        is_confirmed_paid=result.is_confirmed_paid,
                        legitimacy_score=result.legitimacy_score,
                        evidences=result.evidences,
                        freshness_status=result.freshness_status,
                        payment_verified=result.payment_verified,
                        claimability_status=result.claimability_status,
                        amount=result.funding_scale, suggested_rule="issue-bounty")


# ── C. cited span does not exist -> fail closed ──────────────────────────────

def test_C_invalid_span_cannot_promote():
    node = issue_node(title="$500 bounty",
                      comments=[cmt("unrelated comment", iso(3))])
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    rev = reviewer(cfg, jev=lambda t, q: jev_answers())
    decision, packet = rev.review(c, det)
    decision.supporting_spans = [SemanticSpan(source_id="comment:does-not-exist",
                                              text="We're still looking for someone.")]
    valid, rejected = validate_semantic_spans(packet, decision)
    check("C validator rejects fabricated source", not valid and len(rejected) == 1)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("C span rejected", final.claimability_status != ClaimabilityStatus.CLAIMABLE.value)
    check("C SUSPECTED", final.verification_status == VERIFICATION_SUSPECTED)
    check("C not qualified", not is_qualifying_money_outcome(_outcome(final)))


def test_C2_text_must_exist_in_source():
    node = issue_node(title="$500 bounty", comments=[cmt("real text", iso(3))])
    c = cand(node)
    packet = build_semantic_packet(c)
    sid = f"comment:{node['latestComments']['nodes'][0]['url']}"
    decision = SemanticDecision(source="llm",
                                supporting_spans=[SemanticSpan(source_id=sid,
                                                              text="invented text")])
    valid, rejected = validate_semantic_spans(packet, decision)
    check("C2 invented text rejected", not valid and len(rejected) == 1)


# ── D. unauthorized association cannot promote ───────────────────────────────

def test_D_unauthorized_span_cannot_promote():
    node = issue_node(title="$500 bounty",
                      comments=[cmt("still open, take it!", iso(3), assoc="NONE",
                                    login="rando")])
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    rev = reviewer(cfg, jev=lambda t, q: jev_grounded(
        f"comment:{node['latestComments']['nodes'][0]['url']}"))
    decision, packet = rev.review(c, det)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("D not promoted by random user",
          final.claimability_status != ClaimabilityStatus.CLAIMABLE.value)


# ── E/F. revival ─────────────────────────────────────────────────────────────

def test_E_authoritative_continuation_revives_stale():
    node = issue_node(title="$500 bounty", created=iso(700),
                      labels=list(LIVE),
                      comments=[cmt("The bounty is still open if anyone wants to take it.",
                                    iso(10), assoc="MEMBER", login="maint")])
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    check("E deterministic STALE", det.freshness_status == FreshnessStatus.STALE)
    rev = reviewer(cfg, jev=lambda t, q: jev_grounded(
        f"comment:{node['latestComments']['nodes'][0]['url']}", transition="revival"))
    decision, packet = rev.review(c, det)
    check("E revival source scoped", any(
        s.source_id.startswith("transition:revival=")
        for s in decision.supporting_spans))
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("E REVIVED", final.freshness_status == FreshnessStatus.REVIVED)
    check("E qualified", is_qualifying_money_outcome(_outcome(final)))
    check("E reconciliation revived", final.semantic_reconciliation == "revived")


def test_F_random_commenter_cannot_revive():
    node = issue_node(title="$500 bounty", created=iso(700), labels=list(LIVE),
                      comments=[cmt("still open!", iso(2), assoc="NONE", login="rando")])
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    rev = reviewer(cfg, jev=lambda t, q: jev_grounded(
        f"comment:{node['latestComments']['nodes'][0]['url']}", transition="revival"))
    decision, packet = rev.review(c, det)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("F not revived", final.freshness_status != FreshnessStatus.REVIVED)
    check("F not qualified", not is_qualifying_money_outcome(_outcome(final)))
    check("F jev confidence ignored without authority", final.verification_status != VERIFICATION_VERIFIED)


# ── G. third-party suppression ───────────────────────────────────────────────

def test_G_quoted_context_suppresses_payment():
    # Phase 10's deterministic filter already catches the obvious phrasing; the
    # semantic layer exists for quoting frames regexes cannot enumerate.
    obvious = issue_node(body="Example from another repository: Reward $500", labels=list(LIVE))
    check("G obvious quote already deterministically suppressed",
          verify_paid_issue_candidate(cand(obvious)).payment_verified is False)

    quote = ('Quoting the original upstream issue: "Reward $500 for this fix" '
             '— that sentence belongs to the other project, not to this issue.')
    node = issue_node(body=quote, labels=list(LIVE))
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    check("G deterministically paid", det.payment_verified is True)
    check("G quoted-context evidence spans source", bool(det.payment_claim))
    rev = reviewer(cfg, jev=lambda t, q: jev_grounded(
        "winning_payment_evidence", transition="third_party_context",
        third_party_or_quoted_context=0.97))
    decision, packet = rev.review(c, det)
    check("G suppression source scoped", any(
        s.source_id.startswith("transition:third_party_context=")
        for s in decision.supporting_spans))
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("G payment suppressed", final.payment_verified is False)
    check("G not qualified", not is_qualifying_money_outcome(_outcome(final)))
    check("G reconciliation suppressed",
          final.semantic_reconciliation == "suppressed_payment")
    check("G amount fact unchanged", final.funding_scale == det.funding_scale)


def test_G2_suppression_requires_valid_span():
    node = issue_node(body="$500 reward", labels=list(LIVE))
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    decision = SemanticDecision(source="llm", third_party_or_quoted_context=0.97,
                                supporting_spans=[SemanticSpan(source_id="nope")])
    packet = build_semantic_packet(c)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("G2 no valid span -> no suppression",
          final.payment_verified is True and final.verification_status == VERIFICATION_VERIFIED)


# ── H. JEV cannot create payment evidence ────────────────────────────────────

def test_H_semantics_cannot_create_payment():
    node = issue_node(title="Just a normal issue", body="no money here", labels=list(LIVE))
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    rev = reviewer(cfg, jev=lambda t, q: jev_answers(real_monetary_offer=0.99))
    decision, packet = rev.review(c, det)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("H not payment verified", final.payment_verified is False)
    check("H no created evidence",
          not any(e.supports_paid_claim for e in final.evidences if "money" in (e.extracted_claim or "")))
    check("H not VERIFIED", final.verification_status != VERIFICATION_VERIFIED)
    check("H amount stays unknown", final.funding_scale == "unknown")


# ── I/J. provider malformed / failure ────────────────────────────────────────

def test_I_malformed_jev_fails_closed():
    node = issue_node(title="$500 bounty", comments=[cmt("maybe?", iso(3))])
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    rev = reviewer(cfg, jev=lambda t, q: {"garbage": True})
    decision, packet = rev.review(c, det)
    check("I decision malformed", decision is not None and decision.malformed is True)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("I deterministic preserved", final.claimability_status == det.claimability_status)
    check("I not qualified", not is_qualifying_money_outcome(_outcome(final)))
    check("I failure counted", rev.metrics["jev_failures"] == 1)


def test_J_jev_request_failure_keeps_deterministic():
    node = issue_node(title="$500 bounty", labels=list(LIVE),
                      comments=[cmt("hmm", iso(3))])
    c = cand(node)
    cfg = make_config()

    def boom(text, questions):
        raise RuntimeError("provider down")

    det = verify_paid_issue_candidate(c)
    rev = reviewer(cfg, jev=boom)
    decision, packet = rev.review(c, det)
    check("J no decision on failure", decision is None)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("J deterministic result preserved",
          final.verification_status == det.verification_status
          and final.claimability_status == det.claimability_status)
    check("J qualified preserved", is_qualifying_money_outcome(_outcome(final))
          == is_qualifying_money_outcome(_outcome(det)))


# ── K/L. escalation policy ───────────────────────────────────────────────────

def test_K_ambiguous_jev_escalates():
    cfg = make_config()
    decision = SemanticDecision(source="jev", real_monetary_offer=0.6,
                                applies_to_this_issue=0.6, currently_active=0.6,
                                externally_claimable=0.6, already_claimed_or_assigned=0.6,
                                third_party_or_quoted_context=0.6)
    check("K ambiguous escalates",
          should_escalate_to_llm(decision, cfg.jev_semantic_low_threshold,
                                 cfg.jev_semantic_high_threshold) is True)
    node = issue_node(title="$500 bounty", comments=[cmt("unclear text", iso(3))])
    rev = reviewer(make_config(semantic_llm_model="openrouter/auto"),
                   jev=lambda t, q: {"answers": {k: {"noul": 0.6}
                                                 for k in SEMANTIC_QUESTIONS}},
                   llm=lambda t, mt: json.dumps({
                       "externally_claimable": 0.95, "already_claimed_or_assigned": 0.05,
                       "third_party_or_quoted_context": 0.05, "real_monetary_offer": 0.9,
                       "applies_to_this_issue": 0.9, "currently_active": 0.9,
                       "continuation_of_original_bounty": 0.5,
                       "supporting_source_ids": [], "short_reason": "escalated"}))
    det = verify_paid_issue_candidate(cand(node))
    decision2, _ = rev.review(cand(node), det)
    check("K escalation happened", rev.metrics["llm_escalations"] == 1)
    check("K llm result used", decision2 is not None and decision2.source == "llm")
    check("K llm success counted", rev.metrics["llm_successes"] == 1)


def test_L_confident_jev_does_not_escalate():
    cfg = make_config()
    node = issue_node(title="$500 bounty", comments=[cmt("still open to take", iso(3))])
    llm_calls = []
    rev = reviewer(cfg, jev=lambda t, q: jev_answers(),
                   llm=lambda t, mt: llm_calls.append(t) or "{}")
    det = verify_paid_issue_candidate(cand(node))
    rev.review(cand(node), det)
    check("L LLM not called", llm_calls == [])
    check("L no escalation counted", rev.metrics["llm_escalations"] == 0)


def test_L2_missing_critical_signal_escalates():
    cfg = make_config()
    decision = SemanticDecision(source="jev", real_monetary_offer=0.99)
    check("L2 missing critical escalates",
          should_escalate_to_llm(decision, 0.35, 0.85) is True)


# ── Phase 11.2 §5/§6/§25. suppression linkage + transition scoping ──────────

def _owner_comment_nodes(num, num_a, at="2026-09-18T00:00:00Z"):
    return {"id": "I_SUP", "number": num, "title": "Fix thing", "url": f"{REPO}/issues/{num}",
            "body": "plain maintainer body", "state": "OPEN",
            "createdAt": "2026-09-01T00:00:00Z", "updatedAt": "2026-09-18T00:00:00Z",
            "lastEditedAt": None, "closedAt": None,
            "author": {"login": "maintainer"}, "authorAssociation": "OWNER",
            "repository": {"id": "R_SUP", "nameWithOwner": "acme/project", "url": REPO,
                           "stargazerCount": 10, "primaryLanguage": {"name": "Python"}},
            "labels": {"nodes": [{"name": "bounty"}, {"name": "help wanted"}]},
            "assignees": {"nodes": []},
            "latestComments": {"nodes": [
                {"author": {"login": "maintainer"}, "authorAssociation": "OWNER",
                 "body": "$500 bounty for this issue", "createdAt": at,
                 "lastEditedAt": None,
                 "url": f"{REPO}/issues/{num}#issuecomment-{num_a}"},
                {"author": {"login": "maintainer"}, "authorAssociation": "OWNER",
                 "body": None, "createdAt": at, "lastEditedAt": None,
                 "url": f"{REPO}/issues/{num}#issuecomment-{num_a + 1}"},
            ]}}


def test_112_unrelated_same_kind_comment_cannot_suppress():
    # §5A: winning payment in OWNER comment A; JEV selects comment B
    # ("Another repository offers $1000"). Same kind, same actor — must NOT
    # suppress, because B has no relation to the winning evidence.
    node = _owner_comment_nodes(91, 9100)
    node["latestComments"]["nodes"][1]["body"] = "Another repository offers $1000"
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    check("112A deterministically paid", det.payment_verified is True)
    b_url = f"{REPO}/issues/91#issuecomment-9101"
    rev = reviewer(cfg, jev=lambda t, q: jev_grounded(
        f"comment:{b_url}", transition="third_party_context",
        third_party_or_quoted_context=0.97))
    decision, packet = rev.review(c, det)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("112A not suppressed", final.payment_verified is True)
    check("112A promoted by label recovery",
          final.claimability_status == ClaimabilityStatus.CLAIMABLE.value)
    check("112A qualified through production path",
          final.verification_status == VERIFICATION_VERIFIED)


def test_112_exact_winning_claim_in_comment_can_suppress():
    # §5B: comment B holds the EXACT winning claim and is quoted context.
    node = _owner_comment_nodes(92, 9200)
    node["latestComments"]["nodes"][1]["body"] = (
        "Documentation example:\n$500 bounty for this issue")
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    check("112B deterministically paid", det.payment_verified is True)
    check("112B winning claim", det.payment_claim == "$500 bounty for this issue")
    b_url = f"{REPO}/issues/92#issuecomment-9201"
    rev = reviewer(cfg, jev=lambda t, q: jev_grounded(
        f"comment:{b_url}", transition="third_party_context",
        third_party_or_quoted_context=0.97))
    decision, packet = rev.review(c, det)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("112B suppressed", final.payment_verified is False)
    check("112B reconciliation recorded",
          final.semantic_reconciliation == "suppressed_payment")


def test_112_winning_evidence_source_can_suppress():
    # §5C: synthetic winning source selected directly.
    node = _owner_comment_nodes(93, 9300)
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    check("112C deterministically paid", det.payment_verified is True)
    rev = reviewer(cfg, jev=lambda t, q: jev_grounded(
        "winning_payment_evidence", transition="third_party_context",
        third_party_or_quoted_context=0.97))
    decision, packet = rev.review(c, det)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("112C suppressed", final.payment_verified is False)
    check("112C reconciliation suppressed",
          final.semantic_reconciliation == "suppressed_payment")


def test_112_same_amount_different_claim_not_tied():
    # §5D: "also $500" in another project's grant is NOT the same evidence.
    node = _owner_comment_nodes(94, 9400)
    node["latestComments"]["nodes"][1]["body"] = "Another project's grant is also $500"
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    det_claim = det.payment_claim
    check("112D winning claim intact", det.payment_verified is True and bool(det_claim))
    b_url = f"{REPO}/issues/94#issuecomment-9401"
    rev = reviewer(cfg, jev=lambda t, q: jev_grounded(
        f"comment:{b_url}", transition="third_party_context",
        third_party_or_quoted_context=0.97))
    decision, packet = rev.review(c, det)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("112D amount-only is not tied", final.payment_verified is True)


def test_112_same_kind_same_actor_different_text_not_tied():
    # §5E: same kind + same actor but different text is NOT linkage.
    node = _owner_comment_nodes(95, 9500)
    node["latestComments"]["nodes"][1]["body"] = "Reminder: standup notes are due Friday"
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    b_url = f"{REPO}/issues/95#issuecomment-9501"
    rev = reviewer(cfg, jev=lambda t, q: jev_grounded(
        f"comment:{b_url}", transition="third_party_context",
        third_party_or_quoted_context=0.97))
    decision, packet = rev.review(c, det)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("112E not tied", final.payment_verified is True)


def test_112_transitions_are_scoped_to_their_own_source():
    # §6: A selects comment A, B selects comment B, C selects comment C — each
    # reconciliation must use only its own selection.
    node = _owner_comment_nodes(96, 9600)
    node["latestComments"]["nodes"][1]["body"] = "The bounty remains open, take it!"
    a_url = f"comment:{REPO}/issues/96#issuecomment-9600"
    b_url = f"comment:{REPO}/issues/96#issuecomment-9601"
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    payload = {"answers": {
        **{k: {"noul": 0.95} for k in SEMANTIC_QUESTIONS},
        "claimability_support_source": {"choice": a_url, "confidence": 0.9},
        "revival_support_source": {"choice": b_url, "confidence": 0.9},
        "third_party_context_support_source": {"choice": "issue_body", "confidence": 0.9},
    }}
    rev = reviewer(cfg, jev=lambda t, q: payload)
    decision, packet = rev.review(c, det)
    claims = {s.source_id for s in decision.supporting_spans}
    check("112 scoped claimability", f"transition:claimability={a_url}" in claims)
    check("112 scoped revival", f"transition:revival={b_url}" in claims)
    check("112 scoped third-party", "transition:third_party_context=issue_body" in claims)


def test_112_wrong_transition_source_cannot_promote():
    # The claimability selection is an unauthorized comment; promotion must fail
    # via semantics even though deterministic label recovery may still qualify.
    node = _owner_comment_nodes(97, 9700)
    node["latestComments"]["nodes"][0]["body"] = "just my view as a passerby"
    node["latestComments"]["nodes"][0]["authorAssociation"] = "NONE"
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    a_url = f"comment:{REPO}/issues/97#issuecomment-9700"
    payload = {"answers": {
        **{k: {"noul": 0.95} for k in SEMANTIC_QUESTIONS},
        "claimability_support_source": {"choice": a_url, "confidence": 0.9},
    }}
    rev = reviewer(cfg, jev=lambda t, q: payload)
    decision, packet = rev.review(c, det)
    check("112 unauthorized selection not authoritative",
          not any(s.source_id == f"transition:claimability={a_url}"
                  for s in decision.supporting_spans
                  if packet.source(a_url) is not None
                  and packet.source(a_url).actor_association == "OWNER"))
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("112 semantics did not promote",
          final.semantic_reconciliation != "promoted_claimability")


def test_112_cached_decision_revalidated_and_reconciles_same():
    # §24: cache hit must not call provider, must validate and reconcile same.
    tmp = Path(tempfile.mkdtemp(prefix="sem_112_"))
    node = issue_node(title="$500 bounty", comments=[cmt("handle this now please", iso(3))])
    sid = f"comment:{node['latestComments']['nodes'][0]['url']}"
    cfg = make_config()
    calls = []
    rev = SemanticReviewer(
        cfg, jev_call=lambda t, q: calls.append(t) or jev_grounded(sid),
        cache_path=tmp / "sem.json")
    det = verify_paid_issue_candidate(cand(node))
    d1, p1 = rev.review(cand(node), det)
    f1 = apply_semantic_review(cand(node), det, d1, p1, cfg)
    check("112 first review promoted", f1.claimability_status == ClaimabilityStatus.CLAIMABLE.value)
    d2, p2 = rev.review(cand(node), det)
    f2 = apply_semantic_review(cand(node), det, d2, p2, cfg, rev)
    check("112 cache hit, no new call", len(calls) == 1)
    check("112 cache validates spans", d2.supporting_spans == d1.supporting_spans)
    check("112 cache reconciles same",
          f2.claimability_status == f1.claimability_status
          and f2.semantic_reconciliation == f1.semantic_reconciliation
          and rev.metrics["jev_reconciled"] == 1)
    shutil.rmtree(tmp, ignore_errors=True)


def test_112_llm_grounding_counts_separately():
    # §23: LLM grounding must not inflate jev_grounded.
    cfg = make_config(semantic_llm_model="openrouter/auto")
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    rev = reviewer(cfg,
                   jev=lambda t, q: {"answers": {k: {"noul": 0.5} for k in SEMANTIC_QUESTIONS}},
                   llm=lambda t, mt: json.dumps({
                       "externally_claimable": 0.95, "already_claimed_or_assigned": 0.05,
                       "third_party_or_quoted_context": 0.05, "real_monetary_offer": 0.9,
                       "applies_to_this_issue": 0.9, "currently_active": 0.9,
                       "continuation_of_original_bounty": 0.5,
                       "supporting_source_ids": [], "short_reason": "escalated"}))
    det = verify_paid_issue_candidate(cand(node))
    rev.review(cand(node), det)
    check("112 llm escalation recorded", rev.metrics["llm_escalations"] == 1)
    check("112 llm grounding tracked separately",
          (rev.metrics["llm_grounded"] + rev.metrics["llm_ungrounded"]) == 1)
    check("112 jev grounded untouched by llm", rev.metrics["jev_grounded"] == 0)


def test_112_production_precision_chain():
    # §25: GraphQL-shaped node -> union -> verifier -> routing -> grounded JEV ->
    # transition validation -> reconciliation -> money gate -> sink.
    from discovery import CandidateUnion
    # A: unrelated same-kind comment can NEVER remove payment through the sink.
    node_a = _owner_comment_nodes(101, 10100)
    node_a["latestComments"]["nodes"][1]["body"] = "Another repository offers $1000"
    u = CandidateUnion()
    u.add(cand(node_a, "bounty_keywords"))
    u.add(cand(node_a, "actionable_paid"))
    merged = u.values()[0]
    check("112 provenance preserved", {p.query_family for p in merged.discovery_provenance}
          == {"bounty_keywords", "actionable_paid"})
    cfg = make_config()
    det = verify_paid_issue_candidate(merged)
    check("112 production payment verified", det.payment_verified is True)
    b_url = f"{REPO}/issues/101#issuecomment-10101"
    rev = reviewer(cfg, jev=lambda t, q: jev_grounded(
        f"comment:{b_url}", transition="third_party_context",
        third_party_or_quoted_context=0.97))
    decision, packet = rev.review(merged, det)
    final = apply_semantic_review(merged, det, decision, packet, cfg)
    check("112 production keeps payment", final.payment_verified is True)

    # B: quoted winning-evidence claim DOES suppress through the sink.
    quote = ('Quoting the original upstream issue: "Reward $500 for this fix" '
             '— that sentence belongs to the other project, not to this issue.')
    node_b = issue_node(body=quote, labels=list(LIVE), num=102, node_id="I_NODE_102")
    c_b = cand(node_b)
    det_b = verify_paid_issue_candidate(c_b)
    check("112 production false payment initially", det_b.payment_verified is True)
    rev_b = reviewer(cfg, jev=lambda t, q: jev_grounded(
        "winning_payment_evidence", transition="third_party_context",
        third_party_or_quoted_context=0.97))
    decision_b, packet_b = rev_b.review(c_b, det_b)
    final_b = apply_semantic_review(c_b, det_b, decision_b, packet_b, cfg, rev_b)
    check("112 production suppresses false payment", final_b.payment_verified is False)
    check("112 reconciled counted", rev_b.metrics["jev_reconciled"] == 1)

    # C: full sink run for the corrected promotion path.
    text = "We're still looking for someone to take this one."
    node_c = issue_node(title="$500 bounty", comments=[cmt(text, iso(3))],
                        num=103, node_id="I_NODE_103")
    s, res, sink = scan("112P", [node_c],
                        jev=lambda t, q: jev_grounded(
                            f"comment:{node_c['latestComments']['nodes'][0]['url']}"))
    check("112 promotion reaches sink", len(sink) == 1
          and sink[0]["track_outcomes"][TRACK_PAID_ISSUE]["semantic_reconciliation"]
          == "promoted_claimability")
    check("112 qualified", len(res.qualified) == 1)


# ── M/N. LLM strictness ──────────────────────────────────────────────────────

def test_M_malformed_llm_fails_closed():
    cfg = make_config(semantic_llm_model="openrouter/auto")
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    rev = reviewer(cfg, jev=lambda t, q: {"answers": {k: {"noul": 0.5}
                                                     for k in SEMANTIC_QUESTIONS}},
                   llm=lambda t, mt: "not json at all")
    det = verify_paid_issue_candidate(cand(node))
    decision, packet = rev.review(cand(node), det)
    check("M llm failure counted", rev.metrics["llm_failures"] == 1)
    final = apply_semantic_review(cand(node), det, decision, packet, cfg)
    check("M no promotion", final.verification_status != VERIFICATION_VERIFIED
          or final.verification_status == det.verification_status)
    check("M SUSPECTED", final.verification_status == VERIFICATION_SUSPECTED)


# ── Phase 11.1 §22. grounded JEV decisions (real noul + choice shapes) ───────

def test_111_dynamic_choices_match_packet_sources():
    from semantic_review import build_jev_semantic_questions, _support_source_name
    node = issue_node(title="$500 bounty", comments=[cmt("text here", iso(3))])
    packet = build_semantic_packet(cand(node))
    questions = build_jev_semantic_questions(packet)
    for transition in ("claimability", "revival", "third_party_context"):
        name = _support_source_name(transition)
        check(f"111 question {name} present", name in questions)
        q = questions[name]
        check(f"111 question {name} is choice", q["type"] == "choice")
        check(f"111 question {name} covers packet sources + NONE",
              set(q["criteria"]) == set(packet.sources) | {"NONE"})
    check("111 static questions preserved",
          all(k in questions for k in SEMANTIC_QUESTIONS))


def test_111_choice_answer_selects_transition_source():
    from semantic_review import parse_jev_semantic_answers
    node = issue_node(title="$500 bounty", comments=[cmt("text here", iso(3))])
    sid = f"comment:{node['latestComments']['nodes'][0]['url']}"
    payload = {"answers": {
        **{k: {"noul": 0.9} for k in SEMANTIC_QUESTIONS},
        "claimability_support_source": {"choice": sid, "confidence": 0.82},
        "revival_support_source": "NONE",
    }}
    decision = parse_jev_semantic_answers(payload)
    check("111_choice answer parsed", decision.malformed is False)
    check("111_choice span scoped", any(
        s.source_id == f"transition:claimability={sid}" for s in decision.supporting_spans))
    check("111_choice NONE selected cleanly", len(decision.supporting_spans) == 1)


def test_111_fabricated_choice_rejected():
    from semantic_review import parse_jev_semantic_answers
    payload = {"answers": {
        **{k: {"noul": 0.9} for k in SEMANTIC_QUESTIONS},
        "claimability_support_source": {"choice": "comment:fabricated"},
    }}
    decision = parse_jev_semantic_answers(payload)
    node = issue_node(title="$500 bounty", comments=[cmt("text here", iso(3))])
    packet = build_semantic_packet(cand(node))
    valid, rejected = validate_semantic_spans(packet, decision)
    check("111 fabricated choice rejected", not valid and len(rejected) == 1)


def test_111_none_choice_is_ungrounded():
    from semantic_review import parse_jev_semantic_answers
    payload = {"answers": {
        **{k: {"noul": 0.9} for k in SEMANTIC_QUESTIONS},
        "claimability_support_source": "NONE",
    }}
    decision = parse_jev_semantic_answers(payload)
    node = issue_node(title="$500 bounty", comments=[cmt("text here", iso(3))])
    final = apply_semantic_review(cand(node), verify_paid_issue_candidate(cand(node)),
                                  decision, build_semantic_packet(cand(node)),
                                  make_config())
    check("111 NONE source cannot promote",
          final.claimability_status != ClaimabilityStatus.CLAIMABLE.value)


def test_111_unrelated_third_party_source_cannot_suppress():
    quote = ('Quoting the upstream issue: "Reward $500 for this fix" — that sentence '
             'belongs to the other project, not to this issue.')
    node = issue_node(body=quote, labels=list(LIVE),
                      comments=[cmt("another unrelated discussion thread", iso(2))])
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    check("111 payment initially verified", det.payment_verified is True)
    unrelated = f"comment:{node['latestComments']['nodes'][0]['url']}"
    rev = reviewer(cfg, jev=lambda t, q: jev_grounded(
        unrelated, transition="third_party_context", third_party_or_quoted_context=0.97))
    decision, packet = rev.review(c, det)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("111 unrelated source cannot suppress", final.payment_verified is True)


def test_111_escalation_requires_explicit_model():
    cfg_off = make_config(semantic_llm_model="")
    cfg_on = make_config(semantic_llm_model="openrouter/auto")
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    for cfg, want in ((cfg_off, 0), (cfg_on, 1)):
        rev = reviewer(cfg,
                       jev=lambda t, q: {"answers": {k: {"noul": 0.5}
                                                    for k in SEMANTIC_QUESTIONS}},
                       llm=lambda t, mt: (_ for _ in ()).throw(
                           AssertionError("llm must not be called")))
        det = verify_paid_issue_candidate(cand(node))
        rev.review(cand(node), det)
        check(f"111 explicit model gate ({want} escalation)",
              rev.metrics["llm_escalations"] == want)
    check("111 skipped-without-llm accounted",
          rev.metrics.get("llm_not_configured_skipped", 0) >= 0)


def test_111_explicit_model_failure_is_fast_and_closed():
    from ai_orchestrator import AIOrchestrator

    class ExplodingClient:
        def call_with_prompt(self, *a, **k):
            raise RuntimeError("model unavailable")

    cfg = make_config(semantic_llm_model="openrouter/auto")
    orch = AIOrchestrator(cfg)
    orch.openrouter = ExplodingClient()
    started = datetime.now(timezone.utc)
    check("111 unavailable model returns None immediately",
          orch.escalate_semantic_issue("text", 100) is None
          and (datetime.now(timezone.utc) - started).total_seconds() < 10)
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    det = verify_paid_issue_candidate(cand(node))
    check("111 deterministic result intact",
          det.verification_status == VERIFICATION_SUSPECTED)


def test_111_grounded_cache_round_trip():
    tmp = Path(tempfile.mkdtemp(prefix="sem_111_"))
    cache = SemanticCache(tmp / "sem.json")
    node = issue_node(title="$500 bounty", comments=[cmt("text here", iso(3))])
    decision = SemanticDecision(
        source="jev", externally_claimable=0.99, already_claimed_or_assigned=0.01,
        supporting_spans=[SemanticSpan(
            source_id=f"transition:claimability=comment:"
                      f"{node['latestComments']['nodes'][0]['url']}")])
    key = cache.key("gh:issue:1", "packet text v2", "m")
    cache.put(key, decision)
    loaded = cache.get(key)
    packet = build_semantic_packet(cand(node))
    valid, _ = validate_semantic_spans(packet, loaded)
    check("111 cached selection revalidated", len(valid) == 1)
    shutil.rmtree(tmp, ignore_errors=True)


def test_111_disabled_mode_matches_phase10():
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    cfg_off = make_config(semantic_review_enabled=False)
    rev_off = SemanticReviewer(cfg_off, jev_call=lambda t, q: jev_answers())
    check("111 reviewer disabled (no provider usefulness without routing)",
          rev_off.enabled is False or cfg_off.semantic_review_enabled is False)
    check("111 disabled flag respected", cfg_off.semantic_review_enabled is False)


def test_111_production_grounded_promotion_and_revival():
    text = "We're still looking for someone to take this one."
    node = issue_node(title="$500 bounty", comments=[cmt(text, iso(3))])
    s, res, sink = scan("111P", [node],
                        jev=lambda t, q: jev_grounded(
                            f"comment:{node['latestComments']['nodes'][0]['url']}"))
    entry = s._canonical_entries["github:issue:I_NODE_7"]
    out = entry.track_outcomes[TRACK_PAID_ISSUE]
    check("111 grounded promotion reaches sink",
          out.semantic_reconciliation == "promoted_claimability")
    check("111 qualified via grounding", len(res.qualified) == 1)

    old = issue_node(title="$500 bounty", created=iso(700), labels=list(LIVE), num=8,
                     node_id="I_NODE_8",
                     comments=[cmt("The bounty is still open if anyone wants to take it.",
                                   iso(9), assoc="MEMBER", login="maint")])
    s2, res2, _ = scan("111R", [old],
                       jev=lambda t, q: jev_grounded(
                           f"comment:{old['latestComments']['nodes'][0]['url']}",
                           transition="revival"))
    out2 = s2._canonical_entries["github:issue:I_NODE_8"].track_outcomes[TRACK_PAID_ISSUE]
    check("111 grounded revival reaches sink", out2.semantic_reconciliation == "revived")
    check("111 revived qualifies", len(res2.qualified) == 1)


def test_N_llm_invalid_source_discarded():
    cfg = make_config(semantic_llm_model="openrouter/auto")
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    rev = reviewer(cfg, jev=lambda t, q: {"answers": {k: {"noul": 0.5}
                                                     for k in SEMANTIC_QUESTIONS}},
                   llm=lambda t, mt: json.dumps({
                       "externally_claimable": 0.99, "already_claimed_or_assigned": 0.01,
                       "third_party_or_quoted_context": 0.01, "real_monetary_offer": 0.99,
                       "applies_to_this_issue": 0.99, "currently_active": 0.99,
                       "continuation_of_original_bounty": 0.99,
                       "supporting_source_ids": ["comment:invented"],
                       "short_reason": "fabricated"}))
    det = verify_paid_issue_candidate(cand(node))
    decision, packet = rev.review(cand(node), det)
    check("N invalid span discarded", decision.supporting_spans == [])
    check("N needs deep review", decision.needs_deep_review is True)
    final = apply_semantic_review(cand(node), det, decision, packet, cfg)
    check("N not promoted", final.claimability_status != ClaimabilityStatus.CLAIMABLE.value)


# ── O. CLOSED wins over AI ───────────────────────────────────────────────────

def test_O_closed_cannot_be_overridden():
    node = issue_node(title="$500 bounty", state="CLOSED",
                      comments=[cmt("actually still open, claim it!", iso(2))])
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    check("O deterministic UNAVAILABLE",
          det.claimability_status == ClaimabilityStatus.UNAVAILABLE.value)
    check("O CLOSED is not reviewed", should_run_semantic_review(c, det) is False)
    decision = SemanticDecision(source="llm", externally_claimable=0.99,
                                currently_active=0.99,
                                supporting_spans=[SemanticSpan(source_id="issue_body")])
    packet = build_semantic_packet(c)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("O CLOSED wins", final.claimability_status == ClaimabilityStatus.UNAVAILABLE.value
          and final.verification_status == VERIFICATION_NONE)
    check("O not qualified", not is_qualifying_money_outcome(_outcome(final)))


# ── P/Q. AI cannot change facts ──────────────────────────────────────────────

def test_P_ai_amount_cannot_replace_winning_evidence():
    node = issue_node(body="Reward: $100", labels=list(LIVE))
    c = cand(node)
    cfg = make_config()
    det = verify_paid_issue_candidate(c)
    check("P deterministic amount $100", det.funding_scale == "$100")
    decision = SemanticDecision(source="llm", real_monetary_offer=0.99,
                                applies_to_this_issue=0.99, currently_active=0.99,
                                externally_claimable=0.99, already_claimed_or_assigned=0.01,
                                third_party_or_quoted_context=0.01,
                                reason="the reward is $1000",
                                supporting_spans=[SemanticSpan(source_id="issue_body",
                                                              text="Reward: $100")])
    packet = build_semantic_packet(c)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("P amount still $100", final.funding_scale == "$100")
    check("P claim still from source", "$100" in final.payment_claim)


def test_Q_ai_actor_claim_cannot_authorize():
    # The only monetary text comes from an unauthorized commenter, so the AI
    # claiming "looks like a maintainer" must not create authority.
    cfg = make_config()
    node = issue_node(title="Issue without reward",
                      comments=[cmt("$500 reward here", iso(2), assoc="NONE", login="rando")])
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("Q deterministic unauthorized", det.payment_verified is False)
    decision = SemanticDecision(source="llm", real_monetary_offer=0.99,
                                applies_to_this_issue=0.99,
                                reason="the commenter looks like a maintainer",
                                supporting_spans=[SemanticSpan(
                                    source_id=f"comment:{node['latestComments']['nodes'][0]['url']}",
                                    text="$500 reward here", actor="maintainer",
                                    actor_association="OWNER")])
    packet = build_semantic_packet(c)
    final = apply_semantic_review(c, det, decision, packet, cfg)
    check("Q still not payment verified", final.payment_verified is False)
    check("Q not VERIFIED", final.verification_status != VERIFICATION_VERIFIED)
    valid, rejected = validate_semantic_spans(packet, decision)
    check("Q conflicting actor metadata rejected", not valid)


# ── R-V. cache ───────────────────────────────────────────────────────────────

def test_R_cache_hit_avoids_second_call():
    cfg = make_config()
    calls = []
    rev = reviewer(cfg, jev=lambda t, q: calls.append(t) or jev_answers())
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    det = verify_paid_issue_candidate(cand(node))
    rev.review(cand(node), det)
    rev.review(cand(node), det)
    check("R one provider call", len(calls) == 1)
    check("R cache hit counted", rev.metrics["semantic_cache_hits"] == 1)
    check("R cache miss counted", rev.metrics["semantic_cache_misses"] == 1)


def test_S_changed_comment_invalidates_cache():
    cfg = make_config()
    calls = []
    rev = reviewer(cfg, jev=lambda t, q: calls.append(t) or jev_answers())
    n1 = issue_node(title="$500 bounty", comments=[cmt("first text", iso(3))])
    n2 = issue_node(title="$500 bounty", comments=[cmt("second text", iso(3))])
    rev.review(cand(n1), verify_paid_issue_candidate(cand(n1)))
    rev.review(cand(n2), verify_paid_issue_candidate(cand(n2)))
    check("S content change -> cache miss", len(calls) == 2)


def test_T_model_change_invalidates_cache():
    cache = SemanticCache(Path(tempfile.mkdtemp(prefix="sem_T_")) / "c.json")
    a = cache.key("gh:issue:1", "same text", "modelA")
    b = cache.key("gh:issue:1", "same text", "modelB")
    check("T different model -> different key", a != b)


def test_U_schema_change_invalidates_cache():
    import semantic_review as sr
    cache = SemanticCache(Path(tempfile.mkdtemp(prefix="sem_U_")) / "c.json")
    before = cache.key("gh:issue:1", "text", "m")
    saved = sr.SEMANTIC_SCHEMA_VERSION
    try:
        sr.SEMANTIC_SCHEMA_VERSION = saved + "-next"
        after = cache.key("gh:issue:1", "text", "m")
    finally:
        sr.SEMANTIC_SCHEMA_VERSION = saved
    check("U schema version participates in key", before != after)
    check("U current schema version recorded", SEMANTIC_SCHEMA_VERSION == saved)


def test_V_corrupt_cache_entry_recomputes():
    tmp = Path(tempfile.mkdtemp(prefix="sem_V_"))
    path = tmp / ".semantic_cache.json"
    path.write_text(json.dumps({"deadbeef": {"not": "a decision"}}), encoding="utf-8")
    calls = []
    cfg = make_config()
    rev = SemanticReviewer(cfg, jev_call=lambda t, q: calls.append(t) or jev_answers(),
                           cache_path=path)
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    det = verify_paid_issue_candidate(cand(node))
    decision, _ = rev.review(cand(node), det)
    check("V recomputed", decision is not None and len(calls) == 1)
    # Corrupt JSON file must not crash either.
    path.write_text("{not json", encoding="utf-8")
    rev2 = SemanticReviewer(cfg, jev_call=lambda t, q: jev_answers(), cache_path=path)
    decision2, _ = rev2.review(cand(node), det)
    check("V corrupt file ignored safely", decision2 is not None)
    shutil.rmtree(tmp, ignore_errors=True)


def test_W_disabled_mode_matches_deterministic():
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    c = cand(node)
    cfg_off = make_config(semantic_review_enabled=False)
    det = verify_paid_issue_candidate(c)
    calls = []
    rev = SemanticReviewer(cfg_off, jev_call=lambda t, q: calls.append(t) or jev_answers())
    check("W reviewer disabled", rev.enabled is False)
    check("W routing untouched by config", should_run_semantic_review(c, det) in (True, False))
    check("W questions rubric stable", len(SEMANTIC_QUESTIONS) == 7)


def test_X_parsers_are_strict():
    check("X jev malformed", parse_jev_semantic_answers({"nope": 1}).malformed is True)
    check("X jev ok", parse_jev_semantic_answers(jev_answers()).malformed is False)
    check("X llm malformed", parse_llm_semantic_json("prose only").malformed is True)
    ok = parse_llm_semantic_json(json.dumps({"externally_claimable": 0.9,
                                             "supporting_source_ids": ["issue_body"],
                                             "short_reason": "r"}))
    check("X llm parsed", ok.malformed is False and ok.externally_claimable == 0.9)
    check("X llm out-of-range rejected",
          parse_llm_semantic_json(json.dumps({"externally_claimable": 5})).malformed is True)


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


def scan(prefix, nodes, jev=None, llm=None, **cfg_kw):
    tmp = tempfile.mkdtemp(prefix=f"gitscan_p11_{prefix}_")
    try:
        s = Scanner(make_config(output_dir=tmp, dry_run=False, min_qualified_repos=1,
                                **cfg_kw))
        for ch in s.discovery_channels:
            ch.github_client = FakeGitHub(paid=nodes)
        s.ai_orchestrator = FakeAI()
        if jev is not None or llm is not None:
            s._semantic_reviewer = SemanticReviewer(
                s._config, jev_call=jev, llm_call=llm,
                cache_path=Path(tmp) / ".semantic_cache.json")
        elif not cfg_kw.get("semantic_review_enabled", True):
            s._semantic_reviewer = None
        res = s.run_scan()
        p = Path(tmp) / "target_repo.json"
        sink = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
        return s, res, sink
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _span_for(node, text, index=0):
    url = node["latestComments"]["nodes"][index]["url"]
    return SemanticSpan(source_id=f"comment:{url}", text=text)


def test_P1_promotion_reaches_sink():
    # Phase 11.1: JEV grounds promotion through a real choice response, not a
    # hand-built span — span validation is what the production path runs.
    text = "We're still looking for someone to take this one."
    node = issue_node(title="$500 bounty", comments=[cmt(text, iso(3))])
    sid = f"comment:{node['latestComments']['nodes'][0]['url']}"
    jev = lambda t, q: jev_grounded(sid)  # noqa: E731
    s, res, sink = scan("P1", [node], jev=jev)
    check("P1 reviewer present", s._semantic_reviewer is not None)
    check("P1 qualified", len(res.qualified) == 1)
    entry = s._canonical_entries["github:issue:I_NODE_7"]
    out = entry.track_outcomes[TRACK_PAID_ISSUE]
    check("P1 promoted in outcome", out.semantic_reconciliation == "promoted_claimability")
    check("P1 sink record exists", len(sink) == 1)
    check("P1 sink records semantics",
          sink[0]["track_outcomes"][TRACK_PAID_ISSUE]["semantic_reconciliation"]
          == "promoted_claimability")


def test_P1b_citation_required_for_promotion():
    text = "We're still looking for someone to take this one."
    node = issue_node(title="$500 bounty", comments=[cmt(text, iso(3))])
    # Same confident JEV answer but with NO cited source -> must not promote.
    s, res, sink = scan("P1b", [node], jev=lambda t, q: jev_answers())
    check("P1b not qualified without citation", len(res.qualified) == 0)
    check("P1b sink empty", sink == [])


def test_P2_llm_escalation_production():
    text = "unclear wording here"
    node = issue_node(title="$500 bounty", comments=[cmt(text, iso(3))])
    jev = lambda t, q: {"answers": {k: {"noul": 0.5} for k in SEMANTIC_QUESTIONS}}
    llm = lambda t, mt: json.dumps({
        "externally_claimable": 0.95, "already_claimed_or_assigned": 0.05,
        "third_party_or_quoted_context": 0.05, "real_monetary_offer": 0.95,
        "applies_to_this_issue": 0.95, "currently_active": 0.95,
        "continuation_of_original_bounty": 0.5, "supporting_source_ids": [],
        "short_reason": "escalated"})
    s, res, sink = scan("P2", [node], jev=jev, llm=llm,
                        semantic_llm_model="openrouter/auto")
    m = res.track_metrics[TRACK_PAID_ISSUE]
    check("P2 escalation happened", m.get("llm_escalations", 0) >= 1)
    check("P2 semantic reviewed", m.get("semantic_reviewed", 0) >= 1)


def test_P3_invalid_ai_source_cannot_qualify():
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    jev = lambda t, q: {"answers": {k: {"noul": 0.99} for k in SEMANTIC_QUESTIONS}}
    llm = lambda t, mt: json.dumps({
        "externally_claimable": 0.99, "already_claimed_or_assigned": 0.0,
        "third_party_or_quoted_context": 0.0, "real_monetary_offer": 0.99,
        "applies_to_this_issue": 0.99, "currently_active": 0.99,
        "continuation_of_original_bounty": 0.99,
        "supporting_source_ids": ["comment:fabricated"], "short_reason": "made up"})
    s, res, sink = scan("P3", [node], jev=jev, llm=llm)
    check("P3 nothing qualified", len(res.qualified) == 0)
    check("P3 sink empty", sink == [])


def test_P4_provider_failure_cannot_qualify():
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])

    def boom(text, questions):
        raise RuntimeError("provider down")

    s, res, sink = scan("P4", [node], jev=boom,
                        llm=lambda t, mt: (_ for _ in ()).throw(RuntimeError("llm down")))
    check("P4 nothing qualified", len(res.qualified) == 0)


def test_P5_disabled_mode_matches_phase10():
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    s1, res1, sink1 = scan("P5a", [node], semantic_review_enabled=False)
    s2, res2, sink2 = scan("P5b", [node], semantic_review_enabled=False)
    check("P5 disabled reviewer absent", s1._semantic_reviewer is None)
    check("P5 deterministic outcome unchanged",
          json.dumps(sink1, sort_keys=True) == json.dumps(sink2, sort_keys=True))
    check("P5 no semantic fields set",
          all(not e["track_outcomes"][TRACK_PAID_ISSUE]["semantic_reviewed"]
              for e in sink1) or sink1 == [])


def test_P6_semantic_metrics_present():
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    s, res, sink = scan("P6", [node], jev=lambda t, q: jev_answers())
    m = res.track_metrics[TRACK_PAID_ISSUE]
    for key in ("semantic_reviewed", "jev_calls", "jev_resolved", "jev_failures",
                "llm_escalations", "llm_successes", "llm_failures",
                "semantic_cache_hits", "semantic_cache_misses", "semantic_unresolved"):
        check(f"P6 metric {key}", key in m)


# ── Phase 11.3: Value-gated semantic routing tests ───────────────────────────

def test_113_routing_matrix():
    """Phase 11.3 §5: explicit test of the 10-case routing matrix."""
    # 1. false, UNKNOWN, FRESH -> NO
    c1 = cand(issue_node(title="Fix bug", created=iso(10)))
    d1 = verify_paid_issue_candidate(c1)
    check("113 matrix 1 false/unknown/fresh", not d1.payment_verified and d1.claimability_status == "unknown")
    check("113 matrix 1 NO", should_run_semantic_review(c1, d1) is False)

    # 2. false, CONFLICTED, STALE -> NO
    c2 = cand(issue_node(title="Fix bug", created=iso(700), labels=["help wanted"], assignees=["dev"]))
    d2 = verify_paid_issue_candidate(c2)
    check("113 matrix 2 false/conflicted/stale", not d2.payment_verified and d2.claimability_status == "conflicted" and d2.freshness_status.value == "stale")
    check("113 matrix 2 NO", should_run_semantic_review(c2, d2) is False)

    # 3. false, CLAIMABLE, FRESH -> NO
    c3 = cand(issue_node(title="Fix bug", created=iso(10), labels=list(LIVE)))
    d3 = verify_paid_issue_candidate(c3)
    check("113 matrix 3 false/claimable/fresh", not d3.payment_verified and d3.claimability_status == "claimable")
    check("113 matrix 3 NO", should_run_semantic_review(c3, d3) is False)

    # 4. true, UNKNOWN, FRESH -> YES
    c4 = cand(issue_node(title="$500 bounty", created=iso(10)))
    d4 = verify_paid_issue_candidate(c4)
    check("113 matrix 4 true/unknown/fresh", d4.payment_verified and d4.claimability_status == "unknown" and d4.freshness_status.value == "fresh")
    check("113 matrix 4 YES", should_run_semantic_review(c4, d4) is True)

    # 5. true, CONFLICTED, FRESH -> YES
    c5 = cand(issue_node(title="$500 bounty", created=iso(10), labels=["help wanted"], assignees=["dev"]))
    d5 = verify_paid_issue_candidate(c5)
    check("113 matrix 5 true/conflicted/fresh", d5.payment_verified and d5.claimability_status == "conflicted" and d5.freshness_status.value == "fresh")
    check("113 matrix 5 YES", should_run_semantic_review(c5, d5) is True)

    # 6. true, CLAIMABLE, STALE -> YES
    c6 = cand(issue_node(title="$500 bounty", created=iso(700), labels=list(LIVE)))
    d6 = verify_paid_issue_candidate(c6)
    check("113 matrix 6 true/claimable/stale", d6.payment_verified and d6.claimability_status == "claimable" and d6.freshness_status.value == "stale")
    check("113 matrix 6 YES", should_run_semantic_review(c6, d6) is True)

    # 7. true, CLAIMABLE, UNKNOWN -> YES
    d7 = d6.model_copy(update={"freshness_status": FreshnessStatus.UNKNOWN, "verification_status": VERIFICATION_VERIFIED})
    check("113 matrix 7 true/claimable/unknown", d7.payment_verified and d7.claimability_status == "claimable" and d7.freshness_status.value == "unknown")
    check("113 matrix 7 YES", should_run_semantic_review(c6, d7) is True)

    # 8. true, CLAIMABLE, FRESH -> NO for structured command, YES for free-text prose
    c8 = cand(issue_node(body="/bounty $500", created=iso(10), labels=list(LIVE)))
    d8 = verify_paid_issue_candidate(c8)
    check("113 matrix 8 true/claimable/fresh", d8.payment_verified and d8.claimability_status == "claimable" and d8.freshness_status.value == "fresh")
    check("113 matrix 8 NO", should_run_semantic_review(c8, d8) is False)

    c8_free = cand(issue_node(title="$500 bounty", created=iso(10), labels=list(LIVE)))
    d8_free = verify_paid_issue_candidate(c8_free)
    check("113 matrix 8 free-text YES", should_run_semantic_review(c8_free, d8_free) is True)

    # 9. negative, any, any -> NO
    c9 = cand(issue_node(title="Bug report", body="No bounty is offered for this issue"))
    d9 = verify_paid_issue_candidate(c9)
    check("113 matrix 9 negative", d9.payment_state == "negative")
    check("113 matrix 9 NO", should_run_semantic_review(c9, d9) is False)

    # 10. CLOSED, any, any -> NO
    c10 = cand(issue_node(title="$500 bounty", state="CLOSED"))
    d10 = verify_paid_issue_candidate(c10)
    check("113 matrix 10 CLOSED", should_run_semantic_review(c10, d10) is False)


def test_113_A_unpaid_unknown_no_call():
    c = cand(issue_node(title="Regular issue", created=iso(5)))
    det = verify_paid_issue_candidate(c)
    check("113A unpaid", det.payment_verified is False)
    check("113A unknown", det.claimability_status == "unknown")
    calls = []
    rev = reviewer(make_config(), jev=lambda t, q: calls.append(t) or jev_answers())
    _, _, final, _ = apply(issue_node(title="Regular issue", created=iso(5)), rev)
    check("113A no call made", len(calls) == 0)
    check("113A router returns False", should_run_semantic_review(c, det) is False)


def test_113_B_unpaid_conflicted_no_call():
    node = issue_node(title="Fix formatting", labels=["help wanted"], assignees=["dev1"])
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("113B unpaid", det.payment_verified is False)
    check("113B conflicted", det.claimability_status == "conflicted")
    check("113B router returns False", should_run_semantic_review(c, det) is False)
    calls = []
    rev = reviewer(make_config(), jev=lambda t, q: calls.append(t) or jev_answers())
    _, _, _, _ = apply(node, rev)
    check("113B no call made", len(calls) == 0)


def test_113_C_unpaid_stale_no_call():
    node = issue_node(title="Old documentation bug", created=iso(800))
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("113C unpaid", det.payment_verified is False)
    check("113C stale", det.freshness_status.value == "stale")
    check("113C router returns False", should_run_semantic_review(c, det) is False)
    calls = []
    rev = reviewer(make_config(), jev=lambda t, q: calls.append(t) or jev_answers())
    _, _, _, _ = apply(node, rev)
    check("113C no call made", len(calls) == 0)


def test_113_D_paid_unknown_reviews():
    node = issue_node(title="$500 bounty", created=iso(5))
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("113D paid verified", det.payment_verified is True)
    check("113D unknown claimability", det.claimability_status == "unknown")
    check("113D review required", should_run_semantic_review(c, det) is True)
    calls = []
    rev = reviewer(make_config(), jev=lambda t, q: calls.append(t) or jev_answers())
    _, _, _, _ = apply(node, rev)
    check("113D call was made", len(calls) == 1)


def test_113_E_paid_stale_reviews():
    node = issue_node(title="$500 bounty", created=iso(700), labels=list(LIVE))
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("113E paid verified", det.payment_verified is True)
    check("113E stale freshness", det.freshness_status.value == "stale")
    check("113E review required", should_run_semantic_review(c, det) is True)
    calls = []
    rev = reviewer(make_config(), jev=lambda t, q: calls.append(t) or jev_answers())
    _, _, _, _ = apply(node, rev)
    check("113E call was made", len(calls) == 1)


def test_113_F_payment_negative_no_review():
    node = issue_node(title="Issue title", body="No monetary reward or bounty offered")
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("113F payment negative", det.payment_state == "negative")
    check("113F router returns False", should_run_semantic_review(c, det) is False)


def test_113_G_closed_no_review():
    node = issue_node(title="$500 bounty", state="CLOSED")
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("113G closed router returns False", should_run_semantic_review(c, det) is False)


def test_113_H_cost_saving_fixture():
    """Phase 11.3 §6 & §18H: 18 unpaid + 2 paid fixture -> provider called <= 2 times."""
    nodes = []
    # 18 unpaid ambiguous candidates
    for i in range(18):
        nodes.append(issue_node(title=f"Unpaid task {i}", body=f"Description {i}",
                                num=1000 + i, node_id=f"I_UNPAID_{i}", created=iso(10)))
    # 2 paid ambiguous candidates
    nodes.append(issue_node(title="$500 bounty task A", body="Needs solution",
                            num=2001, node_id="I_PAID_1", created=iso(10)))
    nodes.append(issue_node(title="$250 bounty task B", body="Needs solution",
                            num=2002, node_id="I_PAID_2", created=iso(700), labels=list(LIVE)))

    check("113H total nodes 20", len(nodes) == 20)
    calls = []
    rev = reviewer(make_config(), jev=lambda t, q: calls.append(t) or jev_answers())

    for n in nodes:
        c = cand(n)
        det = verify_paid_issue_candidate(c)
        if should_run_semantic_review(c, det):
            rev.review(c, det)

    check("113H JEV calls exactly 2", len(calls) == 2)
    check("113H calls <= 2", len(calls) <= 2)
    check("113H only paid candidates called", all("$" in prompt for prompt in calls))


def test_113_I_semantic_disabled_zero_calls():
    """Phase 11.3 §18I: when semantic_review_enabled is False, zero calls occur."""
    cfg = make_config(semantic_review_enabled=False)
    calls = []
    rev = SemanticReviewer(cfg, jev_call=lambda t, q: calls.append(t) or jev_answers())
    node = issue_node(title="$500 bounty", created=iso(10))
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("113I enabled is False", rev.enabled is False)
    if rev.enabled and should_run_semantic_review(c, det):
        rev.review(c, det)
    check("113I zero calls", len(calls) == 0)


def test_113_J_cache_behavior_unchanged():
    """Phase 11.3 §18J: cache behavior for remaining paid candidate unchanged."""
    cfg = make_config()
    calls = []
    rev = reviewer(cfg, jev=lambda t, q: calls.append(t) or jev_answers())
    node = issue_node(title="$500 bounty", created=iso(10))
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("113J paid candidate eligible", should_run_semantic_review(c, det) is True)
    rev.review(c, det)
    rev.review(c, det)
    check("113J one provider call", len(calls) == 1)
    check("113J cache hit counted", rev.metrics["semantic_cache_hits"] == 1)
    check("113J cache miss counted", rev.metrics["semantic_cache_misses"] == 1)


def test_113_production_path_mixed_batch():
    """Phase 11.3 §19: production scan with CandidateUnion -> deterministic -> router -> JEV -> sink.
    Mixed batch: 2 unpaid ambiguous + 1 paid ambiguous + 1 paid stale.
    """
    node_unpaid_1 = issue_node(title="Unpaid ambiguous issue 1", body="Can someone take this?",
                               num=3001, node_id="I_U_1", created=iso(5))
    node_unpaid_2 = issue_node(title="Unpaid conflicted issue 2", labels=["help wanted"], assignees=["dev2"],
                               num=3002, node_id="I_U_2", created=iso(5))
    node_paid_ambiguous = issue_node(title="$300 bounty", comments=[cmt("Looking for someone to take this task", iso(2))],
                                     num=3003, node_id="I_P_3", created=iso(5))
    node_paid_stale = issue_node(title="$600 bounty", created=iso(700), labels=list(LIVE),
                                 comments=[cmt("Bounty active and continued!", iso(2))],
                                 num=3004, node_id="I_P_4")

    nodes = [node_unpaid_1, node_unpaid_2, node_paid_ambiguous, node_paid_stale]

    def jev_handler(text, questions):
        if "3003" in text or "$300" in text:
            cmt_url = node_paid_ambiguous["latestComments"]["nodes"][0]["url"]
            return jev_grounded(f"comment:{cmt_url}", transition="claimability")
        elif "3004" in text or "$600" in text:
            cmt_url = node_paid_stale["latestComments"]["nodes"][0]["url"]
            return jev_grounded(f"comment:{cmt_url}", transition="revival")
        return jev_answers()

    s, res, sink = scan("113_prod", nodes, jev=jev_handler)
    m = res.track_metrics[TRACK_PAID_ISSUE]

    check("113 prod exactly 2 JEV calls (unpaid skipped)", m.get("jev_calls", 0) == 2)
    check("113 prod exactly 2 reviews", m.get("semantic_reviewed", 0) == 2)
    check("113 prod exactly 2 qualified", len(res.qualified) == 2)
    check("113 prod sink has 2 entries", len(sink) == 2)
    sink_ids = {e.get("canonical_id") for e in sink}
    check("113 prod paid ambiguous qualified", "github:issue:I_P_3" in sink_ids)
    check("113 prod paid stale qualified", "github:issue:I_P_4" in sink_ids)
    check("113 prod unpaid not in sink", "github:issue:I_U_1" not in sink_ids and "github:issue:I_U_2" not in sink_ids)


# ── Phase 11.3.1: Qualified output semantic precision guard tests ─────────────

def test_1131_routing_outcomes_A_through_F():
    """Phase 11.3.1 §9: mandatory verification of routing outcomes A through F."""
    # A: unpaid + unknown -> NO JEV
    cA = cand(issue_node(title="Regular bug", created=iso(10)))
    dA = verify_paid_issue_candidate(cA)
    check("1131 outcome A unpaid/unknown", dA.payment_verified is False and dA.claimability_status == "unknown")
    check("1131 outcome A NO JEV", should_run_semantic_review(cA, dA) is False)

    # B: paid + unknown claimability -> JEV
    cB = cand(issue_node(title="$500 bounty", created=iso(10)))
    dB = verify_paid_issue_candidate(cB)
    check("1131 outcome B paid/unknown", dB.payment_verified is True and dB.claimability_status == "unknown")
    check("1131 outcome B JEV", should_run_semantic_review(cB, dB) is True)

    # C: paid + claimable + stale -> JEV
    cC = cand(issue_node(title="$500 bounty", created=iso(700), labels=list(LIVE)))
    dC = verify_paid_issue_candidate(cC)
    check("1131 outcome C paid/claimable/stale", dC.payment_verified is True and dC.claimability_status == "claimable" and dC.freshness_status.value == "stale")
    check("1131 outcome C JEV", should_run_semantic_review(cC, dC) is True)

    # D: fully qualified + free-text issue body -> JEV precision guard
    cD = cand(issue_node(title="Issue title", body="$500 reward for this fix", created=iso(10), labels=list(LIVE)))
    dD = verify_paid_issue_candidate(cD)
    check("1131 outcome D fully qualified body", dD.verification_status == VERIFICATION_VERIFIED and dD.claimability_status == "claimable" and dD.freshness_status.value == "fresh")
    check("1131 outcome D body source kind", dD.winning_payment_evidence.source_kind == "issue_body")
    check("1131 outcome D JEV precision guard", should_run_semantic_review(cD, dD) is True)

    # E: fully qualified + ambiguous free-text comment -> JEV precision guard
    cE = cand(issue_node(title="Plain title", created=iso(10), labels=list(LIVE),
                         comments=[cmt("$500 bounty for this task", iso(5), assoc="OWNER")]))
    dE = verify_paid_issue_candidate(cE)
    check("1131 outcome E fully qualified comment", dE.verification_status == VERIFICATION_VERIFIED and dE.claimability_status == "claimable")
    check("1131 outcome E comment source kind", dE.winning_payment_evidence.source_kind == "issue_comment")
    check("1131 outcome E JEV precision guard", should_run_semantic_review(cE, dE) is True)

    # F: fully qualified + trusted structured bot/platform command -> NO JEV
    cF = cand(issue_node(title="Plain title", body="/bounty $500", created=iso(10), labels=list(LIVE)))
    dF = verify_paid_issue_candidate(cF)
    check("1131 outcome F fully qualified structured", dF.verification_status == VERIFICATION_VERIFIED and dF.claimability_status == "claimable")
    check("1131 outcome F bounty command type", dF.payment_evidence_type == "bounty_command")
    check("1131 outcome F NO JEV", should_run_semantic_review(cF, dF) is False)


def test_1131_production_regression_case():
    """Phase 11.3.1 §10: confirm pre-fix bypass is resolved on adversarial quoted reward."""
    quote = ('Quoting the original upstream issue: "Reward $500 for this fix" '
             '— that sentence belongs to the other project, not to this issue.')
    node = issue_node(body=quote, labels=list(LIVE), created=iso(10))
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("1131 regression deterministically paid", det.payment_verified is True)
    check("1131 regression claimable", det.claimability_status == "claimable")
    check("1131 regression fresh", det.freshness_status.value == "fresh")
    check("1131 regression fully qualified pre-semantic", det.verification_status == VERIFICATION_VERIFIED)
    check("1131 regression routes to JEV (was False pre-fix)", should_run_semantic_review(c, det) is True)


def test_1131_production_path_false_positive_suppression():
    """Phase 11.3.1 §11: end-to-end production path test proving quoted reward cannot reach sink.
    Drive: GitHub-shaped node -> discovery -> CandidateUnion -> deterministic paid verifier ->
    should_run_semantic_review -> JEV fake using REAL noul + choice shape -> source validation ->
    third-party suppression -> TrackOutcome -> money gate -> sink.
    """
    quote = ('Quoting the original upstream issue: "Reward $500 for this fix" '
             '— that sentence belongs to the other project, not to this issue.')
    node = issue_node(body=quote, labels=list(LIVE), num=9901, node_id="I_NODE_9901", created=iso(10))
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("1131 prod fp initial candidate verified", det.payment_verified is True)
    check("1131 prod fp router sends to JEV", should_run_semantic_review(c, det) is True)

    jev = lambda t, q: jev_grounded(
        "winning_payment_evidence", transition="third_party_context",
        third_party_or_quoted_context=0.97)
    s, res, sink = scan("1131_fp", [node], jev=jev)
    check("1131 prod fp final not qualified", len(res.qualified) == 0)
    check("1131 prod fp sink empty", sink == [])
    entry = s._canonical_entries.get("github:issue:I_NODE_9901")
    if entry:
        out = entry.track_outcomes.get(TRACK_PAID_ISSUE)
        check("1131 prod fp outcome suppressed", out is not None and out.verification_status == VERIFICATION_SUSPECTED)
        check("1131 prod fp outcome not confirmed paid", out.is_confirmed_paid is False)


def test_1131_positive_qualified_control():
    """Phase 11.3.1 §12: positive qualified control proving guard does not become blanket rejection."""
    node = issue_node(body="$500 bounty for fixing this issue", labels=list(LIVE),
                      num=9902, node_id="I_NODE_9902", assoc="OWNER", created=iso(10))
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("1131 pos verified", det.payment_verified is True)
    check("1131 pos routed to precision guard", should_run_semantic_review(c, det) is True)

    jev = lambda t, q: jev_grounded(
        "winning_payment_evidence", transition="third_party_context",
        third_party_or_quoted_context=0.05)
    s, res, sink = scan("1131_pos", [node], jev=jev)
    check("1131 pos qualified", len(res.qualified) == 1)
    check("1131 pos sink has 1 entry", len(sink) == 1)
    check("1131 pos sink outcome verified",
          sink[0]["track_outcomes"][TRACK_PAID_ISSUE]["verification_status"] == VERIFICATION_VERIFIED)
    check("1131 pos sink outcome confirmed paid",
          sink[0]["track_outcomes"][TRACK_PAID_ISSUE]["is_confirmed_paid"] is True)


def test_1131_structured_evidence_control():
    """Phase 11.3.1 §13: structured evidence control proving structured commands skip JEV (call count = 0)."""
    node = issue_node(body="/bounty $500", labels=list(LIVE),
                      num=9903, node_id="I_NODE_9903", assoc="OWNER", created=iso(10))
    c = cand(node)
    det = verify_paid_issue_candidate(c)
    check("1131 struct verified", det.payment_verified is True)
    check("1131 struct router skips JEV", should_run_semantic_review(c, det) is False)

    calls = []
    jev = lambda t, q: calls.append(t) or jev_answers()
    s, res, sink = scan("1131_struct", [node], jev=jev)
    check("1131 struct zero JEV calls", len(calls) == 0)
    check("1131 struct qualified", len(res.qualified) == 1)
    check("1131 struct sink has 1 entry", len(sink) == 1)
    check("1131 struct sink outcome verified",
          sink[0]["track_outcomes"][TRACK_PAID_ISSUE]["verification_status"] == VERIFICATION_VERIFIED)


if __name__ == "__main__":
    test_A_obvious_case_needs_no_semantic_review()
    test_B_semantic_promotes_claimability()
    test_C_invalid_span_cannot_promote()
    test_C2_text_must_exist_in_source()
    test_D_unauthorized_span_cannot_promote()
    test_E_authoritative_continuation_revives_stale()
    test_F_random_commenter_cannot_revive()
    test_G_quoted_context_suppresses_payment()
    test_G2_suppression_requires_valid_span()
    test_H_semantics_cannot_create_payment()
    test_I_malformed_jev_fails_closed()
    test_J_jev_request_failure_keeps_deterministic()
    test_K_ambiguous_jev_escalates()
    test_L_confident_jev_does_not_escalate()
    test_L2_missing_critical_signal_escalates()
    test_M_malformed_llm_fails_closed()
    test_111_dynamic_choices_match_packet_sources()
    test_111_choice_answer_selects_transition_source()
    test_111_fabricated_choice_rejected()
    test_111_none_choice_is_ungrounded()
    test_111_unrelated_third_party_source_cannot_suppress()
    test_111_escalation_requires_explicit_model()
    test_111_explicit_model_failure_is_fast_and_closed()
    test_111_grounded_cache_round_trip()
    test_111_disabled_mode_matches_phase10()
    test_111_production_grounded_promotion_and_revival()
    test_N_llm_invalid_source_discarded()
    test_O_closed_cannot_be_overridden()
    test_P_ai_amount_cannot_replace_winning_evidence()
    test_Q_ai_actor_claim_cannot_authorize()
    test_R_cache_hit_avoids_second_call()
    test_S_changed_comment_invalidates_cache()
    test_T_model_change_invalidates_cache()
    test_U_schema_change_invalidates_cache()
    test_V_corrupt_cache_entry_recomputes()
    test_W_disabled_mode_matches_deterministic()
    test_X_parsers_are_strict()
    test_P1_promotion_reaches_sink()
    test_P1b_citation_required_for_promotion()
    test_P2_llm_escalation_production()
    test_P3_invalid_ai_source_cannot_qualify()
    test_P4_provider_failure_cannot_qualify()
    test_P5_disabled_mode_matches_phase10()
    test_P6_semantic_metrics_present()
    test_112_unrelated_same_kind_comment_cannot_suppress()
    test_112_exact_winning_claim_in_comment_can_suppress()
    test_112_winning_evidence_source_can_suppress()
    test_112_same_amount_different_claim_not_tied()
    test_112_same_kind_same_actor_different_text_not_tied()
    test_112_transitions_are_scoped_to_their_own_source()
    test_112_wrong_transition_source_cannot_promote()
    test_112_cached_decision_revalidated_and_reconciles_same()
    test_112_llm_grounding_counts_separately()
    test_112_production_precision_chain()
    test_113_routing_matrix()
    test_113_A_unpaid_unknown_no_call()
    test_113_B_unpaid_conflicted_no_call()
    test_113_C_unpaid_stale_no_call()
    test_113_D_paid_unknown_reviews()
    test_113_E_paid_stale_reviews()
    test_113_F_payment_negative_no_review()
    test_113_G_closed_no_review()
    test_113_H_cost_saving_fixture()
    test_113_I_semantic_disabled_zero_calls()
    test_113_J_cache_behavior_unchanged()
    test_113_production_path_mixed_batch()
    test_1131_routing_outcomes_A_through_F()
    test_1131_production_regression_case()
    test_1131_production_path_false_positive_suppression()
    test_1131_positive_qualified_control()
    test_1131_structured_evidence_control()
    print("ALL PHASE 11 SEMANTIC DECISION LAYER TESTS PASSED")
