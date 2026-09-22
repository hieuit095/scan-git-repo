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
    Evidence,
    EvidenceStrength,
    EvidenceType,
    OpportunityType,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
    VerificationResult,
)

AUTHORIZED_ISSUE_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})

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
    )
]


def _norm_login(login: Optional[str]) -> str:
    return (login or "").strip().lower()


def is_trusted_bounty_bot(actor: Optional[str]) -> bool:
    return _norm_login(actor) in TRUSTED_BOUNTY_BOTS


def is_authorized_issue_evidence(evidence: Evidence) -> bool:
    if is_trusted_bounty_bot(evidence.actor):
        return True
    return (evidence.actor_association or "").strip().upper() in AUTHORIZED_ISSUE_ASSOCIATIONS


def _first_claim_line(text: str) -> str:
    for line in text.splitlines():
        s = line.strip()
        if len(s) >= 3 and _MONEY_RE.search(s) and _REWARD_RE.search(s):
            return s[:240]
    m = _MONEY_RE.search(text)
    if m:
        return text[max(0, m.start() - 60):m.end() + 120].strip()[:240]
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
        evs.append(Evidence(
            evidence_type=EvidenceType.BOUNTY_COMMAND.value,
            source_url=source_url,
            source_kind=source_kind,
            actor=actor,
            actor_association=actor_association,
            timestamp=timestamp,
            extracted_claim=cmd.group(0).strip()[:240],
            confidence=0.90,
            evidence_strength=_strength(authorized),
            supports_paid_claim=True,
        ))

    if _MONEY_RE.search(text) and _REWARD_RE.search(text):
        evs.append(Evidence(
            evidence_type=EvidenceType.EXPLICIT_REWARD.value,
            source_url=source_url,
            source_kind=source_kind,
            actor=actor,
            actor_association=actor_association,
            timestamp=timestamp,
            extracted_claim=_first_claim_line(text),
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
            ))
            break

    return evs


def has_explicit_negative_issue_evidence(candidate: Candidate) -> bool:
    if candidate.signals.is_discontinued:
        return True
    return any(
        e.evidence_type == EvidenceType.NEGATIVE_POLICY.value and e.confidence >= 0.60
        for e in candidate.evidences
    )


def detect_platform(texts: List[str]) -> Optional[str]:
    for t in texts:
        m = _PLATFORM_RE.search(t or "")
        if m:
            return m.group(1).capitalize()
    return None


def detect_bounty_amount(texts: List[str]) -> Optional[str]:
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
    if candidate.candidate_kind != CandidateKind.ISSUE:
        raise ValueError(f"Expected CandidateKind.ISSUE, got {candidate.candidate_kind}")

    if has_explicit_negative_issue_evidence(candidate):
        return _result(candidate, VERIFICATION_NONE, [], 1,
                        "Explicit negative/discontinued bounty evidence; failing closed", False)

    if (candidate.issue_state or "OPEN").strip().upper() == "CLOSED":
        return _result(candidate, VERIFICATION_NONE, [], 1,
                        "Issue is CLOSED; not a currently claimable paid opportunity", False)

    specific = [
        e for e in candidate.evidences
        if e.evidence_type in ISSUE_SPECIFIC_PAID_TYPES
        and e.supports_paid_claim
        and e.confidence >= 0.70
    ]
    stripped = [t for t in candidate.opportunity_types if t != OpportunityType.ISSUE_BOUNTY]
    if not specific:
        return _result(candidate, VERIFICATION_SUSPECTED, stripped, 3,
                        "No issue-specific paid evidence; discovery signal only", True)

    authorized = [e for e in specific if is_authorized_issue_evidence(e)]
    if not authorized:
        return _result(candidate, VERIFICATION_SUSPECTED, stripped, 4,
                        "Issue-specific evidence exists but actor is unauthorized", True)

    score = min(8, 6 + (1 if len(authorized) > 1 else 0)
                + (1 if any(e.evidence_strength == EvidenceStrength.PLATFORM_CONFIRMED for e in authorized) else 0))
    opp = stripped + ([OpportunityType.ISSUE_BOUNTY] if OpportunityType.ISSUE_BOUNTY not in stripped else [])
    first = authorized[0]
    return _result(candidate, VERIFICATION_VERIFIED, opp, score,
                    f"Authorized issue bounty confirmed by {first.actor or 'maintainer'} "
                    f"({first.actor_association}): {first.extracted_claim[:120]}", False)
