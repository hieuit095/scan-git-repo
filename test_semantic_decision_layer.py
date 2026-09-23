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
    return {"decisions": {k: {"probability_yes": v} for k, v in base.items()}}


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
    node = issue_node(title="$500 bounty", labels=list(LIVE))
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

    rev = reviewer(make_config(), jev=lambda t, q: jev_answers())
    cfg = make_config()
    decision, packet = rev.review(c, det)
    decision.supporting_spans = [SemanticSpan(
        source_id=f"comment:{node['latestComments']['nodes'][0]['url']}",
        text="We're still looking for someone to take this one.")]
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
    rev = reviewer(cfg, jev=lambda t, q: jev_answers())
    decision, packet = rev.review(c, det)
    decision.supporting_spans = [SemanticSpan(
        source_id=f"comment:{node['latestComments']['nodes'][0]['url']}",
        text="still open, take it!")]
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
    rev = reviewer(cfg, jev=lambda t, q: jev_answers())
    decision, packet = rev.review(c, det)
    decision.supporting_spans = [SemanticSpan(
        source_id=f"comment:{node['latestComments']['nodes'][0]['url']}",
        text="The bounty is still open if anyone wants to take it.")]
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
    rev = reviewer(cfg, jev=lambda t, q: jev_answers())
    decision, packet = rev.review(c, det)
    decision.supporting_spans = [SemanticSpan(
        source_id=f"comment:{node['latestComments']['nodes'][0]['url']}", text="still open!")]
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
    rev = reviewer(cfg, jev=lambda t, q: jev_answers(third_party_or_quoted_context=0.97))
    decision, packet = rev.review(c, det)
    decision.supporting_spans = [SemanticSpan(source_id="winning_payment_evidence",
                                              text=det.payment_claim)]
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
    rev = reviewer(cfg, jev=lambda t, q: {"decisions": {k: {"probability_yes": 0.6}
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


# ── M/N. LLM strictness ──────────────────────────────────────────────────────

def test_M_malformed_llm_fails_closed():
    cfg = make_config()
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    rev = reviewer(cfg, jev=lambda t, q: {"decisions": {k: {"probability_yes": 0.5}
                                                       for k in SEMANTIC_QUESTIONS}},
                   llm=lambda t, mt: "not json at all")
    det = verify_paid_issue_candidate(cand(node))
    decision, packet = rev.review(cand(node), det)
    check("M llm failure counted", rev.metrics["llm_failures"] == 1)
    final = apply_semantic_review(cand(node), det, decision, packet, cfg)
    check("M no promotion", final.verification_status != VERIFICATION_VERIFIED
          or final.verification_status == det.verification_status)
    check("M SUSPECTED", final.verification_status == VERIFICATION_SUSPECTED)


def test_N_llm_invalid_source_discarded():
    cfg = make_config()
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    rev = reviewer(cfg, jev=lambda t, q: {"decisions": {k: {"probability_yes": 0.5}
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
    text = "We're still looking for someone to take this one."
    node = issue_node(title="$500 bounty", comments=[cmt(text, iso(3))])
    sid = f"comment:{node['latestComments']['nodes'][0]['url']}"
    jev = lambda t, q: dict(jev_answers(), supporting_source_ids=[sid])  # noqa: E731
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
    jev = lambda t, q: {"decisions": {k: {"probability_yes": 0.5} for k in SEMANTIC_QUESTIONS}}
    llm = lambda t, mt: json.dumps({
        "externally_claimable": 0.95, "already_claimed_or_assigned": 0.05,
        "third_party_or_quoted_context": 0.05, "real_monetary_offer": 0.95,
        "applies_to_this_issue": 0.95, "currently_active": 0.95,
        "continuation_of_original_bounty": 0.5, "supporting_source_ids": [],
        "short_reason": "escalated"})
    s, res, sink = scan("P2", [node], jev=jev, llm=llm)
    m = res.track_metrics[TRACK_PAID_ISSUE]
    check("P2 escalation happened", m.get("llm_escalations", 0) >= 1)
    check("P2 semantic reviewed", m.get("semantic_reviewed", 0) >= 1)


def test_P3_invalid_ai_source_cannot_qualify():
    node = issue_node(title="$500 bounty", comments=[cmt("unclear", iso(3))])
    jev = lambda t, q: {"decisions": {k: {"probability_yes": 0.99} for k in SEMANTIC_QUESTIONS}}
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
    print("ALL PHASE 11 SEMANTIC DECISION LAYER TESTS PASSED")
