"""Phase 3B: deterministic paid-issue evidence extraction and verification.

Single home for issue-bounty policy. Scanner orchestrates; this module decides.
Discovery stays high-recall; verification stays strict.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import List, Optional

from models import (
    Candidate,
    CandidateKind,
    AUTHORIZED_ISSUE_ASSOCIATIONS,
    ClaimabilitySignal,
    ClaimabilityStatus,
    Evidence,
    EvidenceScope,
    EvidenceStrength,
    EvidenceType,
    FreshnessStatus,
    OpportunityType,
    PAID_EVIDENCE_SCOPES,
    PaymentSignal,
    QUALIFYING_FRESHNESS,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
    VerificationResult,
)

# Issue authority associations are centralized in models (Phase 4).

# ponytail: empty allowlist. No official bounty-bot usernames are verified anywhere
# in this repo/docs, so inventing entries would create false trust. Unknown bots
# stay SUSPECTED until real identities are confirmed and added here.
TRUSTED_BOUNTY_BOTS: dict = {}

ISSUE_SPECIFIC_PAID_TYPES = frozenset({
    EvidenceType.BOUNTY_COMMAND.value,
    EvidenceType.EXPLICIT_REWARD.value,
    EvidenceType.PLATFORM_BOT_CONFIRMATION.value,
})

# Phase 9: the digit-leading form accepts decimals too, so "1.99 USDC" is never
# truncated to "99 USDC" (output amount must match the winning evidence claim).
_MONEY = r"(?:\$\s*\d[\d,]*(?:\.\d{1,2})?|\b\d[\d,]*(?:\.\d{1,2})?\s*(?:USD|USDC|USDT|dollars?)\b)"
_REWARD_WORD = r"(?:reward|rewards|bounty|bounties|pays|paying|payout|payouts|compensation)"

_BOUNTY_CMD_RE = re.compile(r"(?m)^\s*/bounty\b([^\n]{0,120})")
_MONEY_RE = re.compile(_MONEY, re.IGNORECASE)
_REWARD_RE = re.compile(_REWARD_WORD, re.IGNORECASE)
_PLATFORM_RE = re.compile(r"(algora|polar|opire)", re.IGNORECASE)
_BOT_CONFIRM_RE = re.compile(
    r"(algora|polar|opire)[^\n]{0,80}(bounty|reward|pledge|confirm|sponsor)",
    re.IGNORECASE,
)
_BOT_LOGIN_RE = re.compile(r"bot\b|\[bot\]|^.*-bot$", re.IGNORECASE)

# Reward claims are local: money + reward semantics must share a sentence/line.
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?\n])\s+")

_NEGATIVE_RES = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"bounty\s+removed",
        r"reward\s+withdrawn",
        r"no\s+monetary\s+bounty",
        r"no\s+monetary\s+reward",
        r"no\s+longer\s+paid",
        r"no\s+longer\s+offer",
        r"program\s+discontinued",
        r"bount(?:y|ies)\s+(?:is\s+|are\s+)?(?:invalid|discontinued|ended|paused|removed|withdrawn|cancell?ed|revoked)",
        r"closed\s+as\s+not\s+planned",
        r"not\s+planned",
        r"no\s+bounty",
        r"without\s+bounty",
        r"will\s+not\s+pay",
        r"won'?t\s+pay",
        r"we\s+do\s+not\s+pay",
        r"\bunpaid\b",
        r"no\s+reward",
        # Phase 3B.1: reward-context negations (historical / withdrawn / unfunded / hypothetical)
        r"no\s+(?:\$\s*\d[\d,]*|\d[\d,]*\s*(?:usd|usdc|usdt|dollars?))\s*(?:reward|bounty)",
        r"(?:previous|former|old|original)\b[^\n]{0,40}\b(?:bounty|reward)\b[^\n]{0,40}\b(?:removed|withdrawn|cancelled|canceled|ended|revoked)",
        r"(?:bounty|reward)\b[^\n]{0,40}\bwas\s+(?:removed|withdrawn|cancelled|canceled|revoked)",
        r"proposed\s+but\s+never\s+funded",
        r"never\s+funded",
        r"not\s+funded",
        r"used\s+to\s+pay",
        r"previously\s+paid",
        r"no\s+longer\s+(?:pay|pays|paying)",
        r"potential\s+(?:reward|bounty)",
        r"if\s+funding\s+becomes\s+available",
        r"if\s+funded",
    )
]


def _norm_login(login: Optional[str]) -> str:
    return (login or "").strip().lower()


# Phase 3B.1: issue-level bounties are bounded in practice. Zero rewards and
# absurd/satirical magnitudes (e.g. "$99999999", "~$10^80") are not credible
# payment evidence -> they fail closed to SUSPECTED instead of VERIFIED.
MAX_PLAUSIBLE_ISSUE_BOUNTY = 10_000_000


def _money_value(token: str) -> int:
    digits = re.sub(r"[^\d]", "", token or "")
    if not digits:
        return 0
    try:
        return int(digits)
    except ValueError:
        return 0


def money_is_plausible(token: str) -> bool:
    v = _money_value(token)
    return 0 < v <= MAX_PLAUSIBLE_ISSUE_BOUNTY


def _iter_money_tokens(text: str):
    """Credible money tokens: plausible value, not immediately an exponent."""
    for m in _MONEY_RE.finditer(text or ""):
        if re.match(r"\s*\^\s*\d", (text or "")[m.end():]):
            continue
        yield m.group(0)


def has_plausible_money(text: str) -> bool:
    """True if the text contains a credible monetary amount.

    Phase 8: an amount immediately followed by an exponent ("$10^80") is not a
    credible bounty — the digits are part of a satirical magnitude, not a price.
    """
    return any(money_is_plausible(tok) for tok in _iter_money_tokens(text))


def is_trusted_bounty_bot(actor: Optional[str]) -> bool:
    return _norm_login(actor) in TRUSTED_BOUNTY_BOTS


def is_authorized_issue_evidence(evidence: Evidence) -> bool:
    if is_trusted_bounty_bot(evidence.actor):
        return True
    return (evidence.actor_association or "").strip().upper() in AUTHORIZED_ISSUE_ASSOCIATIONS


def _local_paid_sentence(text: str) -> Optional[str]:
    """Return the narrowest text unit with BOTH plausible money and reward semantics.

    Phase 3B.1: money in one paragraph + 'reward' elsewhere must NOT produce a
    claim, and zero / implausible magnitudes are not credible payment evidence.
    Phase 8: additionally accept ONE tightly-bounded adjacent-line form
    ("Reward:" then a single non-empty money line) — never across paragraphs.
    Phase 9: locality is evaluated per LINE and then per SENTENCE inside that
    line (a sentence never crosses a newline), so an unrelated amount elsewhere
    in the body can never become the claim of the winning evidence.
    """
    for line in (text or "").splitlines():
        for sentence in _SENTENCE_SPLIT_RE.split(line):
            s = sentence.strip()
            if s and has_plausible_money(s) and _REWARD_RE.search(s):
                return s[:240]
    return _structured_adjacent_claim(text)


# Phase 8: field-only lines. The amount must be on the immediately following
# non-empty line (maximum distance: one non-empty line).
_REWARD_FIELD_WORDS = frozenset({
    "reward", "rewards", "bounty", "bounties", "bounty amount", "bounties amount",
    "solver reward", "prize", "prizes", "payout", "payouts", "compensation",
    "bounty reward", "reward amount",
})

# Bounded qualifiers that may prefix a field label ("Real Reward:").
_FIELD_QUALIFIERS = frozenset({
    "real", "total", "current", "actual", "final", "approximate", "estimated",
    "exact", "maximum", "max", "minimum", "min", "the",
})


def _normalize_field_line(line: str) -> str:
    """Reduce a field-only line to its label, tolerating common decorations.

    Handles "**Reward:**", "- Solver reward", "Bounty Amount:", bilingual
    "### 真实赏金（USD）/ Real Reward" (English segment after the last slash)
    and qualifier prefixes such as "Real Reward".
    """
    s = (line or "").strip()
    for ch in ("*", "_", "`", "#", ">", "-", "+"):
        if s.startswith(ch):
            s = s.lstrip(ch).strip()
    s = s.rstrip("*_`").strip()
    s = s.rstrip(":=—–-").strip().strip("*_`").strip()
    for sep in ("/", "|", ":"):
        if sep in s:
            s = s.rsplit(sep, 1)[-1].strip()
    s = re.sub(r"\s+", " ", s).strip("*_`").strip().lower()
    words = s.split()
    while words and words[0] in _FIELD_QUALIFIERS:
        words.pop(0)
    return " ".join(words)


def _structured_adjacent_claim(text: str) -> Optional[str]:
    lines = (text or "").splitlines()
    for i, line in enumerate(lines):
        if _normalize_field_line(line) not in _REWARD_FIELD_WORDS:
            continue
        for nxt in lines[i + 1:]:
            nxt_s = nxt.strip()
            if not nxt_s:
                continue
            if has_plausible_money(nxt_s):
                return f"{line.strip()} {nxt_s}"[:240]
            break
    return None


def _is_negative_sentence(sentence: str) -> bool:
    return any(neg.search(sentence) for neg in _NEGATIVE_RES)


# Phase 9: text that DESCRIBES or reproduces someone else's reward text is not an
# offer on this issue (observed live in a "field note" that quoted another
# project's mirrored reward). Bounded, explicit phrases only.
_THIRD_PARTY_REPORT_RES = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bsource\s+contain(?:s|ing)\b",
        r"\bwas\s+mirrored\b",
        r"\bmirrored\s+(?:with|by|from)\b",
        r"\bcopied\s+(?:from|by)\b",
        r"\bfield\s+note\b",
        r"\bobserved\s+(?:output|in\s+source)\b",
        r"\bsearch\s+result\b[^\n]{0,40}\b(?:bounty|reward)\b",
        # Phase 10: local third-party context only — a bare "report"/"example"/
        # "documentation" word is NOT suppressed on its own.
        r"\b(?:this\s+|the\s+)?report\s+describes\b",
        r"\banother\s+(?:repo|repository|project|issue)\b",
        r"\bexample\s+(?:output|reward|bounty|text)\b",
        r"\bdocumentation\s+shows\b",
        r"\bdocs?\s+show\b",
    )
]


def _is_third_party_report(sentence: str) -> bool:
    return any(report.search(sentence) for report in _THIRD_PARTY_REPORT_RES)


def _first_claim_line(text: str) -> str:
    local = _local_paid_sentence(text)
    if local:
        return local
    return text.strip()[:240]


def _first_match_line(text: str, pattern: re.Pattern) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s and pattern.search(s):
            return s[:240]
    m = pattern.search(text)
    if m:
        return text[max(0, m.start() - 60):m.end() + 60].strip()[:240]
    return text.strip()[:240]


def _strength(authorized: bool) -> EvidenceStrength:
    return EvidenceStrength.AUTHORIZED if authorized else EvidenceStrength.WEAK


def extract_issue_evidence(
    text: str,
    *,
    source_kind: str,
    source_url: Optional[str],
    actor: Optional[str],
    actor_association: Optional[str],
    timestamp: Optional[str] = None,
) -> List[Evidence]:
    if not text or not text.strip():
        return []
    assoc = (actor_association or "").strip().upper()
    authorized = assoc in AUTHORIZED_ISSUE_ASSOCIATIONS or is_trusted_bounty_bot(actor)
    evs: List[Evidence] = []

    cmd = _BOUNTY_CMD_RE.search(text)
    if cmd:
        # Phase 3B.1: `/bounty` alone is a discovery signal, not proof of payment.
        # supports_paid_claim requires a monetary anchor in the command tail.
        tail = cmd.group(1) or ""
        cmd_has_money = has_plausible_money(tail)
        evs.append(Evidence(
            evidence_type=EvidenceType.BOUNTY_COMMAND.value,
            source_url=source_url,
            source_kind=source_kind,
            actor=actor,
            actor_association=actor_association,
            timestamp=timestamp,
            extracted_claim=cmd.group(0).strip()[:240],
            confidence=0.90 if cmd_has_money else 0.50,
            evidence_strength=_strength(authorized),
            supports_paid_claim=cmd_has_money,
        ))

    local_claim = _local_paid_sentence(text)
    if (local_claim and not _is_negative_sentence(local_claim)
            and not _is_third_party_report(local_claim)):
        evs.append(Evidence(
            evidence_type=EvidenceType.EXPLICIT_REWARD.value,
            source_url=source_url,
            source_kind=source_kind,
            actor=actor,
            actor_association=actor_association,
            timestamp=timestamp,
            extracted_claim=local_claim,
            confidence=0.85,
            evidence_strength=_strength(authorized),
            supports_paid_claim=True,
        ))

    login = _norm_login(actor)
    looks_bot = bool(_BOT_LOGIN_RE.search(login)) or assoc == "BOT"
    if looks_bot and _BOT_CONFIRM_RE.search(text):
        trusted = login in TRUSTED_BOUNTY_BOTS
        evs.append(Evidence(
            evidence_type=EvidenceType.PLATFORM_BOT_CONFIRMATION.value,
            source_url=source_url,
            source_kind=source_kind,
            actor=actor,
            actor_association=actor_association,
            timestamp=timestamp,
            extracted_claim=_first_match_line(text, _BOT_CONFIRM_RE),
            confidence=0.80,
            evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED if trusted else EvidenceStrength.WEAK,
            supports_paid_claim=trusted,
        ))

    for neg in _NEGATIVE_RES:
        if neg.search(text):
            evs.append(Evidence(
                evidence_type=EvidenceType.NEGATIVE_POLICY.value,
                source_url=source_url,
                source_kind=source_kind,
                actor=actor,
                actor_association=actor_association,
                timestamp=timestamp,
                extracted_claim=_first_match_line(text, neg),
                confidence=0.90,
                evidence_strength=EvidenceStrength.FIRST_PARTY if authorized else EvidenceStrength.WEAK,
                supports_paid_claim=False,
                scope=EvidenceScope.PAID_ISSUE,
            ))
            break

    return evs


def authorized_negative_evidence(candidate: Candidate) -> List[Evidence]:
    """Phase 3B.1 + 3C.1: only authorized actors may disqualify a paid issue,
    and only with negatives from a paid domain (legacy GENERAL data included)."""
    return [
        e for e in candidate.evidences
        if e.evidence_type == EvidenceType.NEGATIVE_POLICY.value
        and e.confidence >= 0.60
        and e.scope in PAID_EVIDENCE_SCOPES
        and is_authorized_issue_evidence(e)
    ]


# ── Phase 6: claimability (is the WORK claimable now?) ────────────────────────
# Claimability is a separate dimension from payment proof. All patterns are
# line/sentence-local and require work/bounty context, so a bare "assigned",
# "reserved" or "closed" never matches on its own.

WORK_CONTEXT = r"(?:work|bounty|bounties|reward|rewards|claim|claims|task|issue|submission|competition|contributor|contributors)"

# (pattern, needs_work_context_on_matched_line) — context-local by construction so
# unrelated phrases ("this API is no longer available") never block a bounty.
_UNAVAILABLE_RES = [
    (re.compile(p, re.IGNORECASE), ctx)
    for p, ctx in (
        # structured platform fields (see parse_structured_claimability_state)
        (r"work\s+state[\s*:`\"']{0,8}(?:unavailable|closed|taken|claimed)\b", False),
        (r"competition\s+state[\s*:`\"']{0,8}(?:exclusive_claim|closed|claimed|unavailable)\b", False),
        # explicit statements
        (r"\bnot\s+available\b", True),
        (r"\bnot\s+accepting\s+(?:submissions|claims|applications|contributions)\b", False),
        (r"\balready\s+claimed\b", False),
        (r"\balready\s+assigned\b", True),
        (r"\bcurrently\s+assigned\b", True),
        (r"\bbount(?:y|ies)\s+(?:is\s+)?reserved\b", False),
        (r"\breserved\s+for\s+@?[a-z0-9_-]+", True),
        (r"\bwork\s+in\s+progress\b", False),
        (r"\bin\s+progress\b", True),
        (r"\bcurrently\s+being\s+worked\s+on\b", False),
        (r"\bsomeone\s+is\s+working\s+on\s+this\b", False),
        (r"\bwinner\s+(?:has\s+been\s+)?selected\b", True),
        (r"\bsubmission\s+period\s+(?:has\s+)?ended\b", False),
        (r"\bclaiming\s+(?:is\s+)?closed\b", False),
        (r"\bapplications?\s+(?:are\s+)?closed\b", True),
        (r"\bno\s+longer\s+(?:available|accepting)\b", True),
    )
]

_AVAILABLE_RES = [
    (re.compile(p, re.IGNORECASE), ctx)
    for p, ctx in (
        (r"work\s+state[\s*:`\"']{0,8}(?:available|open|unclaimed)\b", False),
        (r"\bavailable\s+to\s+work\s+on\b", False),
        (r"\bavailable\s+bount(?:y|ies)\b", False),
        (r"\bbount(?:y|ies)\s+(?:is|are)\s+available\b", False),
        (r"\bopen\s+for\s+claims?\b", False),
        (r"\bopen\s+for\s+contributors?\b", False),
        (r"\bopen\s+for\s+submissions?\b", False),
        (r"\bunclaimed\b", False),
        (r"\bclaim\s+this\s+bount(?:y|ies)\b", False),
        (r"\blooking\s+for\s+(?:a\s+)?contributors?\b", False),
        (r"\bup\s+for\s+grabs\b", False),
        (r"\bstill\s+open\s+to\s+contributors?\b", False),
    )
]

# Strong (but supporting-only) labels.
_UNAVAILABLE_LABELS = frozenset({"claimed", "assigned", "in progress", "work in progress",
                                 "reserved", "taken", "in-progress"})
# Phase 7 recovery needs TWO independent labels: an opportunity label AND an
# openness label (never a single bounty label).
_BOUNTY_LABELS = frozenset({"bounty", "bounties", "reward", "paid"})
_OPENNESS_LABELS = frozenset({"help wanted", "up for grabs", "good first issue", "available"})

_STRUCTURED_FIELD_RE = re.compile(
    r"(?:(?:current|curr)[_\s]+)?(work|competition|claim|solver|bounty)[_\s]*(?:state|status)"
    r"[\s*:`\"'=—–-]{0,10}([a-z_ -]{2,24})",
    re.IGNORECASE,
)
_STRUCTURED_UNAVAILABLE = frozenset({"unavailable", "closed", "taken", "claimed", "reserved",
                                     "exclusive_claim", "in_progress", "wip", "solved"})
_STRUCTURED_AVAILABLE = frozenset({"available", "open", "unclaimed", "claimable", "open_for_claims"})


def parse_structured_claimability_state(text: str) -> tuple:
    """Parse structured claimability fields, tolerating markdown variations.

    Handles (observed live): "Current work state: unavailable",
    "**  Current work state:** `unavailable`", "work_state = available",
    "Work State — claimed". Returns (ClaimabilityStatus|None, matched claim).
    """
    if not text:
        return None, ""
    for match in _STRUCTURED_FIELD_RE.finditer(text):
        raw = match.group(2).strip().strip("`*_ ").lower().replace(" ", "_").replace("-", "_")
        if raw in _STRUCTURED_UNAVAILABLE:
            return ClaimabilityStatus.UNAVAILABLE, match.group(0).strip()[:160]
        if raw in _STRUCTURED_AVAILABLE:
            return ClaimabilityStatus.CLAIMABLE, match.group(0).strip()[:160]
    return None, ""


def _line_is_work_context(line: str) -> bool:
    return bool(re.search(WORK_CONTEXT, line or "", re.IGNORECASE)) or "@" in (line or "")


def _match_in_text(text: str, table: List[tuple]) -> Optional[str]:
    """First line-local match; context-flagged patterns need a work-context line."""
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        for pattern, needs_context in table:
            if pattern.search(line):
                if needs_context and not _line_is_work_context(line):
                    continue
                return line[:200]
    return None


def _signal_authority(actor, association) -> EvidenceStrength:
    if is_trusted_bounty_bot(actor):
        return EvidenceStrength.AUTHORIZED
    if (association or "").strip().upper() in AUTHORIZED_ISSUE_ASSOCIATIONS:
        return EvidenceStrength.AUTHORIZED
    return EvidenceStrength.WEAK


def extract_claimability_signals(candidate: Candidate) -> List[ClaimabilitySignal]:
    """Phase 7: all claimability signals from body + comments, with authority/time.

    Sources: issue body (full text, timestamped by issue updatedAt) and each
    retained comment (timestamped by last edit else creation). Labels/assignees
    are structural factors handled by the resolver, not textual signals.
    """
    signals: List[ClaimabilitySignal] = []

    def add(text, source_kind, actor, association, timestamp, source_url):
        if not text or not text.strip():
            return
        status, claim = parse_structured_claimability_state(text)
        if status is None:
            claim = _match_in_text(text, _UNAVAILABLE_RES)
            if claim:
                status = ClaimabilityStatus.UNAVAILABLE
            else:
                claim = _match_in_text(text, _AVAILABLE_RES)
                if claim:
                    status = ClaimabilityStatus.CLAIMABLE
        if status is None:
            return
        signals.append(ClaimabilitySignal(
            status=status,
            authority=_signal_authority(actor, association),
            source_kind=source_kind,
            source_url=source_url or "",
            actor=actor or "",
            actor_association=association or "",
            timestamp=timestamp or "",
            extracted_claim=claim or "",
        ))

    body_text = candidate.issue_body_full or candidate.body_content or ""
    add(body_text, "issue_body", None, candidate.issue_author_association,
        candidate.issue_body_effective_at or candidate.issue_updated_at, candidate.issue_url)
    for c in candidate.issue_comments:
        add(c.body, "issue_comment", c.author, c.author_association,
            c.effective_at or c.created_at, c.url)
    return signals


def resolve_current_claimability(
    signals: List[ClaimabilitySignal], candidate: Candidate,
) -> tuple:
    """Phase 7: deterministic current-state resolution.

    Precedence:
      1. GitHub CLOSED                                   -> UNAVAILABLE (absolute)
      2. latest AUTHORITATIVE textual signal wins
         - equal timestamps with conflicting states      -> CONFLICTED
      3. unauthorized unavailable claim (unresolved)      -> CONFLICTED
      4. unavailable label / assignee ambiguity           -> CONFLICTED
      5. multi-signal recovery rule (documented below)    -> CLAIMABLE
      6. otherwise                                        -> UNKNOWN
    """
    if (candidate.issue_state or "OPEN").strip().upper() == "CLOSED":
        return ClaimabilityStatus.UNAVAILABLE, "GitHub issue state is CLOSED"

    authoritative = [s for s in signals if s.is_authoritative]
    unauthorized = [s for s in signals if not s.is_authoritative]

    if authoritative:
        latest_ts = max(s.timestamp or "" for s in authoritative)
        latest = [s for s in authoritative if (s.timestamp or "") == latest_ts]
        statuses = {s.status for s in latest}
        who = latest[0]
        label = f"{who.actor or 'issue author'} ({who.actor_association or 'OWNER'}) {who.source_kind}"
        stamp = f" at {latest_ts}" if latest_ts else " (no timestamp)"
        if len(statuses) > 1:
            return ClaimabilityStatus.CONFLICTED, (
                f"conflicting authoritative claimability signals{stamp}: "
                f"{sorted(s.status.value for s in latest)}")
        if who.status == ClaimabilityStatus.UNAVAILABLE:
            return ClaimabilityStatus.UNAVAILABLE, (
                f"latest authoritative {label}{stamp}: {who.extracted_claim}")
        return ClaimabilityStatus.CLAIMABLE, (
            f"latest authoritative {label}{stamp}: {who.extracted_claim}")

    labels = {(lb or "").strip().lower() for lb in candidate.issue_labels}

    if any(s.status == ClaimabilityStatus.UNAVAILABLE for s in unauthorized):
        claim = next(s.extracted_claim for s in unauthorized
                     if s.status == ClaimabilityStatus.UNAVAILABLE)
        return ClaimabilityStatus.CONFLICTED, (
            f"unauthorized comment claims unavailability: {claim} "
            f"(no later authoritative state resolves it)")

    if labels & _UNAVAILABLE_LABELS:
        return ClaimabilityStatus.CONFLICTED, (
            f"unavailable-looking label present: {sorted(labels & _UNAVAILABLE_LABELS)}")

    if candidate.issue_assignees:
        return ClaimabilityStatus.CONFLICTED, (
            f"Issue is assigned ({', '.join(candidate.issue_assignees[:3])}); "
            f"ownership/active work unclear")

    # Safe recall recovery: two INDEPENDENT label families, still unassigned/open.
    recovery_labels = sorted((labels & _BOUNTY_LABELS) | (labels & _OPENNESS_LABELS))
    if (labels & _BOUNTY_LABELS) and (labels & _OPENNESS_LABELS):
        return ClaimabilityStatus.CLAIMABLE, (
            f"OPEN + unassigned + labels{sorted(labels)} + no negative state "
            f"(recovery via independent labels {recovery_labels})")

    return ClaimabilityStatus.UNKNOWN, "No deterministic claimability signal"


def evaluate_issue_claimability(candidate: Candidate) -> tuple:
    """Phase 6/7: canonical (ClaimabilityStatus, reason).

    Thin composition: extract signals (regex) -> resolve current state (precedence
    and time). Payment is a separate domain and is never touched here.
    """
    return resolve_current_claimability(extract_claimability_signals(candidate), candidate)


DEFAULT_PAID_ISSUE_FRESH_DAYS = 180
DEFAULT_PAID_ISSUE_STALE_DAYS = 365


def _parse_ts(value: Optional[str]) -> Optional[datetime]:
    if not value or not isinstance(value, str) or not value.strip():
        return None
    clean = value.strip()
    try:
        dt = datetime.fromisoformat(clean.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = datetime.strptime(clean, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _age_days(value: Optional[str], now: datetime) -> Optional[int]:
    """Whole (truncated) days since `value`. Day granularity keeps the configured
    boundaries exact: an age of exactly `fresh_days` is FRESH, exactly
    `stale_days` is still UNKNOWN."""
    dt = _parse_ts(value)
    if dt is None:
        return None
    return int((now - dt).total_seconds() // 86400.0)


def _latest_authoritative_activity(candidate: Candidate) -> tuple:
    """(timestamp, description) for the newest AUTHORIZED opportunity signal.

    Only maintainer-level statements (payment authority or claimability
    authority) count as evidence that the opportunity is alive; random
    commenter activity never does.
    """
    candidates: List[tuple] = []
    for s in extract_payment_signals(candidate):
        if s.is_authoritative and s.timestamp:
            candidates.append((s.timestamp,
                               f"{s.actor_association or 'authorized'} {s.state} payment statement"))
    for s in extract_claimability_signals(candidate):
        if s.is_authoritative and s.timestamp:
            candidates.append((s.timestamp,
                               f"{s.actor_association or 'authorized'} "
                               f"{s.status.value} availability statement"))
    if not candidates:
        return None, ""
    best = max(candidates, key=lambda t: (_parse_ts(t[0]) or datetime.min.replace(tzinfo=timezone.utc),
                                          t[1]))
    return best[0], best[1]


def _latest_relevant_activity(candidate: Candidate) -> Optional[str]:
    """Newest deterministic timestamp about this issue (diagnostic only)."""
    stamps = [
        candidate.issue_created_at,
        candidate.issue_body_effective_at,
        candidate.issue_updated_at,
    ]
    for c in candidate.issue_comments:
        stamps.append(c.effective_at or c.created_at)
    auth_ts, _ = _latest_authoritative_activity(candidate)
    stamps.append(auth_ts)
    valid = [s for s in stamps if _parse_ts(s) is not None]
    if not valid:
        return None
    return max(valid, key=lambda s: _parse_ts(s))


def evaluate_issue_freshness(
    candidate: Candidate,
    fresh_days: int = DEFAULT_PAID_ISSUE_FRESH_DAYS,
    stale_days: int = DEFAULT_PAID_ISSUE_STALE_DAYS,
    now: Optional[datetime] = None,
) -> tuple:
    """Phase 10: (FreshnessStatus, reason, last_relevant_activity_at).

    Age is measured from the OPPORTUNITY's creation, so general/random activity
    can never make an old offer look live; only an authoritative current-state
    statement within `fresh_days` revives it. Freshness never replaces payment
    or claimability — it only says whether the offer is live right now.
    """
    now = now or datetime.now(timezone.utc)
    last_activity = _latest_relevant_activity(candidate)
    last_activity_days = _age_days(last_activity, now)

    created = candidate.issue_created_at or candidate.issue_body_effective_at
    age = _age_days(created, now)
    if age is None:
        # Cannot measure opportunity age; general comment activity is NOT a
        # substitute (it proves someone wrote, not that the offer is live).
        return (FreshnessStatus.UNKNOWN,
                "UNKNOWN: no deterministic issue timestamp available", "", -1)

    activity_note = (f", last relevant activity {last_activity_days} days ago"
                     if last_activity_days is not None else ", no relevant activity timestamp")

    if age <= fresh_days:
        return (FreshnessStatus.FRESH,
                f"FRESH: opportunity is {age} days old (<= {fresh_days}d){activity_note}",
                last_activity or "", age)

    auth_ts, auth_desc = _latest_authoritative_activity(candidate)
    auth_days = _age_days(auth_ts, now)
    if auth_days is not None and auth_days <= fresh_days:
        return (FreshnessStatus.REVIVED,
                f"REVIVED: {auth_desc} at {auth_ts} ({auth_days} days ago) "
                f"revives a {age}-day-old opportunity",
                last_activity or auth_ts or "", age)

    if age <= stale_days:
        return (FreshnessStatus.UNKNOWN,
                f"UNKNOWN: opportunity is {age} days old, no authoritative activity "
                f"within {fresh_days}d{activity_note}",
                last_activity or "", age)

    last_auth_note = (f"no authoritative opportunity activity for {auth_days} days"
                      if auth_days is not None else "no authoritative opportunity activity")
    return (FreshnessStatus.STALE,
            f"STALE: opportunity is {age} days old (> {stale_days}d) and "
            f"{last_auth_note}",
            last_activity or "", age)


def age_bucket(age_days: int) -> str:
    """Phase 10: diagnostic bucket for the OPPORTUNITY age (never a gate)."""
    if age_days is None or age_days < 0:
        return "unknown"
    if age_days <= 30:
        return "0-30d"
    if age_days <= 90:
        return "31-90d"
    if age_days <= 180:
        return "91-180d"
    if age_days <= 365:
        return "181-365d"
    return ">365d"


def has_explicit_negative_issue_evidence(candidate: Candidate) -> bool:
    if candidate.signals.is_discontinued:
        return True
    return bool(authorized_negative_evidence(candidate))


def detect_platform(texts: List[str]) -> Optional[str]:
    for t in texts:
        m = _PLATFORM_RE.search(t or "")
        if m:
            return m.group(1).capitalize()
    return None


def detect_bounty_amount(texts: List[str]) -> Optional[str]:
    for t in texts:
        for tok in _iter_money_tokens(t):
            if money_is_plausible(tok):
                return tok.strip()
    for t in texts:
        m = _MONEY_RE.search(t or "")
        if m:
            return m.group(0).strip()
    return None


def extract_amount_from_evidence(evidence: Optional[Evidence]) -> str:
    """Phase 9: the canonical amount of one evidence — its claim text ONLY.

    Never falls back to unrelated money elsewhere in the document, so the
    output amount always matches the winning payment evidence.
    """
    if evidence is None:
        return "unknown"
    claim = evidence.extracted_claim or ""
    for tok in _iter_money_tokens(claim):
        if money_is_plausible(tok):
            return tok.strip()
    return "unknown"


def _result(
    candidate: Candidate,
    status: str,
    opp_types: List[OpportunityType],
    score: int,
    reason: str,
    deep_review: bool,
    claimability: ClaimabilityStatus = ClaimabilityStatus.UNKNOWN,
    claim_reason: str = "",
    payment_verified: bool = False,
    payment_state: str = "",
    payment_source: str = "",
    winning: Optional[PaymentSignal] = None,
    freshness: FreshnessStatus = FreshnessStatus.UNKNOWN,
    fresh_reason: str = "",
    last_activity: Optional[str] = None,
    fresh_age: int = -1,
) -> VerificationResult:
    texts = [candidate.body_content] + [e.extracted_claim for e in candidate.evidences]
    win_ev = winning.evidence if winning is not None else None
    return VerificationResult(
        candidate_id=candidate.candidate_id,
        target_url=candidate.target_url,
        candidate_kind=CandidateKind.ISSUE,
        verification_status=status,
        opportunity_types=opp_types,
        legitimacy_score=score,
        evidences=list(candidate.evidences),
        payout_platform=candidate.signals.payout_platform or detect_platform(texts) or "unknown",
        funding_scale=_canonical_payment_amount(candidate, payment_state, winning),
        reasoning=reason,
        roi_summary=reason,
        priority_score="High Priority" if status == VERIFICATION_VERIFIED else "Review Required",
        suggested_rule="issue-bounty",
        repo_summary=(candidate.issue_title or "")[:300],
        requires_deep_review=deep_review,
        claimability_status=claimability.value,
        claimability_reason=claim_reason,
        payment_verified=payment_verified,
        payment_state=payment_state,
        payment_source=payment_source,
        winning_payment_evidence=win_ev,
        payment_evidence_type=win_ev.evidence_type if win_ev else "",
        payment_actor=win_ev.actor or "" if win_ev else "",
        payment_timestamp=win_ev.timestamp or "" if win_ev else "",
        payment_claim=win_ev.extracted_claim or "" if win_ev else "",
        payment_source_url=win_ev.source_url or "" if win_ev else "",
        freshness_status=freshness,
        freshness_reason=fresh_reason,
        last_relevant_activity_at=last_activity or "",
        freshness_age_days=fresh_age,
        actionability_kind="actionable_task",
        program_active=status == VERIFICATION_VERIFIED,
        external_eligible=status == VERIFICATION_VERIFIED,
        current_entry_point=candidate.issue_url or candidate.target_url or "",
    )


PAYMENT_POSITIVE = "positive"
PAYMENT_NEGATIVE = "negative"
PAYMENT_CONFLICTED = "conflicted"
PAYMENT_UNKNOWN = "unknown"

# Deterministic primary-source order for the metric breakdown.
_PAYMENT_SOURCE_RANK = {"trusted_bot": 0, "issue_title": 1, "issue_body": 2, "issue_comment": 3}


def extract_payment_signals(candidate: Candidate) -> List[PaymentSignal]:
    """Phase 8: dated positive/negative payment statements from current evidence.

    Positive = issue-specific paid evidence that supports a paid claim.
    Negative = paid-domain negative policy evidence.
    Neither labels nor platform links alone are payment evidence.
    """
    signals: List[PaymentSignal] = []
    for e in candidate.evidences:
        if (e.evidence_type in ISSUE_SPECIFIC_PAID_TYPES and e.supports_paid_claim
                and e.confidence >= 0.70):
            state = PAYMENT_POSITIVE
        elif (e.evidence_type == EvidenceType.NEGATIVE_POLICY.value
                and e.confidence >= 0.60 and e.scope in PAID_EVIDENCE_SCOPES):
            state = PAYMENT_NEGATIVE
        else:
            continue
        authority = _strength(is_authorized_issue_evidence(e))
        if e.evidence_strength == EvidenceStrength.PLATFORM_CONFIRMED:
            authority = EvidenceStrength.PLATFORM_CONFIRMED
        signals.append(PaymentSignal(
            state=state,
            authority=authority,
            timestamp=e.timestamp or "",
            source_kind=e.source_kind or "",
            source_url=e.source_url or "",
            actor=e.actor or "",
            actor_association=e.actor_association or "",
            evidence=e,
        ))
    return signals


def resolve_current_payment_state(signals: List[PaymentSignal]) -> tuple:
    """Phase 8: (state, reason, winning_signals). Latest authoritative state wins.

    Only authoritative signals participate. Equal-time authoritative conflict is
    CONFLICTED (never list order). Undated authoritative signals cannot be
    ordered, so an opposing undated state also fails to CONFLICTED.
    """
    authoritative = [s for s in signals if s.is_authoritative]
    if not authoritative:
        return PAYMENT_UNKNOWN, "No authoritative payment statement", []

    dated = [s for s in authoritative if s.timestamp]
    undated = [s for s in authoritative if not s.timestamp]

    if not dated:
        # No timestamps at all: opposing authoritative states are equal-time
        # conflict (never resolved by list order).
        states = {s.state for s in authoritative}
        if len(states) > 1:
            return (PAYMENT_CONFLICTED,
                    "Conflicting authoritative payment statements without timestamps",
                    authoritative)
        if authoritative[0].state == PAYMENT_NEGATIVE:
            return (PAYMENT_NEGATIVE,
                    f"Undated authoritative negative: "
                    f"{authoritative[0].evidence.extracted_claim[:100]}", authoritative)
        return PAYMENT_POSITIVE, "Authoritative positive (no timestamp)", authoritative

    latest_ts = max(s.timestamp for s in dated)
    at_latest = [s for s in dated if s.timestamp == latest_ts]
    states = {s.state for s in at_latest}
    if len(states) > 1:
        return (PAYMENT_CONFLICTED,
                f"Conflicting authoritative payment statements at {latest_ts}", at_latest)

    state = at_latest[0].state
    opposite = [s for s in undated if s.state != state]
    if opposite:
        return (PAYMENT_CONFLICTED,
                f"Undated authoritative {opposite[0].state} cannot be ordered against "
                f"latest {state} at {latest_ts}", at_latest + opposite)

    ordered = sorted(at_latest, key=lambda s: (_PAYMENT_SOURCE_RANK.get(s.source_kind, 9),
                                              s.source_kind, s.actor or ""))
    who = ordered[0]
    return state, (
        f"latest authoritative {who.state} payment statement from "
        f"{who.actor or 'issue author'} ({who.actor_association or 'OWNER'}) "
        f"{who.source_kind} at {latest_ts}: {who.evidence.extracted_claim[:120]}"
    ), ordered


def _primary_payment_source(winning: List[PaymentSignal]) -> str:
    if not winning:
        return ""
    if any(s.evidence.evidence_strength == EvidenceStrength.PLATFORM_CONFIRMED for s in winning):
        return "trusted_bot"
    best = min(winning, key=lambda s: (_PAYMENT_SOURCE_RANK.get(s.source_kind, 9), s.source_kind))
    return best.source_kind or ""


_EVIDENCE_STRENGTH_RANK = {
    EvidenceStrength.PLATFORM_CONFIRMED: 4,
    EvidenceStrength.AUTHORIZED: 3,
    EvidenceStrength.FIRST_PARTY: 2,
    EvidenceStrength.WEAK: 1,
    EvidenceStrength.NONE: 0,
}


def select_winning_positive_signal(
    signals: List[PaymentSignal],
) -> Optional[PaymentSignal]:
    """Phase 9: THE canonical positive payment evidence (output money truth).

    Deterministic, never insertion order:
      1. newest timestamp among authoritative positive signals
      2. higher EvidenceStrength
      3. lower source rank (trusted_bot, issue_title, issue_body, issue_comment)
      4. source URL, actor, evidence type, claim text (stable serialization)
    """
    positives = [s for s in signals if s.is_authoritative and s.state == PAYMENT_POSITIVE]
    if not positives:
        return None
    dated = [s for s in positives if s.timestamp]
    pool = dated if dated else positives
    if dated:
        latest = max(s.timestamp for s in pool)
        pool = [s for s in pool if s.timestamp == latest]
    return min(pool, key=lambda s: (
        -_EVIDENCE_STRENGTH_RANK.get(s.evidence.evidence_strength, 0),
        _PAYMENT_SOURCE_RANK.get(s.source_kind, 9),
        s.source_url or "",
        s.actor or "",
        s.evidence.evidence_type,
        s.evidence.extracted_claim,
    ))


def _canonical_payment_amount(
    candidate: Candidate, state: str, winning: Optional[PaymentSignal],
) -> str:
    """Phase 9: current payable amount, from the winning evidence only.

    - a winning positive evidence exists      -> amount parsed from its claim
    - current state is negative or conflicted -> no current payable amount
    - no authoritative statement at all       -> legacy discovery hint (unchanged)
    """
    if winning is not None:
        return extract_amount_from_evidence(winning.evidence)
    if state in (PAYMENT_NEGATIVE, PAYMENT_CONFLICTED):
        return "unknown"
    texts = [candidate.body_content] + [e.extracted_claim for e in candidate.evidences]
    return candidate.signals.bounty_amount or detect_bounty_amount(texts) or "unknown"


def verify_paid_issue_payment(candidate: Candidate) -> tuple:
    """Phase 6/8: PAYMENT question only.

    Returns (status, opportunities, deep_review, reason, score, payment_state,
    payment_source). Unchanged Phase 3B authority rules (authorized actor, money
    anchor, locality, plausibility, negative authority, issue-specific
    evidence); Phase 8 adds temporal precedence so the LATEST authoritative
    payment state wins.
    """
    specific = [
        e for e in candidate.evidences
        if e.evidence_type in ISSUE_SPECIFIC_PAID_TYPES
        and e.supports_paid_claim
        and e.confidence >= 0.70
    ]
    stripped = [t for t in candidate.opportunity_types if t != OpportunityType.ISSUE_BOUNTY]
    authorized_pos = [e for e in specific if is_authorized_issue_evidence(e)]

    # Phase 8: the latest authoritative payment state outranks historical state.
    signals = extract_payment_signals(candidate)
    state, pay_reason, winning = resolve_current_payment_state(signals)
    source = _primary_payment_source(winning)
    # Phase 9: canonical winning positive evidence drives all money metadata.
    winner = select_winning_positive_signal(signals) if state == PAYMENT_POSITIVE else None

    if state == PAYMENT_CONFLICTED:
        return (VERIFICATION_SUSPECTED, stripped, True,
                f"Conflicting authorized payment evidence; requires review ({pay_reason})",
                2, state, source, None)
    if state == PAYMENT_NEGATIVE:
        return (VERIFICATION_NONE, [], False,
                f"Authorized negative/discontinued bounty evidence; failing closed ({pay_reason})",
                1, state, source, None)

    if not specific:
        return (VERIFICATION_SUSPECTED, stripped, True,
                "No issue-specific paid evidence; discovery signal only", 3, state, source, None)

    if not authorized_pos:
        return (VERIFICATION_SUSPECTED, stripped, True,
                "Issue-specific evidence exists but actor is unauthorized", 4, state, source, None)

    score = min(8, 6 + (1 if len(authorized_pos) > 1 else 0)
                + (1 if any(e.evidence_strength == EvidenceStrength.PLATFORM_CONFIRMED for e in authorized_pos) else 0))
    first = winner.evidence if winner is not None else authorized_pos[0]
    return (VERIFICATION_VERIFIED, stripped, False,
            f"Authorized issue bounty confirmed by {first.actor or 'maintainer'} "
            f"({first.actor_association}) via {first.source_kind} "
            f"at {first.timestamp or 'unknown time'}: {first.extracted_claim[:120]} "
            f"[{pay_reason}]",
            score, state, source, winner)


def verify_paid_issue_candidate(
    candidate: Candidate,
    fresh_days: int = DEFAULT_PAID_ISSUE_FRESH_DAYS,
    stale_days: int = DEFAULT_PAID_ISSUE_STALE_DAYS,
    claimability_override: Optional[ClaimabilityStatus] = None,
    freshness_override: Optional[FreshnessStatus] = None,
    payment_suppressed: bool = False,
) -> VerificationResult:
    """Canonical issue-bounty decision (Phase 3B.1/6/8/10/11).

    The three override hooks exist ONLY for the Phase 11 semantic layer, which
    may promote claimability, revive freshness, or suppress payment that is
    really quoted context. Each is applied after the deterministic computation
    so CLOSED handling, payment authority, canonical amount and the money gate
    all still run unchanged.
    """
    if candidate.candidate_kind != CandidateKind.ISSUE:
        raise ValueError(f"Expected CandidateKind.ISSUE, got {candidate.candidate_kind}")

    # Phase 7: payment and claimability are independent domains. Payment is
    # evaluated first so the funnel's payment_verified population is honest even
    # when an issue is ruled unavailable. Claimability still owns the final sink.
    status, opp_stripped, deep_review, reason, score, pay_state, pay_source, winner = \
        verify_paid_issue_payment(candidate)
    if payment_suppressed and status == VERIFICATION_VERIFIED:
        # Phase 11: the only way semantics may touch payment — downgrade context
        # that is really quoted/third-party. Facts (amount, actor) never change.
        status, deep_review = VERIFICATION_SUSPECTED, True
        reason = f"Payment context suppressed by validated semantic review: {reason}"
    payment_ok = status == VERIFICATION_VERIFIED
    claimability, claim_reason = evaluate_issue_claimability(candidate)
    if (claimability_override is not None
            and claimability in (ClaimabilityStatus.UNKNOWN, ClaimabilityStatus.CONFLICTED)):
        # CLOSED already resolved to UNAVAILABLE above and is never overridden.
        claimability = claimability_override
        claim_reason = f"{claim_reason} [semantic override]"
    freshness, fresh_reason, last_activity, fresh_age = evaluate_issue_freshness(
        candidate, fresh_days, stale_days)
    if freshness_override is not None and freshness == FreshnessStatus.STALE:
        freshness = freshness_override
        fresh_reason = f"{fresh_reason} [semantic override]"

    def _fresh_kwargs():
        return dict(freshness=freshness, fresh_reason=fresh_reason,
                    last_activity=last_activity, fresh_age=fresh_age)

    if claimability == ClaimabilityStatus.UNAVAILABLE:
        return _result(candidate, VERIFICATION_NONE, [], 1,
                        f"Not claimable: {claim_reason}", False,
                        claimability=claimability, claim_reason=claim_reason,
                        payment_verified=payment_ok, payment_state=pay_state,
                        payment_source=pay_source, winning=winner, **_fresh_kwargs())

    if status != VERIFICATION_VERIFIED:
        return _result(candidate, status, opp_stripped, score, reason, deep_review,
                       claimability=claimability, claim_reason=claim_reason,
                       payment_verified=payment_ok, payment_state=pay_state,
                       payment_source=pay_source, winning=winner, **_fresh_kwargs())

    if claimability == ClaimabilityStatus.CLAIMABLE:
        opp = opp_stripped + ([OpportunityType.ISSUE_BOUNTY]
                              if OpportunityType.ISSUE_BOUNTY not in opp_stripped else [])
        # Phase 10: paid + claimable is not enough — the offer must be live now.
        if freshness in QUALIFYING_FRESHNESS:
            return _result(candidate, VERIFICATION_VERIFIED, opp, score,
                           f"{reason} | Claimable: {claim_reason} | {fresh_reason}", False,
                           claimability=claimability, claim_reason=claim_reason,
                           payment_verified=payment_ok, payment_state=pay_state,
                           payment_source=pay_source, winning=winner, **_fresh_kwargs())
        # Phase 10: not currently actionable. STALE is a decided outcome (the
        # historical payment evidence stays intact, the record is not nullified);
        # UNKNOWN needs review.
        stale = freshness == FreshnessStatus.STALE
        return _result(candidate, VERIFICATION_SUSPECTED, opp, score,
                       f"{reason} | Claimable: {claim_reason} | Not currently actionable — "
                       f"{fresh_reason}", not stale,
                       claimability=claimability, claim_reason=claim_reason,
                       payment_verified=payment_ok, payment_state=pay_state,
                       payment_source=pay_source, winning=winner, **_fresh_kwargs())

    # CONFLICTED or UNKNOWN: payment is proven but work availability is not.
    return _result(candidate, VERIFICATION_SUSPECTED, opp_stripped, score,
                   f"Payment verified but claimability is {claimability.value}: {claim_reason} | {reason}",
                   True, claimability=claimability, claim_reason=claim_reason,
                   payment_verified=payment_ok, payment_state=pay_state,
                   payment_source=pay_source, winning=winner, **_fresh_kwargs())
