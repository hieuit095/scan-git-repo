"""Phase 3B: deterministic paid-issue evidence extraction and verification.

Single home for issue-bounty policy. Scanner orchestrates; this module decides.
Discovery stays high-recall; verification stays strict.
"""

from __future__ import annotations

import re
from typing import List, Optional

from models import (
    Candidate,
    CandidateKind,
    AUTHORIZED_ISSUE_ASSOCIATIONS,
    Evidence,
    EvidenceScope,
    EvidenceStrength,
    EvidenceType,
    OpportunityType,
    PAID_EVIDENCE_SCOPES,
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

_MONEY = r"(?:\$\s*\d[\d,]*(?:\.\d{1,2})?|\b\d[\d,]*\s*(?:USD|USDC|USDT|dollars?)\b)"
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
        r"bount(?:y|ies)\s+(?:is\s+|are\s+)?(?:invalid|discontinued|ended|paused|removed|withdrawn)",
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


def has_plausible_money(text: str) -> bool:
    return any(money_is_plausible(m.group(0)) for m in _MONEY_RE.finditer(text or ""))


def is_trusted_bounty_bot(actor: Optional[str]) -> bool:
    return _norm_login(actor) in TRUSTED_BOUNTY_BOTS


def is_authorized_issue_evidence(evidence: Evidence) -> bool:
    if is_trusted_bounty_bot(evidence.actor):
        return True
    return (evidence.actor_association or "").strip().upper() in AUTHORIZED_ISSUE_ASSOCIATIONS


def _local_paid_sentence(text: str) -> Optional[str]:
    """Return the first sentence with BOTH plausible money and reward semantics.

    Phase 3B.1: money in one paragraph + 'reward' elsewhere must NOT produce a
    claim, and zero / implausible magnitudes are not credible payment evidence.
    """
    for sentence in _SENTENCE_SPLIT_RE.split(text):
        s = sentence.strip()
        if s and has_plausible_money(s) and _REWARD_RE.search(s):
            return s[:240]
    return None


def _is_negative_sentence(sentence: str) -> bool:
    return any(neg.search(sentence) for neg in _NEGATIVE_RES)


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
    if local_claim and not _is_negative_sentence(local_claim):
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
        for m in _MONEY_RE.finditer(t or ""):
            if money_is_plausible(m.group(0)):
                return m.group(0).strip()
    for t in texts:
        m = _MONEY_RE.search(t or "")
        if m:
            return m.group(0).strip()
    return None


def _result(
    candidate: Candidate,
    status: str,
    opp_types: List[OpportunityType],
    score: int,
    reason: str,
    deep_review: bool,
) -> VerificationResult:
    texts = [candidate.body_content] + [e.extracted_claim for e in candidate.evidences]
    return VerificationResult(
        candidate_id=candidate.candidate_id,
        target_url=candidate.target_url,
        candidate_kind=CandidateKind.ISSUE,
        verification_status=status,
        opportunity_types=opp_types,
        legitimacy_score=score,
        evidences=list(candidate.evidences),
        payout_platform=candidate.signals.payout_platform or detect_platform(texts) or "unknown",
        funding_scale=candidate.signals.bounty_amount or detect_bounty_amount(texts) or "unknown",
        reasoning=reason,
        roi_summary=reason,
        priority_score="High Priority" if status == VERIFICATION_VERIFIED else "Review Required",
        suggested_rule="issue-bounty",
        repo_summary=(candidate.issue_title or "")[:300],
        requires_deep_review=deep_review,
    )


def verify_paid_issue_candidate(candidate: Candidate) -> VerificationResult:
    """Canonical issue-bounty decision (Phase 3B.1).

    Precedence:
      CLOSED issue state            -> NONE  (authoritative regardless of commenters)
      AUTHORIZED negative + no authorized positive -> NONE
      AUTHORIZED positive + AUTHORIZED negative    -> SUSPECTED (conflict, review)
      unauthorized negative         -> ignored (cannot veto an authorized bounty)
      no issue-specific evidence    -> SUSPECTED
      issue-specific but unauthorized actor -> SUSPECTED
      authorized issue-specific paid evidence -> VERIFIED
    """
    if candidate.candidate_kind != CandidateKind.ISSUE:
        raise ValueError(f"Expected CandidateKind.ISSUE, got {candidate.candidate_kind}")

    specific = [
        e for e in candidate.evidences
        if e.evidence_type in ISSUE_SPECIFIC_PAID_TYPES
        and e.supports_paid_claim
        and e.confidence >= 0.70
    ]
    stripped = [t for t in candidate.opportunity_types if t != OpportunityType.ISSUE_BOUNTY]
    authorized_pos = [e for e in specific if is_authorized_issue_evidence(e)]
    authorized_neg = authorized_negative_evidence(candidate)

    if (candidate.issue_state or "OPEN").strip().upper() == "CLOSED":
        return _result(candidate, VERIFICATION_NONE, [], 1,
                        "Issue is CLOSED; not a currently claimable paid opportunity", False)

    if authorized_neg:
        if authorized_pos:
            return _result(candidate, VERIFICATION_SUSPECTED, stripped, 2,
                            "Conflicting authorized evidence: authorized negative vs authorized positive; requires review", True)
        return _result(candidate, VERIFICATION_NONE, [], 1,
                        "Authorized negative/discontinued bounty evidence; failing closed", False)

    if not specific:
        return _result(candidate, VERIFICATION_SUSPECTED, stripped, 3,
                        "No issue-specific paid evidence; discovery signal only", True)

    if not authorized_pos:
        return _result(candidate, VERIFICATION_SUSPECTED, stripped, 4,
                        "Issue-specific evidence exists but actor is unauthorized", True)

    score = min(8, 6 + (1 if len(authorized_pos) > 1 else 0)
                + (1 if any(e.evidence_strength == EvidenceStrength.PLATFORM_CONFIRMED for e in authorized_pos) else 0))
    opp = stripped + ([OpportunityType.ISSUE_BOUNTY] if OpportunityType.ISSUE_BOUNTY not in stripped else [])
    first = authorized_pos[0]
    return _result(candidate, VERIFICATION_VERIFIED, opp, score,
                    f"Authorized issue bounty confirmed by {first.actor or 'maintainer'} "
                    f"({first.actor_association}): {first.extracted_claim[:120]}", False)
