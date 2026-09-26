"""Phase 3D: deterministic developer-grant (MAKE MONEY) policy.

Hard invariant: a repository that RECEIVED funding is not an open developer
grant. Only external-developer eligibility + an open/applyable program may
produce VERIFIED DEVELOPER_GRANT.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

from models import (
    Candidate,
    CandidateKind,
    Evidence,
    EvidenceScope,
    EvidenceStrength,
    EvidenceType,
    OpportunityType,
    TRACK_GRANT,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
    VerificationResult,
    find_local_claim,
    has_money_amount,
)

# External-developer eligibility / open application language (required for VERIFIED).
_GRANT_APPLY_RES = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bapply\s+for\s+(?:a\s+|our\s+)?grants?\b",
        r"\bapplications?\s+are\s+(?:now\s+)?open\b",
        r"\bopen\s+(?:grant\s+)?applications?\b",
        r"\bcurrently\s+accepting\s+applications?\b",
        r"\baccepting\s+(?:grant\s+)?applications?\b",
        r"\b(?:external\s+)?developers?\s+may\s+apply\b",
        r"\bcontributors?\s+may\s+apply\b",
        r"\bopen\s+to\s+(?:external\s+)?applicants\b",
        r"\bgrants?\s+between\b",
        r"\bgrants?\s+up\s+to\b",
        r"\bgrant\s+programs?\b",
        r"\brequest\s+for\s+proposals?\b|\bRFP\b",
        r"\brfps?\s+are\s+open\b",
    )
]

# Grant-scoped negatives.
_GRANT_NEGATIVE_RES = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bapplications?\s+(?:are\s+)?(?:now\s+)?closed\b",
        r"\bno\s+longer\s+accepting\s+applications?\b",
        r"\bnot\s+accepting\s+(?:grant\s+)?applications?\b",
        r"\bgrant\s+(?:program\s+)?(?:has\s+)?(?:ended|been\s+discontinued|discontinued|is\s+closed)\b",
        r"\bthis\s+grant\s+round\s+has\s+ended\b",
        r"\bno\s+external\s+applications?\b",
        r"\binternal\s+(?:teams?|contributors?)\s+only\b",
        r"\bprogram\s+(?:has\s+been\s+)?discontinued\b",
    )
]

# Historical receipt / project funding (NOT an open grant program).
_GRANT_RECEIPT_RES = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\breceived\s+(?:a\s+|an\s+|the\s+)?[^\n]{0,30}grant\b",
        r"\bwas\s+funded\s+by\b",
        r"\bfunded\s+by\s+(?:a\s+|an\s+|the\s+)?[^\n]{0,30}grant\b",
        r"\bgrant\s+recipient\b",
        r"\bsupported\s+by\s+(?:a\s+|an\s+|the\s+)?[^\n]{0,30}grant\b",
        r"\bfunding\s+received\s+from\b",
        # A project documenting its OWN application is a record, not an offer.
        r"\bhas\s+(?:an?\s+)?open\s+(?:grant\s+)?application\b",
        r"\b(?:submitted|filed|prepared)\s+(?:an?\s+)?(?:grant\s+)?application\b",
    )
]

_GRANT_WORD_RE = re.compile(r"\bgrants?\b|\bstipends?\b|\brfp\b", re.IGNORECASE)
_SPONSOR_ONLY_RE = re.compile(
    r"\bgithub\s+sponsors?\b|\bopen\s*collective\b|\bdonations?\b|\bsponsor(?:ship)?\s+us\b",
    re.IGNORECASE,
)
_PLATFORM_RE = re.compile(r"\b(gitcoin|opencollective|optimism|esp|superteam|solana\s+foundation)\b", re.IGNORECASE)

GRANT_QUERY_FAMILIES: Dict[str, List[str]] = {
    "grant_application": ['"apply for a grant"', '"grant applications"', '"developer grants"', '"contributor grants"'],
    "rfp_program": ['"request for proposals"', '"RFP"', '"grants program"', '"ecosystem grants"'],
    "external_eligibility": ['"developers may apply"', '"open to applicants"', '"open grant applications"'],
}


def build_grant_repo_queries(date_start: str = "") -> List[tuple]:
    """Bounded (family, variant, query) triples; repo search, not star-sharded."""
    out: List[tuple] = []
    suffix = " archived:false fork:false"
    if date_start:
        suffix += f" pushed:>={date_start}"
    for family, variants in GRANT_QUERY_FAMILIES.items():
        for variant in variants:
            out.append((family, variant, f"{variant} in:readme,description{suffix}"))
    return out


def _first_match_line(text: str, pattern: re.Pattern) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s and pattern.search(s):
            return s[:240]
    m = pattern.search(text)
    if m:
        return text[max(0, m.start() - 60):m.end() + 60].strip()[:240]
    return text.strip()[:240]


def extract_grant_evidence(
    text: str, *, source_kind: str, source_url: Optional[str] = None,
) -> List[Evidence]:
    """Deterministic grant evidence from one document."""
    if not text or not text.strip():
        return []
    evs: List[Evidence] = []

    negative = next((p for p in _GRANT_NEGATIVE_RES if p.search(text)), None)
    if negative is not None:
        evs.append(Evidence(
            evidence_type=EvidenceType.NEGATIVE_POLICY.value,
            source_url=source_url,
            source_kind=source_kind,
            extracted_claim=_first_match_line(text, negative),
            confidence=0.90,
            evidence_strength=EvidenceStrength.FIRST_PARTY,
            supports_paid_claim=False,
            scope=EvidenceScope.GRANT,
        ))
        return evs

    apply_pattern = next((p for p in _GRANT_APPLY_RES if p.search(text)), None)
    # Local claim: eligibility language AND money in ONE sentence, not a dork /
    # template / tool, and not a project's own submitted-application record.
    claim = find_local_claim(text, _GRANT_APPLY_RES, require_money=True,
                             reject_patterns=_GRANT_RECEIPT_RES)
    if apply_pattern is not None and claim is not None:
        evs.append(Evidence(
            evidence_type=EvidenceType.GRANT_PROGRAM.value,
            source_url=source_url,
            source_kind=source_kind,
            extracted_claim=claim,
            confidence=0.90,
            evidence_strength=EvidenceStrength.FIRST_PARTY,
            supports_paid_claim=True,
            scope=EvidenceScope.GRANT,
        ))
        return evs

    receipt = next((p for p in _GRANT_RECEIPT_RES if p.search(text)), None)
    if receipt is not None or _SPONSOR_ONLY_RE.search(text):
        pattern = receipt or _SPONSOR_ONLY_RE
        evs.append(Evidence(
            evidence_type=EvidenceType.FUNDING_ONLY.value,
            source_url=source_url,
            source_kind=source_kind,
            extracted_claim=_first_match_line(text, pattern),
            confidence=0.85,
            evidence_strength=EvidenceStrength.FIRST_PARTY,
            supports_paid_claim=False,
            scope=EvidenceScope.GRANT,
        ))

    if _GRANT_WORD_RE.search(text) and apply_pattern is None:
        evs.append(Evidence(
            evidence_type=EvidenceType.GRANT_PROGRAM.value,
            source_url=source_url,
            source_kind=source_kind,
            extracted_claim=_first_match_line(text, _GRANT_WORD_RE),
            confidence=0.55,
            evidence_strength=EvidenceStrength.WEAK,
            supports_paid_claim=False,
            scope=EvidenceScope.GRANT,
        ))
    return evs


def grant_negative_evidence(candidate: Candidate) -> List[Evidence]:
    """Only GRANT-scoped negatives may disqualify the grant track."""
    return [
        e for e in candidate.evidences
        if e.evidence_type == EvidenceType.NEGATIVE_POLICY.value
        and e.confidence >= 0.60
        and e.scope == EvidenceScope.GRANT
    ]


def detect_grant_platform(candidate: Candidate) -> str:
    for e in candidate.evidences:
        m = _PLATFORM_RE.search(e.extracted_claim or "")
        if m:
            return m.group(1)
    return "unknown"


def _result(candidate: Candidate, status: str, score: int, reason: str,
            deep_review: bool, opp_types: List[OpportunityType]) -> VerificationResult:
    return VerificationResult(
        candidate_id=candidate.candidate_id,
        target_url=candidate.target_url or candidate.repo_url,
        candidate_kind=CandidateKind.REPO,
        verification_status=status,
        opportunity_types=opp_types,
        legitimacy_score=score,
        friendliness_score=0,
        evidences=list(candidate.evidences),
        payout_platform=detect_grant_platform(candidate),
        funding_scale="unknown",
        reasoning=reason,
        roi_summary=reason,
        priority_score="High Priority" if status == VERIFICATION_VERIFIED else "Review Required",
        suggested_rule="developer-grant",
        repo_summary=(candidate.description or "")[:300],
        requires_deep_review=deep_review,
        actionability_kind="confirmed_program",
        program_active=status == VERIFICATION_VERIFIED,
        external_eligible=status == VERIFICATION_VERIFIED,
        current_entry_point=candidate.repo_url or "",
    )


def verify_developer_grant(candidate: Candidate) -> VerificationResult:
    """Canonical developer-grant decision (Phase 3D).

      archived / disabled                                     -> NONE
      missing repository identity                             -> NONE
      GRANT-scoped negative (closed/ended/internal-only)      -> NONE
      project funding / sponsor / historic receipt only       -> NONE (PROJECT_FUNDING)
      GRANT_PROGRAM with external eligibility + money         -> VERIFIED (DEVELOPER_GRANT)
      generic grant mention / platform link only              -> SUSPECTED
    """
    if candidate.candidate_kind != CandidateKind.REPO:
        raise ValueError(f"Expected CandidateKind.REPO, got {candidate.candidate_kind}")

    if not (candidate.repo_node_id or candidate.repo_url or candidate.repo_name_with_owner):
        return _result(candidate, VERIFICATION_NONE, 0, "Missing repository identity", False, [])

    if candidate.activity.is_archived or candidate.activity.is_disabled:
        return _result(candidate, VERIFICATION_NONE, 0,
                       "Repository is archived/disabled", False, [])

    if grant_negative_evidence(candidate):
        return _result(candidate, VERIFICATION_NONE, 0,
                       "Grant applications closed or program ended", False, [])

    programs = [
        e for e in candidate.evidences
        if e.evidence_type == EvidenceType.GRANT_PROGRAM.value
        and e.supports_paid_claim
        and e.confidence >= 0.70
        and e.scope == EvidenceScope.GRANT
    ]
    if programs:
        res = _result(candidate, VERIFICATION_VERIFIED, 8,
                       f"Open external developer grant program: {programs[0].extracted_claim[:120]}",
                       False, [OpportunityType.DEVELOPER_GRANT])
        res.actionability_kind = "confirmed_program"
        res.program_active = True
        res.external_eligible = True
        res.current_entry_point = programs[0].source_url or candidate.repo_url
        return res

    funding_only = any(
        e.evidence_type == EvidenceType.FUNDING_ONLY.value and e.scope == EvidenceScope.GRANT
        for e in candidate.evidences
    )
    if funding_only:
        return _result(candidate, VERIFICATION_NONE, 0,
                       "Project funding/sponsorship only; no external developer grant program",
                       False, [OpportunityType.PROJECT_FUNDING])

    if any(e.evidence_type == EvidenceType.GRANT_PROGRAM.value for e in candidate.evidences):
        return _result(candidate, VERIFICATION_SUSPECTED, 3,
                       "Grant mentioned without confirmed external eligibility or open status", True, [])

    return _result(candidate, VERIFICATION_SUSPECTED, 2,
                   "Insufficient open developer-grant evidence", True, [])
