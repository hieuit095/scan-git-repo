"""Phase 11: JEV semantic decision layer with single-LLM escalation.

Architecture (AI is an interpretation layer, never evidence):

    deterministic facts (GitHub data, money tokens, canonical winning evidence)
        -> deterministic payment / claimability / freshness
        -> JEV semantic decisions (this module)
        -> one optional LLM escalation when JEV is ambiguous/conflicted
        -> source-span validation (AI cannot invent facts)
        -> Python reconciliation of three allowed directions only
        -> verify_money_track_outcome() (unchanged final zero-trust gate)

The semantic layer may ONLY:
  * promote claimability UNKNOWN/CONFLICTED -> CLAIMABLE (authoritative validated span)
  * revive freshness STALE -> REVIVED (authoritative continuation span)
  * suppress a payment that is really quoted/third-party context (validated span)
It can never create Evidence, never set VERIFIED directly, never change amounts,
actors, associations, timestamps, labels or assignees, and never override CLOSED.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field, ValidationError

from models import (
    AUTHORIZED_ISSUE_ASSOCIATIONS,
    Candidate,
    ClaimabilityStatus,
    Evidence,
    EvidenceStrength,
    EvidenceType,
    FreshnessStatus,
    FreshnessStatus as _FS,
    PaymentSignal,
    ScanConfig,
    QUALIFYING_FRESHNESS,
    VERIFICATION_NONE,
    VERIFICATION_SUSPECTED,
    VERIFICATION_VERIFIED,
    VerificationResult,
)

logger = logging.getLogger("gitscan.semantic")

SEMANTIC_SCHEMA_VERSION = "2"

SOURCE_NONE = "NONE"

# Three grounded transitions (§9–§10 of the task spec). Each gets one JEV
# source-selection choice paired with its atomic probabilities.
_GROUNDED_TRANSITIONS = ("claimability", "revival", "third_party_context")

_TRANSITION_QUESTION = {
    "claimability": (
        "Which supplied source most directly supports whether an external "
        "contributor can CURRENTLY claim or start this task? Choose NONE if no "
        "source directly supports that conclusion."),
    "revival": (
        "Which supplied source most directly proves that this OLD bounty has been "
        "explicitly continued or revived recently? Choose NONE if none does."),
    "third_party_context": (
        "Which supplied source most directly shows that the apparent reward is "
        "quoted, documented, copied, mirrored, or belongs to another "
        "project/issue rather than this task? Choose NONE if none does."),
}

# The seven atomic questions (§3). Independent, never one "is this a valid bounty".
SEMANTIC_QUESTIONS: Dict[str, Dict[str, Any]] = {
    "real_monetary_offer": {
        "type": "noul",
        "instructions": "Does the supplied text itself state a real monetary reward (a concrete "
                        "amount of money offered or paid for work), rather than a non-monetary "
                        "reward, a cost, a budget, or no reward at all?",
        "criteria": {
            "true": "A concrete amount of money is offered/paid for the work described in the text",
            "false": "No money amount, only non-monetary rewards, costs, budgets or generic praise",
        },
    },
    "applies_to_this_issue": {
        "type": "noul",
        "instructions": "Does that monetary reward apply to THIS GitHub issue/task, rather than to "
                        "a different repository, issue, project or artifact?",
        "criteria": {
            "true": "The reward is offered for work on this very issue/task",
            "false": "The reward belongs to another repository, issue, project or example",
        },
    },
    "currently_active": {
        "type": "noul",
        "instructions": "Does the latest relevant maintainer or platform language indicate the "
                        "reward is still active right now (not withdrawn, ended, paused or "
                        "superseded)?",
        "criteria": {
            "true": "Latest relevant language shows the reward is still live",
            "false": "Reward withdrawn, ended, paused, superseded or never funded",
        },
    },
    "externally_claimable": {
        "type": "noul",
        "instructions": "Can an external contributor currently claim or start working on this "
                        "task, based on the supplied text?",
        "criteria": {
            "true": "Open for external contributors to claim or start the work now",
            "false": "Closed, internal-only, already taken, or no external path to claim",
        },
    },
    "already_claimed_or_assigned": {
        "type": "noul",
        "instructions": "Does the supplied text indicate the task is already claimed, reserved, "
                        "assigned, completed or otherwise unavailable?",
        "criteria": {
            "true": "Text states it is claimed, reserved, assigned, solved or unavailable",
            "false": "No such statement appears in the supplied text",
        },
    },
    "third_party_or_quoted_context": {
        "type": "noul",
        "instructions": "Is the apparent reward merely quoted, copied, documented, reported, "
                        "mirrored or describing another project/issue/example, instead of being "
                        "offered here?",
        "criteria": {
            "true": "The reward text is a quote, sample, documentation or third-party report",
            "false": "The reward is offered here in the issue's own voice",
        },
    },
    "continuation_of_original_bounty": {
        "type": "noul",
        "instructions": "If this is an old issue, does the recent language explicitly continue or "
                        "revive the original bounty rather than being unrelated chatter?",
        "criteria": {
            "true": "Recent authoritative language explicitly continues/revives the bounty",
            "false": "No explicit continuation, or the recent text is unrelated chatter",
        },
    },
}

_CRITICAL_SIGNALS = (
    "real_monetary_offer",
    "applies_to_this_issue",
    "currently_active",
    "externally_claimable",
    "already_claimed_or_assigned",
    "third_party_or_quoted_context",
)


def _support_source_name(transition: str) -> str:
    return f"{transition}_support_source"


def build_jev_semantic_questions(packet: SemanticPacket) -> Dict[str, Dict[str, Any]]:
    """Phase 11.1 §3–§5: the 7 static atomic decisions + 3 dynamic source choices.

    The choices list exactly the packet's source IDs (plus NONE), sorted so the
    same packet always asks the same questions. Reuses the rubric shape JEV
    already answers (`type: choice`, `instructions`, `criteria`).
    """
    questions = dict(SEMANTIC_QUESTIONS)
    criteria = {SOURCE_NONE: "No supplied source directly supports this conclusion"}
    for sid in sorted(packet.sources):
        src = packet.sources[sid]
        label = sid[:90]
        criteria[sid] = (
            f"{src.kind} by {src.actor or 'unknown'} ({src.actor_association or 'unknown'})"
            f"{(' at ' + src.timestamp) if src.timestamp else ''}: {label}")
    for transition in _GROUNDED_TRANSITIONS:
        questions[_support_source_name(transition)] = {
            "type": "choice",
            "instructions": _TRANSITION_QUESTION[transition],
            "criteria": dict(criteria),
        }
    return questions


# ── Typed semantic models (§2) ────────────────────────────────────────────────

class SemanticSpan(BaseModel):
    """A citation back to text that already exists in the Candidate."""
    source_id: str
    text: str = ""
    actor: str = ""
    actor_association: str = ""
    timestamp: str = ""
    source_url: str = ""


class SemanticDecision(BaseModel):
    real_monetary_offer: Optional[float] = None
    applies_to_this_issue: Optional[float] = None
    currently_active: Optional[float] = None
    externally_claimable: Optional[float] = None
    already_claimed_or_assigned: Optional[float] = None
    third_party_or_quoted_context: Optional[float] = None
    continuation_of_original_bounty: Optional[float] = None
    needs_deep_review: bool = False
    supporting_spans: List[SemanticSpan] = Field(default_factory=list)
    source: str = ""          # "jev" | "llm"
    reason: str = ""
    malformed: bool = False


class SemanticSource(BaseModel):
    source_id: str
    kind: str
    text: str
    actor: str = ""
    actor_association: str = ""
    timestamp: str = ""
    url: str = ""


class SemanticPacket(BaseModel):
    canonical_id: str
    text: str
    sources: Dict[str, SemanticSource] = Field(default_factory=dict)
    deterministic: Dict[str, str] = Field(default_factory=dict)
    has_authoritative_span: bool = False

    def source(self, source_id: str) -> Optional[SemanticSource]:
        return self.sources.get(source_id)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip().lower()


# ── Packet building (§5, §6) ──────────────────────────────────────────────────

def _winning_evidence(candidate: Candidate) -> Optional[Evidence]:
    from paid_issues import extract_payment_signals, select_winning_positive_signal
    winner = select_winning_positive_signal(extract_payment_signals(candidate))
    return winner.evidence if winner else None


def _authoritative_association(assoc: str) -> bool:
    return (assoc or "").strip().upper() in AUTHORIZED_ISSUE_ASSOCIATIONS


def build_semantic_packet(
    candidate: Candidate,
    deterministic: Optional[Dict[str, str]] = None,
) -> SemanticPacket:
    """Compact per-issue packet with deterministic source IDs (§5, §6)."""
    sources: Dict[str, SemanticSource] = {}

    def add(source_id: str, kind: str, text: str, actor: str = "",
            assoc: str = "", ts: str = "", url: str = "") -> None:
        if not (text or "").strip():
            return
        sources[source_id] = SemanticSource(
            source_id=source_id, kind=kind, text=text, actor=actor,
            actor_association=assoc, timestamp=ts, url=url)

    add("issue_title", "issue_title", candidate.issue_title or "",
        actor="", assoc=candidate.issue_author_association or "",
        ts=candidate.issue_created_at or "", url=candidate.issue_url or "")
    add("issue_body", "issue_body", candidate.issue_body_full or candidate.body_content or "",
        assoc=candidate.issue_author_association or "",
        ts=candidate.issue_body_effective_at or "", url=candidate.issue_url or "")

    win = _winning_evidence(candidate)
    if win is not None:
        add("winning_payment_evidence", "winning_payment_evidence",
            win.extracted_claim or "", actor=win.actor or "",
            assoc=win.actor_association or "", ts=win.timestamp or "",
            url=win.source_url or "")

    # Latest authoritative comments first (they carry the liveness signal), then
    # the latest unauthorized comment when it caused a conflict.
    auth_comments = [c for c in candidate.issue_comments
                     if _authoritative_association(c.author_association or "")]
    other_comments = [c for c in candidate.issue_comments
                      if not _authoritative_association(c.author_association or "")]
    for c in auth_comments[-3:]:
        add(f"comment:{c.url or c.created_at or 'auth'}",
            "issue_comment", c.body or "", actor=c.author or "",
            assoc=c.author_association or "", ts=c.effective_at or c.created_at or "",
            url=c.url or "")
    for c in other_comments[-1:]:
        add(f"comment:{c.url or c.created_at or 'other'}",
            "issue_comment", c.body or "", actor=c.author or "",
            assoc=c.author_association or "", ts=c.effective_at or c.created_at or "",
            url=c.url or "")

    facts = dict(deterministic or {})
    facts.setdefault("issue_state", candidate.issue_state or "OPEN")
    facts.setdefault("labels", ", ".join(candidate.issue_labels) or "none")
    facts.setdefault("assignees", ", ".join(candidate.issue_assignees) or "none")
    facts.setdefault("issue_created_at", candidate.issue_created_at or "unknown")
    facts.setdefault("issue_updated_at", candidate.issue_updated_at or "unknown")

    lines = ["DETERMINISTIC FACTS (authoritative, do not reinterpret):"]
    lines += [f"  {k}: {v}" for k, v in sorted(facts.items())]
    lines.append("")
    lines.append("SOURCES (cite these exact ids):")
    for sid, src in sources.items():
        lines.append(f"[SOURCE {sid}] kind={src.kind} actor={src.actor or '-'} "
                     f"association={src.actor_association or '-'} timestamp={src.timestamp or '-'}")
        lines.append(src.text.strip()[:1500])
        lines.append("")

    return SemanticPacket(
        canonical_id=candidate.canonical_id,
        text="\n".join(lines),
        sources=sources,
        deterministic=facts,
        has_authoritative_span=bool(auth_comments),
    )


# ── Routing (§8, §11) ─────────────────────────────────────────────────────────

def needs_payment_context_semantic_guard(candidate: Candidate, det: VerificationResult) -> bool:
    """Phase 11.3.1 §6: protect qualified output precision.

    Returns True if winning payment evidence comes from free-text prose
    (issue title, body, or comment) that semantic review could invalidate as
    quoted or third-party context. Returns False for structurally unambiguous
    first-party / platform-confirmed evidence (/bounty command, trusted platform bot).
    """
    win = det.winning_payment_evidence
    if win is None:
        return True                                     # uncertain -> prefer review to protect qualified sink

    # Structurally unambiguous payment evidence is safe from quoted prose false positives
    if win.evidence_type == EvidenceType.BOUNTY_COMMAND.value:
        return False
    if win.evidence_type == EvidenceType.PLATFORM_BOT_CONFIRMATION.value:
        return False
    if win.evidence_strength == EvidenceStrength.PLATFORM_CONFIRMED:
        return False

    # Free-text evidence (EXPLICIT_REWARD in issue_body, issue_title, issue_comment) needs guard
    if win.evidence_type == EvidenceType.EXPLICIT_REWARD.value:
        return True

    return True                                         # default: prefer review for final output safety


def should_run_semantic_review(candidate: Candidate, det: VerificationResult) -> bool:
    """One centralized routing decision: only genuinely ambiguous issues or
    qualified outputs whose payment context requires semantic precision verification.

    Phase 11.3: value-gated on verified payment (unpaid candidates never reviewed).
    Phase 11.3.1: qualified output precision guard against quoted/third-party payment context.
    """
    state = (candidate.issue_state or "OPEN").strip().upper()
    if state == "CLOSED":
        return False                                    # trivially decided
    if det.claimability_status == ClaimabilityStatus.UNAVAILABLE.value:
        return False                                    # trivially decided
    if det.payment_state == "negative":
        return False                                    # trivially decided
    if det.verification_status == VERIFICATION_NONE:
        return False
    if not det.payment_verified:
        return False                                    # Phase 11.3: no payment verified -> no paid-issue semantic review

    fresh = det.freshness_status
    fresh_value = fresh.value if hasattr(fresh, "value") else str(fresh)
    claim = det.claimability_status

    # Category A: Ambiguity reviews (claimability or freshness unresolved)
    if claim in (ClaimabilityStatus.UNKNOWN.value, ClaimabilityStatus.CONFLICTED.value):
        return True                                     # claimability ambiguity
    if fresh_value in (FreshnessStatus.UNKNOWN.value, FreshnessStatus.STALE.value):
        return True                                     # liveness ambiguity (stale/unknown)

    # Category B: Final output precision guard for candidates about to become QUALIFIED.
    # If the candidate appears fully qualified (VERIFIED + CLAIMABLE + FRESH/REVIVED),
    # run semantic review only if payment evidence could be quoted or third-party context.
    is_fully_qualified = (
        det.verification_status == VERIFICATION_VERIFIED
        and claim == ClaimabilityStatus.CLAIMABLE.value
        and fresh_value in {s.value for s in QUALIFYING_FRESHNESS}
    )
    if is_fully_qualified:
        return needs_payment_context_semantic_guard(candidate, det)

    return False


def should_escalate_to_llm(decision: Optional[SemanticDecision], low: float, high: float) -> bool:
    """One centralized escalation policy (§11). Never escalate everything."""
    if decision is None or decision.malformed:
        return True                                     # missing/malformed critical output
    values = {name: getattr(decision, name) for name in _CRITICAL_SIGNALS}
    if any(v is None for v in values.values()):
        return True                                     # required critical output missing
    if any(low < v < high for v in values.values()):
        return True                                     # ambiguous zone
    if (values["externally_claimable"] >= high
            and values["already_claimed_or_assigned"] >= high):
        return True                                     # high-confidence conflict
    if (values["real_monetary_offer"] >= high
            and values["third_party_or_quoted_context"] >= high):
        return True                                     # high-confidence conflict
    return False


# ── Span validation (§7) ─────────────────────────────────────────────────────

def validate_semantic_spans(
    packet: SemanticPacket, decision: SemanticDecision,
) -> Tuple[List[SemanticSpan], List[SemanticSpan]]:
    """Split cited spans into (valid, rejected) against real Candidate sources.

    A span is valid only when its source id exists AND its quoted text really is
    part of that source AND any actor/association/timestamp/url it claims matches
    the source. AI can never introduce a fact this way.
    """
    valid: List[SemanticSpan] = []
    rejected: List[SemanticSpan] = []
    for span in decision.supporting_spans:
        raw_id = span.source_id
        if raw_id.startswith("transition:"):
            # Transition-scoped citation: validate the underlying source id.
            raw_id = raw_id.split("=", 1)[-1] if "=" in raw_id else ""
        src = packet.source(raw_id)
        if src is None:
            rejected.append(span)
            continue
        probe = span.model_copy(update={"source_id": raw_id})
        if probe.text and _norm(probe.text) not in _norm(src.text):
            rejected.append(span)
            continue
        if probe.actor and _norm(probe.actor) != _norm(src.actor):
            rejected.append(span)
            continue
        if probe.actor_association and _norm(probe.actor_association) != _norm(src.actor_association):
            rejected.append(span)
            continue
        if probe.timestamp and _norm(probe.timestamp) != _norm(src.timestamp):
            rejected.append(span)
            continue
        if probe.source_url and _norm(probe.source_url) != _norm(src.url):
            rejected.append(span)
            continue
        valid.append(span)
    return valid, rejected


def _has_authoritative_valid_span(
    packet: SemanticPacket, spans: List[SemanticSpan], transition: str,
) -> bool:
    """Phase 11.2 §22 fallback kept minimal: whether ANY valid span grounds the
    requested transition authoritatively. Transition-scoped helpers are the
    primary path; this exists only for the integer-confidence shortcut."""
    return _selected_span_is_authoritative(packet, spans, transition)


# ── Provider parsing ─────────────────────────────────────────────────────────

def _prob(raw: Any) -> Optional[float]:
    """Reuse JEV's native noul parser first ({"noul": 0.9} / {"true_prob": ..} /
    {"choice": ..} / number / bool), then tolerate documented variants."""
    from jev_analyzer import parse_noul
    native = parse_noul(raw)
    if native.is_present and native.probability_yes is not None:
        return float(native.probability_yes)
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, dict):
        for key in ("probability_yes", "prob_yes", "yes", "probability", "value"):
            if raw.get(key) is not None:
                try:
                    return float(raw[key])
                except (TypeError, ValueError):
                    return None
        answer = raw.get("answer")
        if isinstance(answer, bool):
            return 1.0 if answer else 0.0
    return None


def parse_jev_semantic_answers(payload: Any) -> SemanticDecision:
    """Strict parse of a JEV decisions response. Malformed never becomes VERIFIED."""
    if not isinstance(payload, dict):
        return SemanticDecision(source="jev", malformed=True,
                                reason="malformed JEV payload (not an object)")
    # The Decisions API returns the rubric answers under "answers"; older shapes
    # used "decisions" or a flat object.
    decisions = payload.get("answers")
    if not isinstance(decisions, dict):
        decisions = payload.get("decisions")
    if not isinstance(decisions, dict):
        decisions = payload
    values: Dict[str, Optional[float]] = {}
    for name in SEMANTIC_QUESTIONS:
        values[name] = _prob((decisions or {}).get(name))
    if all(v is None for v in values.values()):
        return SemanticDecision(source="jev", malformed=True,
                                reason="malformed JEV payload (no recognizable decisions)")
    decision = SemanticDecision(source="jev", **values)
    # Phase 11.1 §7: typed source selections via the existing JEV choice parser.
    from jev_analyzer import parse_choice
    selected: List[str] = []
    for transition in _GROUNDED_TRANSITIONS:
        name = _support_source_name(transition)
        answer = (decisions or {}).get(name)
        if answer is None or answer == SOURCE_NONE:
            continue
        picked = parse_choice(answer, default_choice=SOURCE_NONE)
        if picked.is_present and picked.selected != SOURCE_NONE and picked.selected:
            # Transition tag keeps each citation scoped to its own decision.
            decision.supporting_spans.append(
                SemanticSpan(source_id=f"transition:{transition}={picked.selected}"))
            selected.append(picked.selected)
    # Legacy/future shape: JEV may cite ids in a supporting_source_ids list.
    ids = payload.get("supporting_source_ids") or (decisions or {}).get("supporting_source_ids")
    if isinstance(ids, list):
        for sid in ids[:5]:
            if isinstance(sid, str) and sid not in selected:
                decision.supporting_spans.append(SemanticSpan(source_id=sid))
    return decision


def parse_llm_semantic_json(raw: str) -> SemanticDecision:
    """Strict JSON parse of the escalation response (§14)."""
    try:
        payload = json.loads(raw or "")
    except (TypeError, ValueError):
        return SemanticDecision(source="llm", malformed=True, reason="LLM output was not JSON")
    if not isinstance(payload, dict):
        return SemanticDecision(source="llm", malformed=True, reason="LLM JSON was not an object")

    def as_prob(key: str) -> Optional[float]:
        v = payload.get(key)
        if v is None:
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return f if 0.0 <= f <= 1.0 else None

    decision = SemanticDecision(
        source="llm",
        reason=str(payload.get("short_reason") or "")[:300],
        **{name: as_prob(name) for name in SEMANTIC_QUESTIONS},
    )
    ids = payload.get("supporting_source_ids") or []
    if isinstance(ids, list):
        for sid in ids[:5]:
            if isinstance(sid, str):
                decision.supporting_spans.append(SemanticSpan(source_id=sid))
    if all(getattr(decision, name) is None for name in SEMANTIC_QUESTIONS):
        decision.malformed = True
        decision.reason = decision.reason or "LLM JSON had no usable probabilities"
    return decision


# ── Cache (§23) ──────────────────────────────────────────────────────────────

class SemanticCache:
    """Content-addressed cache (canonical id + text + timestamps + model + schema)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.data: Dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        try:
            if self.path.exists():
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self.data = raw
        except Exception as exc:                      # corrupt cache never crashes a scan
            logger.warning("Ignoring corrupt semantic cache %s: %s", self.path, exc)
            self.data = {}

    def key(self, canonical_id: str, packet_text: str, model: str) -> str:
        h = hashlib.sha256()
        h.update(SEMANTIC_SCHEMA_VERSION.encode("utf-8"))
        h.update(b"\x00")
        h.update((canonical_id or "").encode("utf-8"))
        h.update(b"\x00")
        h.update((packet_text or "").encode("utf-8"))
        h.update(b"\x00")
        h.update((model or "").encode("utf-8"))
        return h.hexdigest()

    def get(self, key: str) -> Optional[SemanticDecision]:
        entry = self.data.get(key)
        if not isinstance(entry, dict):
            return None
        try:
            return SemanticDecision(**entry)
        except (ValidationError, TypeError, ValueError) as exc:
            logger.warning("Corrupt semantic cache entry ignored: %s", exc)
            return None

    def put(self, key: str, decision: SemanticDecision) -> None:
        self.data[key] = json.loads(decision.model_dump_json())
        self._save()

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w+", delete=False, dir=str(self.path.parent),
                                             prefix=".gitscan-sem-", encoding="utf-8") as tf:
                json.dump(self.data, tf, indent=2)
                tmp = tf.name
            os.replace(tmp, self.path)
        except Exception as exc:
            logger.warning("Failed to persist semantic cache: %s", exc)


# ── Reviewer (§20 orchestration, §22 failure, §24 metrics) ───────────────────

JevCallable = Callable[[str, Dict[str, Any]], Any]
LlmCallable = Callable[[str, int], str]


class SemanticReviewer:
    """JEV primary semantic classifier + at most one LLM escalation.

    Providers are injected callables so tests can substitute fakes; the
    production wiring comes from AIOrchestrator.
    """

    def __init__(
        self,
        config: ScanConfig,
        jev_call: Optional[JevCallable] = None,
        llm_call: Optional[LlmCallable] = None,
        cache_path: Optional[Path] = None,
        now: Optional[datetime] = None,
    ) -> None:
        self.config = config
        self.jev_call = jev_call
        self.llm_call = llm_call
        cache_dir = Path(config.output_dir or ".")
        self.cache = SemanticCache(cache_path or (cache_dir / ".semantic_cache.json"))
        self.now = now
        self.metrics: Dict[str, int] = {
            "semantic_reviewed": 0, "jev_calls": 0, "jev_resolved": 0, "jev_failures": 0,
            "jev_grounded": 0, "jev_ungrounded": 0, "jev_reconciled": 0,
            "llm_escalations": 0, "llm_successes": 0, "llm_failures": 0,
            "semantic_cache_hits": 0, "semantic_cache_misses": 0,
            "semantic_unresolved": 0, "input_tokens": 0, "output_tokens": 0,
            "total_cost_micro_usd": 0,
            "llm_grounded": 0, "llm_ungrounded": 0,
        }

    @property
    def enabled(self) -> bool:
        return bool(self.config.semantic_review_enabled) and (
            self.jev_call is not None or self.llm_call is not None)

    def _int(self, value: Any) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    def _record_usage(self, payload: Any) -> None:
        """§24: record provider-reported usage only; never invent cost."""
        usage = payload.get("usage") if isinstance(payload, dict) else None
        if not isinstance(usage, dict):
            return
        self.metrics["input_tokens"] += self._int(
            usage.get("prompt_tokens") or usage.get("input_tokens"))
        self.metrics["output_tokens"] += self._int(
            usage.get("completion_tokens") or usage.get("output_tokens"))
        cost = usage.get("cost")
        if cost is None:
            cost = usage.get("total_cost")
        self.metrics["total_cost_micro_usd"] += self._int(round(float(cost) * 1_000_000)) \
            if cost is not None else 0

    def review(
        self, candidate: Candidate, det: VerificationResult,
    ) -> Tuple[Optional[SemanticDecision], SemanticPacket]:
        """Return (decision, packet). Never raises; never invents evidence."""
        packet = build_semantic_packet(candidate, {
            "issue_state": candidate.issue_state or "OPEN",
            "payment_state": det.payment_state or "unknown",
            "payment_verified": str(det.payment_verified),
            "payment_claim": det.payment_claim or "",
            "payment_amount": det.funding_scale or "unknown",
            "claimability": str(det.claimability_status),
            "freshness": (det.freshness_status.value
                          if hasattr(det.freshness_status, "value") else str(det.freshness_status)),
            "freshness_reason": det.freshness_reason or "",
            "winning_payment_evidence": det.payment_claim or "",
        })
        jev_prov = getattr(self.config, "jev_provider", "openrouter")
        llm_prov = getattr(self.config, "semantic_llm_provider", "openrouter")
        jev_mod = (
            getattr(self.config, "commandcode_jev_model", "typesafe/jev")
            if jev_prov == "commandcode"
            else getattr(self.config, "jev_model", "~typesafe/jev-latest")
        )
        llm_mod = (
            getattr(self.config, "commandcode_chat_model", "")
            if llm_prov == "commandcode"
            else getattr(self.config, "semantic_llm_model", "")
        )
        model = f"{jev_prov}:{jev_mod}|{llm_prov}:{llm_mod}"
        key = self.cache.key(packet.canonical_id, packet.text, model)

        cached = self.cache.get(key)
        if cached is not None:
            self.metrics["semantic_cache_hits"] += 1
            self.metrics["semantic_reviewed"] += 1
            # Phase 11.2 §24: a cached decision is still validated against the
            # CURRENT packet before reconciliation.
            valid, _ = validate_semantic_spans(packet, cached)
            cached.supporting_spans = valid
            return cached, packet
        self.metrics["semantic_cache_misses"] += 1

        decision: Optional[SemanticDecision] = None
        if self.jev_call is not None:
            self.metrics["semantic_reviewed"] += 1
            self.metrics["jev_calls"] += 1
            try:
                raw = self.jev_call(packet.text, build_jev_semantic_questions(packet))
                self._record_usage(raw)
                decision = parse_jev_semantic_answers(raw)
                if decision.malformed:
                    self.metrics["jev_failures"] += 1
                else:
                    self.metrics["jev_resolved"] += 1
            except Exception as exc:                    # §22 provider failure
                self.metrics["jev_failures"] += 1
                logger.warning("JEV semantic review failed (deterministic result kept): %s", exc)
                decision = None

        # If the reviewer has no LLM configured, its escalation path is closed —
        # report the outcome neutrally instead of implying an LLM was available.
        if self.llm_call is None and decision is not None and not decision.malformed:
            low = self.config.jev_semantic_low_threshold
            high = self.config.jev_semantic_high_threshold
            values = {name: getattr(decision, name) for name in _CRITICAL_SIGNALS}
            if any(v is None or low < v < high for v in values.values()):
                self.metrics["llm_not_configured_skipped"] = (
                    self.metrics.get("llm_not_configured_skipped", 0) + 1)

        low = self.config.jev_semantic_low_threshold
        high = self.config.jev_semantic_high_threshold
        model = (self.config.semantic_llm_model or "").strip()
        # Phase 11.1 §17: resolved-with-grounding is its own funnel stage.
        if decision is not None and not decision.malformed:
            valid, _rejected = validate_semantic_spans(packet, decision)
            decision.supporting_spans = valid
            if valid:
                self.metrics["jev_grounded"] += 1
            else:
                self.metrics["jev_ungrounded"] += 1
        if (self.llm_call is not None and self.config.semantic_llm_enabled and model
                and should_escalate_to_llm(decision, low, high)):
            self.metrics["llm_escalations"] += 1
            try:
                raw = self.llm_call(packet.text, self.config.semantic_llm_max_tokens)
                escalated = parse_llm_semantic_json(raw)
                if escalated.malformed:
                    self.metrics["llm_failures"] += 1
                else:
                    self.metrics["llm_successes"] += 1
                    decision = escalated
                    valid, _rejected = validate_semantic_spans(packet, decision)
                    decision.supporting_spans = valid
                    if valid:
                        self.metrics["llm_grounded"] += 1
                    else:
                        self.metrics["llm_ungrounded"] += 1
            except Exception as exc:                    # §22 provider failure
                self.metrics["llm_failures"] += 1
                logger.warning("LLM semantic escalation failed (fail closed): %s", exc)

        if decision is None:
            self.metrics["semantic_unresolved"] += 1
            return None, packet

        valid, rejected = validate_semantic_spans(packet, decision)
        decision.supporting_spans = valid
        if decision.malformed or not valid:
            # Missing/malformed output, or a conclusion with no verifiable source,
            # can never be used: fail closed and flag for review.
            decision.needs_deep_review = True
            self.metrics["semantic_unresolved"] += 1
        self.cache.put(key, decision)
        return decision, packet


# ── Transition-scoped grounding (§8–§9) ──────────────────────────────────────

def _raw_source_id(span: SemanticSpan) -> str:
    raw_id = span.source_id or ""
    if raw_id.startswith("transition:"):
        return raw_id.split("=", 1)[-1] if "=" in raw_id else ""
    return raw_id


def _transition_span_source(decision: SemanticDecision, transition: str) -> str:
    """The underlying source id JEV selected FOR one specific transition."""
    for span in decision.supporting_spans:
        sid = span.source_id or ""
        if sid.startswith(f"transition:{transition}="):
            return sid.split("=", 1)[-1]
    return ""


def _selected_span_is_valid(packet: SemanticPacket, valid: List[SemanticSpan],
                            transition: str) -> bool:
    wanted = _transition_span_source(
        SemanticDecision(source="", supporting_spans=valid), transition)
    if not wanted:
        return False
    return packet.source(wanted) is not None


def _selected_span_is_authoritative(packet: SemanticPacket, valid: List[SemanticSpan],
                                    transition: str) -> bool:
    """The SELECTED source (not just any valid span) must be authoritative."""
    wanted = _transition_span_source(
        SemanticDecision(source="", supporting_spans=valid), transition)
    if not wanted:
        return False
    src = packet.source(wanted)
    return (src is not None
            and _authoritative_association(src.actor_association) and bool(src.timestamp))

def _high(decision: SemanticDecision, name: str, high: float) -> bool:
    value = getattr(decision, name)
    return value is not None and value >= high


def _low(decision: SemanticDecision, name: str, low: float) -> bool:
    value = getattr(decision, name)
    return value is not None and value <= low


def _selected_source_ties_to_winning_payment(
    candidate: Candidate, det: VerificationResult, packet: SemanticPacket, source_id: str,
) -> bool:
    """Phase 11.2 §2–§3: suppression only when Python can prove the SELECTED
    source IS the canonical winning evidence.

    Two acceptance rules, nothing else:
      A. the selected id is the canonical winning_payment_evidence source, or
      B. the real selected source contains the EXACT normalized winning claim.
    Same source_kind, same actor, same timestamp, same comment type and same
    broad money amount are explicitly NOT sufficient linkage.
    """
    winning = det.winning_payment_evidence
    claim = (det.payment_claim or "").strip()
    if source_id == "winning_payment_evidence":
        return True
    src = packet.source(source_id)
    if src is None or winning is None or not claim:
        return False
    if claim and _norm(claim) in _norm(src.text):
        return True
    return False


def apply_semantic_review(
    candidate: Candidate,
    det: VerificationResult,
    decision: Optional[SemanticDecision],
    packet: SemanticPacket,
    config: ScanConfig,
    reviewer: "SemanticReviewer | None" = None,
) -> VerificationResult:
    """Centralized reconciliation: the ONLY place semantics change a result.

    Three allowed directions, each requiring validated authoritative spans:
      promote  UNKNOWN/CONFLICTED claimability -> CLAIMABLE
      revive   STALE freshness -> REVIVED
      suppress apparent payment that is really quoted/third-party context
    Everything else returns the deterministic result untouched (fail closed).
    """
    from paid_issues import verify_paid_issue_candidate

    if decision is None:
        return det
    high = config.jev_semantic_high_threshold
    low = config.jev_semantic_low_threshold
    kw = dict(fresh_days=config.paid_issue_fresh_days,
              stale_days=config.paid_issue_stale_days)

    if decision.malformed:
        return det

    # Fail closed regardless of caller: re-validate every cited span against the
    # real Candidate sources before any reconciliation decision is taken.
    valid_spans, _rejected = validate_semantic_spans(packet, decision)
    decision.supporting_spans = valid_spans
    claimability_src = _transition_span_source(decision, "claimability")
    revival_src = _transition_span_source(decision, "revival")
    third_party_src = _transition_span_source(decision, "third_party_context")

    # 1. SUPPRESS: the apparent payment is quoted/third-party context (§17).
    # Requires the SELECTED source to be the winning-payment source (or hold the
    # exact winning claim) — an unrelated source elsewhere cannot suppress.
    if (_high(decision, "third_party_or_quoted_context", high)
            and third_party_src
            and _selected_span_is_valid(packet, valid_spans, "third_party_context")
            and det.payment_verified
            and _selected_source_ties_to_winning_payment(candidate, det, packet,
                                                         third_party_src)):
        suppressed = verify_paid_issue_candidate(candidate, payment_suppressed=True, **kw)
        return _annotate(
            suppressed, decision, packet, "suppressed_payment",
            f"semantic suppression: third_party_or_quoted_context="
            f"{decision.third_party_or_quoted_context:.2f} with validated span "
            f"[{third_party_src}]",
            reconciled=reviewer)

    # 2. PROMOTE claimability when payment is proven and the work is available.
    claim = det.claimability_status
    if (det.payment_verified
            and claim in (ClaimabilityStatus.UNKNOWN.value, ClaimabilityStatus.CONFLICTED.value)
            and _high(decision, "externally_claimable", high)
            and _low(decision, "already_claimed_or_assigned", low)
            and claimability_src
            and _selected_span_is_authoritative(packet, valid_spans, "claimability")):
        promoted = verify_paid_issue_candidate(
            candidate, claimability_override=ClaimabilityStatus.CLAIMABLE, **kw)
        if promoted.claimability_status == ClaimabilityStatus.CLAIMABLE.value:
            return _annotate(
                promoted, decision, packet, "promoted_claimability",
                f"semantic claimability promotion: externally_claimable="
                f"{decision.externally_claimable:.2f} cited by authorized source "
                f"[{claimability_src}]",
                reconciled=reviewer)

    # 3. REVIVE a stale but authoritative continuation (§19).
    fresh = det.freshness_status
    fresh_value = fresh.value if hasattr(fresh, "value") else str(fresh)
    if (det.payment_verified
            and fresh_value == FreshnessStatus.STALE.value
            and _high(decision, "continuation_of_original_bounty", high)
            and _high(decision, "currently_active", high)
            and revival_src
            and _selected_span_is_authoritative(packet, valid_spans, "revival")):
        revived = verify_paid_issue_candidate(
            candidate, freshness_override=FreshnessStatus.REVIVED,
            claimability_override=(ClaimabilityStatus.CLAIMABLE
                                   if det.claimability_status == ClaimabilityStatus.UNKNOWN.value
                                   else None),
            **kw)
        if (revived.freshness_status == FreshnessStatus.REVIVED
                and revived.verification_status == VERIFICATION_VERIFIED):
            return _annotate(
                revived, decision, packet, "revived",
                f"semantic revival: continuation_of_original_bounty="
                f"{decision.continuation_of_original_bounty:.2f} cited by authorized source "
                f"[{revival_src}]",
                reconciled=reviewer)

    return det


def _annotate(
    result: VerificationResult,
    decision: SemanticDecision,
    packet: SemanticPacket,
    reconciliation: str,
    reason: str,
    reconciled: "SemanticReviewer | None" = None,
) -> VerificationResult:
    if reconciled is not None:
        reconciled.metrics["jev_reconciled"] += 1
    return result.model_copy(update={
        "semantic_reviewed": True,
        "semantic_source": decision.source,
        "semantic_reconciliation": reconciliation,
        "semantic_reason": reason,
        "semantic_valid_spans": len(decision.supporting_spans),
        "reasoning": f"{result.reasoning} | {reason}",
    })
