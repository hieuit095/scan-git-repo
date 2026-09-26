"""Phase 3D: deterministic security-bounty (MAKE MONEY) policy.

Single home for security evidence extraction and verification. Discovery stays
high-recall; this module decides.

Hard invariant: a SECURITY.md / responsible-disclosure policy is NOT a paid
security bounty. Only `SECURITY_BOUNTY_POLICY` evidence with explicit monetary
terms and an active program context may produce VERIFIED.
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
    TRACK_SECURITY,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
    VerificationResult,
    find_local_claim,
    has_money_amount,
)

# Security-scoped negatives: "no monetary rewards", "does not pay", discontinued.
_SECURITY_NEGATIVE_RES = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bno\s+monetary\s+reward",
        r"\bno\s+monetary\b",
        r"\bnot\s+monetary\b",
        r"\bno\s+(?:cash\s+)?(?:bounty|bounties|payout|payouts|reward|rewards)\b",
        r"\bwe\s+do\s+not\s+(?:pay|offer\s+(?:monetary|rewards?|bounties))",
        r"\bdo(?:es)?\s+not\s+pay\b",
        r"\bpays?\s+nothing\b",
        r"\breports?\s+(?:are\s+)?unpaid\b",
        r"\bunpaid\b",
        r"\brewards?\s+(?:have\s+been\s+|are\s+)?(?:discontinued|withdrawn|ended|removed)\b",
        r"\bbounty\s+program\s+(?:has\s+)?(?:ended|been\s+discontinued|discontinued)\b",
        r"\bprogram\s+(?:has\s+been\s+)?discontinued\b",
        r"\bno\s+longer\s+(?:offer|pay|accept)",
        r"\bvolunteer[- ]only\b",
    )
]

# Active program context (required for VERIFIED).
_SECURITY_PROGRAM_RES = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bbug\s+bounty\s+program\b",
        r"\bsecurity\s+bounty\s+program\b",
        r"\bvulnerability\s+reward\s+program\b",
        r"\bsecurity\s+reward\s+program\b",
        r"\bbounty\s+program\b",
        r"\breward\s+program\b",
        r"\bwe\s+pay\b",
        r"\beligible\s+(?:for\s+)?(?:a\s+)?(?:reward|bounty|payout)",
        r"\bcritical\s+(?:vulnerabilit|bug)",
        r"\bseverity[- ]based\s+(?:reward|bounty|payout)",
        r"\bpaid\s+(?:security\s+)?bount",
    )
]

_SECURITY_CONTEXT_RE = re.compile(
    r"\b(?:security|vulnerabilit(?:y|ies)|bug\s+bounty|responsible\s+disclosure|bounty)\b",
    re.IGNORECASE,
)
_SECURITY_DOC_RE = re.compile(
    r"\bsecurity\.md\b|\bsecurity\s+polic(?:y|ies)\b|\bvulnerability\s+disclosure\b",
    re.IGNORECASE,
)
# First-party self-reference markers (supporting signal, not a hard gate).
_SECURITY_FIRST_PARTY_RE = re.compile(
    r"\bwe\s+(?:pay|offer|reward|provide|run|operate)\b"
    r"|\bour\s+(?:bug\s+bounty|security\s+bounty|bounty|reward|security)\b"
    r"|\bthis\s+(?:program|bounty\s+program|repository|project)\b"
    r"|\bpaid\s+(?:security\s+)?bount"
    r"|\breport\s+(?:a\s+)?vulnerabilit",
    re.IGNORECASE,
)
_FIRST_PARTY_SOURCE_KINDS = frozenset({"security_md", "security_github_md"})

# Reward-bearing language required in the SAME sentence as the money amount.
_SECURITY_REWARD_RES = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bbount(?:y|ies)\b",
        r"\brewards?\b",
        r"\bpayouts?\b",
        r"\bpays?\b|\bpaying\b|\bpaid\b",
        r"\beligible\b",
    )
]

# Repositories whose genre is a directory/listing/write-up rather than a program
# owner. Deterministic genre filter from name + description (Phase 3D audit).
_REPO_GENRE_RE = re.compile(
    r"awesome|write[- ]?ups?|\blists?\b|\bcollection\b|\bresources?\b|curated|"
    r"dorks?|cheat[- ]?sheets?|templates?|\bguides?\b|\bexamples?\b",
    re.IGNORECASE,
)
_PLATFORM_RE = re.compile(
    r"\b(hackerone|bugcrowd|intigriti|yeswehack|immunefi|huntr)\b", re.IGNORECASE
)
_PLATFORM_HOSTS = {
    "hackerone": "HackerOne", "bugcrowd": "Bugcrowd", "intigriti": "Intigriti",
    "yeswehack": "YesWeHack", "immunefi": "Immunefi", "huntr": "Huntr",
}

SECURITY_QUERY_FAMILIES: Dict[str, List[str]] = {
    "security_policy_terms": ['"security bounty"', '"bug bounty"', '"vulnerability reward"', '"security reward"'],
    "payout_terms": ['"reward up to"', '"bounty up to"', '"cash reward"', '"monetary reward"'],
    "platform_terms": ["hackerone", "bugcrowd", "intigriti", "yeswehack", "immunefi", "huntr"],
    "security_files": ['"security.md"', '"vulnerability disclosure"'],
}


def build_security_repo_queries(date_start: str = "") -> List[tuple]:
    """Bounded (family, variant, query) triples; repo search, not star-sharded."""
    out: List[tuple] = []
    suffix = " archived:false fork:false"
    if date_start:
        suffix += f" pushed:>={date_start}"
    for family, variants in SECURITY_QUERY_FAMILIES.items():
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


def extract_security_evidence(
    text: str, *, source_kind: str, source_url: Optional[str] = None,
    repo_hint: str = "",
) -> List[Evidence]:
    """Deterministic security evidence from one document (README / SECURITY.md).

    `repo_hint` (nameWithOwner + description) lets us reject listing/write-up/dork
    repositories, which reference other projects' programs rather than owning one.
    """
    if not text or not text.strip():
        return []
    evs: List[Evidence] = []

    negative = next((p for p in _SECURITY_NEGATIVE_RES if p.search(text)), None)
    if negative is not None:
        evs.append(Evidence(
            evidence_type=EvidenceType.NEGATIVE_POLICY.value,
            source_url=source_url,
            source_kind=source_kind,
            extracted_claim=_first_match_line(text, negative),
            confidence=0.90,
            evidence_strength=EvidenceStrength.FIRST_PARTY,
            supports_paid_claim=False,
            scope=EvidenceScope.SECURITY,
        ))
        return evs

    has_context = bool(_SECURITY_CONTEXT_RE.search(text))
    genre_listing = bool(repo_hint and _REPO_GENRE_RE.search(repo_hint))
    # Local claim: money + reward language in ONE sentence, not a dork/listing.
    claim = None if genre_listing else find_local_claim(text, _SECURITY_REWARD_RES, require_money=True)

    if has_context and claim is not None:
        first_party = source_kind in _FIRST_PARTY_SOURCE_KINDS or bool(
            _SECURITY_FIRST_PARTY_RE.search(claim)
        ) or any(p.search(text) for p in _SECURITY_PROGRAM_RES)
        if first_party:
            evs.append(Evidence(
                evidence_type=EvidenceType.SECURITY_BOUNTY_POLICY.value,
                source_url=source_url,
                source_kind=source_kind,
                extracted_claim=claim,
                confidence=0.90,
                evidence_strength=EvidenceStrength.FIRST_PARTY,
                supports_paid_claim=True,
            ))
            return evs

    if has_context or _SECURITY_DOC_RE.search(text):
        evs.append(Evidence(
            evidence_type=EvidenceType.SECURITY_POLICY_PRESENT.value,
            source_url=source_url,
            source_kind=source_kind,
            extracted_claim=_first_match_line(text, _SECURITY_CONTEXT_RE),
            confidence=0.80,
            evidence_strength=EvidenceStrength.FIRST_PARTY,
            supports_paid_claim=False,
        ))

    platform = _PLATFORM_RE.search(text)
    if platform is not None:
        # A platform mention is supporting evidence, never automatic proof.
        evs.append(Evidence(
            evidence_type=EvidenceType.PLATFORM_LINK.value,
            source_url=source_url,
            source_kind=source_kind,
            extracted_claim=_first_match_line(text, _PLATFORM_RE),
            confidence=0.75,
            evidence_strength=EvidenceStrength.FIRST_PARTY,
            supports_paid_claim=False,
            scope=EvidenceScope.SECURITY,
        ))
    return evs


def detect_security_platform(candidate: Candidate) -> str:
    for e in candidate.evidences:
        m = _PLATFORM_RE.search(e.extracted_claim or "")
        if m:
            return _PLATFORM_HOSTS.get(m.group(1).lower(), "unknown")
        if e.source_url:
            m2 = _PLATFORM_RE.search(e.source_url)
            if m2:
                return _PLATFORM_HOSTS.get(m2.group(1).lower(), "unknown")
    return "unknown"


def security_negative_evidence(candidate: Candidate) -> List[Evidence]:
    """Only SECURITY-scoped negatives may disqualify the security track."""
    return [
        e for e in candidate.evidences
        if e.evidence_type == EvidenceType.NEGATIVE_POLICY.value
        and e.confidence >= 0.60
        and e.scope == EvidenceScope.SECURITY
    ]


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
        payout_platform=detect_security_platform(candidate),
        funding_scale="unknown",
        reasoning=reason,
        roi_summary=reason,
        priority_score="High Priority" if status == VERIFICATION_VERIFIED else "Review Required",
        suggested_rule="security-bounty",
        repo_summary=(candidate.description or "")[:300],
        requires_deep_review=deep_review,
        actionability_kind="confirmed_program",
        program_active=status == VERIFICATION_VERIFIED,
        external_eligible=status == VERIFICATION_VERIFIED,
        current_entry_point=candidate.repo_url or "",
    )


def verify_security_bounty(candidate: Candidate) -> VerificationResult:
    """Canonical security-bounty decision (Phase 3D).

      archived / disabled                                  -> NONE
      missing repository identity                          -> NONE
      SECURITY-scoped explicit negative (unpaid/ended)     -> NONE
      SECURITY_BOUNTY_POLICY with money + program context  -> VERIFIED
      everything else (SECURITY.md, platform link, generic) -> SUSPECTED
    """
    if candidate.candidate_kind != CandidateKind.REPO:
        raise ValueError(f"Expected CandidateKind.REPO, got {candidate.candidate_kind}")

    if not (candidate.repo_node_id or candidate.repo_url or candidate.repo_name_with_owner):
        return _result(candidate, VERIFICATION_NONE, 0, "Missing repository identity", False, [])

    if candidate.activity.is_archived or candidate.activity.is_disabled:
        return _result(candidate, VERIFICATION_NONE, 0,
                       "Repository is archived/disabled", False, [])

    if security_negative_evidence(candidate):
        return _result(candidate, VERIFICATION_NONE, 0,
                       "Security bounty explicitly unpaid or discontinued", False, [])

    bounty_policies = [
        e for e in candidate.evidences
        if e.evidence_type == EvidenceType.SECURITY_BOUNTY_POLICY.value
        and e.supports_paid_claim
        and e.confidence >= 0.70
        and e.scope == EvidenceScope.SECURITY
    ]
    if bounty_policies:
        res = _result(candidate, VERIFICATION_VERIFIED, 8,
                       f"Active monetary security bounty program: "
                       f"{bounty_policies[0].extracted_claim[:120]}", False,
                       [OpportunityType.SECURITY_BOUNTY])
        res.actionability_kind = "confirmed_program"
        res.program_active = True
        res.external_eligible = True
        res.current_entry_point = bounty_policies[0].source_url or candidate.repo_url
        return res

    has_disclosure = any(
        e.evidence_type == EvidenceType.SECURITY_POLICY_PRESENT.value
        for e in candidate.evidences
    )
    has_platform_link = any(
        e.evidence_type == EvidenceType.PLATFORM_LINK.value
        and e.scope == EvidenceScope.SECURITY
        for e in candidate.evidences
    )
    if has_platform_link and not has_disclosure:
        reason = "External security platform mentioned without first-party payout proof"
    elif has_disclosure:
        reason = "Security disclosure policy present but payout terms are unclear"
    else:
        reason = "Insufficient monetary security-bounty evidence"
    return _result(candidate, VERIFICATION_SUSPECTED, 3, reason, True, [])
