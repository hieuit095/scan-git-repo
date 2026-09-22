"""Phase 3C: deterministic friendliness (BUILD REPUTATION) policy.

Single home for friendly-repo evidence extraction, scoring and verification.
Discovery stays high-recall; this module decides. Friendliness is INDEPENDENT of
payment: `verify_friendly_repository()` may return VERIFIED while
`is_confirmed_paid` stays False.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from models import (
    Candidate,
    CandidateKind,
    Evidence,
    EvidenceScope,
    EvidenceStrength,
    EvidenceType,
    OpportunityType,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
    VerificationResult,
)

FRIENDLY_ACTIVE_DAYS = 730      # repo must have been updated within 2y to count as active
FRIENDLY_STALE_DAYS = 1095      # prefilter rejects repos with no updates within 3y

# Explicit, first-party policy text (README / CONTRIBUTING / GOVERNANCE).
_WELCOME_RES = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bwe\s+welcome\s+(?:all\s+)?(?:external\s+|community\s+)?contributions?\b",
        r"\bcontributions?\s+are\s+(?:always\s+)?welcome\b",
        r"\ball\s+contributions?\s+(?:are\s+)?welcome\b",
        r"\bpull\s+requests?\s+are\s+(?:always\s+)?welcome\b",
        r"\bprs?\s+are\s+(?:always\s+)?welcome\b",
        r"\b(?:external|community)\s+contributions?\s+(?:are\s+)?welcome\b",
        r"\bfirst[-\s]?time\s+contributors?\s+(?:are\s+)?(?:welcome|encouraged|supported)\b",
        r"\bwe\s+encourage\s+(?:external\s+|new\s+|first[-\s]?time\s+)?contributions?\b",
        r"\bcontributions?\s+welcome\b",
    )
]

_EXTERNAL_REJECT_RES = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bwe\s+do\s+not\s+accept\s+(?:external\s+|unsolicited\s+)?(?:pull\s+requests?|prs?|contributions?)\b",
        r"\bdo\s+not\s+accept\s+(?:external\s+|unsolicited\s+)?(?:pull\s+requests?|prs?|contributions?)\b",
        r"\bnot\s+accepting\s+(?:external\s+|unsolicited\s+)?(?:pull\s+requests?|prs?|contributions?)\b",
        r"\bexternal\s+contributions?\s+are\s+not\s+accepted\b",
        r"\bexternal\s+pull\s+requests?\s+are\s+not\s+accepted\b",
        r"\binternal\s+contributors?\s+only\b",
        r"\bmaintainers?\s+only\b",
        r"\bunsolicited\s+(?:prs?|pull\s+requests?)\s+(?:will\s+be\s+)?(?:closed|rejected|ignored)\b",
        r"\bno\s+external\s+contributions?\b",
        r"\bclosed\s+to\s+(?:external\s+)?contributions?\b",
    )
]

_GOOD_FIRST_RE = re.compile(r"good[-\s]?first[-\s]?issue", re.IGNORECASE)
_HELP_WANTED_RE = re.compile(r"help[-\s]?wanted", re.IGNORECASE)
_NEWCOMER_RE = re.compile(
    r"\bnew\s+contributors?\b|\bbeginner[-\s]?friendly\b|\bnewcomers?\b|"
    r"\bmentorship\b|\bmentoring\b|\bgetting\s+started\b",
    re.IGNORECASE,
)
_CONTRIB_GUIDE_RE = re.compile(
    r"contributing\.md|contribution\s+guidelines?|contributing\s+guide", re.IGNORECASE
)
_COC_RE = re.compile(r"code\s+of\s+conduct|coc\.md", re.IGNORECASE)
_AI_POLICY_RE = re.compile(
    r"\bai\b[^\n]{0,40}\b(?:contributions?|generated|assisted|policy|usage)\b", re.IGNORECASE
)

FRIENDLY_EVIDENCE_TYPES = frozenset({
    EvidenceType.CONTRIBUTIONS_WELCOME.value,
    EvidenceType.CONTRIBUTING_GUIDE.value,
    EvidenceType.GOOD_FIRST_ISSUE_SIGNAL.value,
    EvidenceType.HELP_WANTED_SIGNAL.value,
    EvidenceType.NEWCOMER_GUIDANCE.value,
    EvidenceType.CODE_OF_CONDUCT.value,
    EvidenceType.AI_CONTRIBUTION_POLICY.value,
})

# Onboarding / support signals (any one, combined with an explicit welcome).
ONBOARDING_EVIDENCE_TYPES = frozenset({
    EvidenceType.CONTRIBUTING_GUIDE.value,
    EvidenceType.GOOD_FIRST_ISSUE_SIGNAL.value,
    EvidenceType.HELP_WANTED_SIGNAL.value,
    EvidenceType.NEWCOMER_GUIDANCE.value,
    EvidenceType.CODE_OF_CONDUCT.value,
})

SCORE_WELCOME = 3
SCORE_CONTRIBUTING = 2
SCORE_GOOD_FIRST_OR_HELP_WANTED = 2
SCORE_NEWCOMER = 1
SCORE_CODE_OF_CONDUCT = 1
SCORE_RECENT_ACTIVITY = 1


def _first_match_line(text: str, pattern: re.Pattern) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s and pattern.search(s):
            return s[:240]
    m = pattern.search(text)
    if m:
        return text[max(0, m.start() - 60):m.end() + 60].strip()[:240]
    return text.strip()[:240]


def extract_friendly_evidence(
    text: str,
    *,
    source_kind: str,
    source_url: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> List[Evidence]:
    """Deterministic friendliness evidence from one document.

    All evidence carries supports_paid_claim=False: friendliness never proves payment.
    """
    if not text or not text.strip():
        return []
    evs: List[Evidence] = []

    def add(etype: str, pattern: re.Pattern, confidence: float, strength: EvidenceStrength) -> None:
        evs.append(Evidence(
            evidence_type=etype,
            source_url=source_url,
            source_kind=source_kind,
            timestamp=timestamp,
            extracted_claim=_first_match_line(text, pattern),
            confidence=confidence,
            evidence_strength=strength,
            supports_paid_claim=False,
        ))

    for pattern in _WELCOME_RES:
        if pattern.search(text):
            add(EvidenceType.CONTRIBUTIONS_WELCOME.value, pattern, 0.90, EvidenceStrength.FIRST_PARTY)
            break

    if _CONTRIB_GUIDE_RE.search(text):
        add(EvidenceType.CONTRIBUTING_GUIDE.value, _CONTRIB_GUIDE_RE, 0.85, EvidenceStrength.FIRST_PARTY)
    if _GOOD_FIRST_RE.search(text):
        add(EvidenceType.GOOD_FIRST_ISSUE_SIGNAL.value, _GOOD_FIRST_RE, 0.85, EvidenceStrength.FIRST_PARTY)
    if _HELP_WANTED_RE.search(text):
        add(EvidenceType.HELP_WANTED_SIGNAL.value, _HELP_WANTED_RE, 0.85, EvidenceStrength.FIRST_PARTY)
    if _NEWCOMER_RE.search(text):
        add(EvidenceType.NEWCOMER_GUIDANCE.value, _NEWCOMER_RE, 0.80, EvidenceStrength.FIRST_PARTY)
    if _COC_RE.search(text):
        add(EvidenceType.CODE_OF_CONDUCT.value, _COC_RE, 0.80, EvidenceStrength.FIRST_PARTY)
    if _AI_POLICY_RE.search(text):
        add(EvidenceType.AI_CONTRIBUTION_POLICY.value, _AI_POLICY_RE, 0.60, EvidenceStrength.WEAK)

    # Explicit negative policy overrides generic positives (deterministic, per source).
    for pattern in _EXTERNAL_REJECT_RES:
        if pattern.search(text):
            evs.append(Evidence(
                evidence_type=EvidenceType.NEGATIVE_POLICY.value,
                source_url=source_url,
                source_kind=source_kind,
                timestamp=timestamp,
                extracted_claim=_first_match_line(text, pattern),
                confidence=0.90,
                evidence_strength=EvidenceStrength.FIRST_PARTY,
                supports_paid_claim=False,
                scope=EvidenceScope.FRIENDLY_REPO,
            ))
            break

    return evs


# Source kinds that can legitimately carry an external-contribution policy
# (used only for legacy, unscoped records).
FRIENDLY_POLICY_SOURCE_KINDS = frozenset({
    "readme", "readme_rst", "contributing_md", "contributing_github",
    "governance_md", "code_of_conduct_md", "code_of_conduct_github",
})


def is_friendly_rejection(evidence: Evidence) -> bool:
    """Phase 3C.1: a negative may only disqualify friendliness when it is
    friendly-scoped, or (legacy, unscoped) when its deterministic source and
    claim text prove an external-contribution rejection.

    A paid negative such as "we no longer offer monetary bounties" must never
    be read as a rejection of external PRs.
    """
    if evidence.evidence_type != EvidenceType.NEGATIVE_POLICY.value or evidence.confidence < 0.60:
        return False
    if evidence.scope == EvidenceScope.FRIENDLY_REPO:
        return True
    if evidence.scope != EvidenceScope.GENERAL:
        return False        # explicitly another track's policy
    if evidence.source_kind not in FRIENDLY_POLICY_SOURCE_KINDS:
        return False
    return any(p.search(evidence.extracted_claim or "") for p in _EXTERNAL_REJECT_RES)


def has_external_reject_policy(candidate: Candidate) -> bool:
    """An explicit 'we do not accept external contributions' policy disqualifies."""
    return any(is_friendly_rejection(e) for e in candidate.evidences)


def _evidence_types(candidate: Candidate) -> set:
    return {e.evidence_type for e in candidate.evidences if e.confidence >= 0.60}


def _repo_is_active(candidate: Candidate) -> bool:
    updated = candidate.activity.updated_at
    if not updated:
        return False
    try:
        dt = datetime.fromisoformat(str(updated).replace("Z", "+00:00"))
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - dt) <= timedelta(days=FRIENDLY_ACTIVE_DAYS)


def friendly_score(candidate: Candidate) -> int:
    """Deterministic 0-10 friendliness score (never overrides negative policy)."""
    types = _evidence_types(candidate)
    score = 0
    if EvidenceType.CONTRIBUTIONS_WELCOME.value in types:
        score += SCORE_WELCOME
    if EvidenceType.CONTRIBUTING_GUIDE.value in types:
        score += SCORE_CONTRIBUTING
    if EvidenceType.GOOD_FIRST_ISSUE_SIGNAL.value in types or EvidenceType.HELP_WANTED_SIGNAL.value in types:
        score += SCORE_GOOD_FIRST_OR_HELP_WANTED
    if EvidenceType.NEWCOMER_GUIDANCE.value in types:
        score += SCORE_NEWCOMER
    if EvidenceType.CODE_OF_CONDUCT.value in types:
        score += SCORE_CODE_OF_CONDUCT
    if _repo_is_active(candidate):
        score += SCORE_RECENT_ACTIVITY
    return max(0, min(10, score))


def _result(candidate: Candidate, status: str, score: int, reason: str, deep_review: bool) -> VerificationResult:
    opp = [t for t in candidate.opportunity_types if t != OpportunityType.FRIENDLY_ONLY]
    if status == VERIFICATION_VERIFIED and OpportunityType.FRIENDLY_ONLY not in opp:
        opp = opp + [OpportunityType.FRIENDLY_ONLY]
    return VerificationResult(
        candidate_id=candidate.candidate_id,
        target_url=candidate.target_url or candidate.repo_url,
        candidate_kind=CandidateKind.REPO,
        verification_status=status,
        opportunity_types=opp,
        legitimacy_score=0,          # friendliness is not a payment legitimacy claim
        friendliness_score=score,
        evidences=list(candidate.evidences),
        payout_platform="unknown",
        funding_scale="unknown",
        reasoning=reason,
        roi_summary=reason,
        priority_score="High Priority" if status == VERIFICATION_VERIFIED else "Review Required",
        suggested_rule="friendly-contribution",
        repo_summary=(candidate.description or "")[:300],
        requires_deep_review=deep_review,
    )


def verify_friendly_repository(candidate: Candidate) -> VerificationResult:
    """Canonical friendly-repo decision (Phase 3C).

      archived / disabled                       -> NONE
      explicit no-external-contributions policy -> NONE
      missing repository identity               -> NONE
      welcome + onboarding/support + active     -> VERIFIED (FRIENDLY_ONLY)
      otherwise                                 -> SUSPECTED (deep review)
    """
    if candidate.candidate_kind != CandidateKind.REPO:
        raise ValueError(f"Expected CandidateKind.REPO, got {candidate.candidate_kind}")

    if not (candidate.repo_node_id or candidate.repo_url or candidate.repo_name_with_owner):
        return _result(candidate, VERIFICATION_NONE, 0, "Missing repository identity", False)

    if candidate.activity.is_archived or candidate.activity.is_disabled:
        return _result(candidate, VERIFICATION_NONE, 0,
                       "Repository is archived/disabled; not a live contribution target", False)

    if has_external_reject_policy(candidate):
        return _result(candidate, VERIFICATION_NONE, 0,
                       "Explicit policy rejects external contributions", False)

    types = _evidence_types(candidate)
    has_welcome = EvidenceType.CONTRIBUTIONS_WELCOME.value in types
    has_onboarding = bool(types & ONBOARDING_EVIDENCE_TYPES)
    score = friendly_score(candidate)

    if has_welcome and has_onboarding and _repo_is_active(candidate):
        return _result(candidate, VERIFICATION_VERIFIED, score,
                       f"Explicit external-contribution welcome with onboarding signals "
                       f"(friendliness {score}/10)", False)

    if has_welcome and not has_onboarding:
        reason = "Explicit welcome but no onboarding/support signal"
    elif has_onboarding and not has_welcome:
        reason = "Onboarding signals present but no explicit external-contribution welcome"
    elif has_welcome and has_onboarding and not _repo_is_active(candidate):
        reason = "Welcome + onboarding present but repository is not recently active"
    else:
        reason = "Insufficient friendliness evidence"
    return _result(candidate, VERIFICATION_SUSPECTED, score, reason, True)
