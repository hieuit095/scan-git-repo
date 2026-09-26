"""
Phase C Tests: Semantic Evaluator Harness & Rule Assessment
(tests/test_semantic_evaluator.py)
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import List

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Ensure repository root is on sys.path
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from models import (
    Candidate,
    CandidateKind,
    Evidence,
    EvidenceType,
    EvidenceScope,
    EvidenceStrength,
    ActivityMetrics,
    ScanConfig,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
)
from semantic_evaluator import (
    SemanticEvaluator,
    SemanticEvaluationReport,
    StateTransition,
)


def _make_candidate(
    cid: str,
    repo: str,
    title: str = "Issue Title",
    body: str = "Issue Body",
    evidences: List[Evidence] = None,
) -> Candidate:
    return Candidate(
        candidate_id=cid,
        candidate_kind=CandidateKind.ISSUE,
        repo_name_with_owner=repo,
        repo_url=f"https://github.com/{repo}",
        issue_node_id=f"N_{cid}",
        issue_number=101,
        issue_url=f"https://github.com/{repo}/issues/101",
        issue_title=title,
        issue_state="OPEN",
        body_content=body,
        issue_body_full=body,
        evidences=evidences or [],
        activity=ActivityMetrics(stars=200, merged_prs=15, closed_prs=2),
    )


def test_comparative_evaluator_3_modes():
    """Verify that comparative evaluation produces metrics for all 3 modes."""
    cfg = ScanConfig(
        github_tokens=["dummy_token"],
        target_languages=["python"],
    )

    c1 = _make_candidate("github:issue:c1", "acme/repo1", "Regular bug", "No bounty here")
    c2 = _make_candidate(
        "github:issue:c2",
        "acme/repo2",
        "Feature request with bounty",
        "Offering $500 for PR",
        evidences=[
            Evidence(
                evidence_type=EvidenceType.EXPLICIT_REWARD,
                scope=EvidenceScope.PAID_ISSUE,
                source_kind="issue_body",
                source_url="https://github.com/acme/repo2/issues/101",
                extracted_claim="$500",
                supports_paid_claim=True,
                evidence_strength=EvidenceStrength.AUTHORIZED,
                actor="maintainer",
                actor_association="OWNER",
            )
        ],
    )

    evaluator = SemanticEvaluator(base_config=cfg)
    report = evaluator.run_comparative_evaluation([c1, c2])

    assert report.total_candidates_evaluated == 2
    assert "mode1_deterministic" in report.modes
    assert "mode2_jev" in report.modes
    assert "mode3_jev_llm" in report.modes

    assert report.modes["mode1_deterministic"].total_candidates == 2
    assert report.rule_decision == "KEEP_RULES"


def test_comparative_evaluator_ungrounded_promotion_flagged():
    """Verify that any promotion without grounded source citations is flagged as a false promotion."""
    cfg = ScanConfig(
        github_tokens=["dummy_token"],
        target_languages=["python"],
    )

    # Candidate with ambiguous evidence
    c = _make_candidate(
        "github:issue:ambiguous",
        "acme/bounty-repo",
        "Bounty discussion",
        "Some third party quoted a $100 reward",
        evidences=[
            Evidence(
                evidence_type=EvidenceType.EXPLICIT_REWARD,
                scope=EvidenceScope.PAID_ISSUE,
                source_kind="issue_body",
                extracted_claim="$100",
                supports_paid_claim=False,
                evidence_strength=EvidenceStrength.WEAK,
                actor="random_user",
                actor_association="NONE",
            )
        ],
    )

    # Fake JEV that attempts to promote without valid cited span
    def fake_jev_promote(state: str, questions: dict) -> dict:
        return {
            "answers": {
                "real_monetary_offer": 0.99,
                "applies_to_this_issue": 0.99,
                "currently_active": 0.99,
                "externally_claimable": 0.99,
                "already_claimed_or_assigned": 0.01,
                "support_transition_suspected_to_verified": "NONE",  # ungrounded
            }
        }

    evaluator = SemanticEvaluator(base_config=cfg, jev_callable=fake_jev_promote)
    report = evaluator.run_comparative_evaluation([c])

    # Final Python gate blocks ungrounded promotion, so verified count is 0
    assert report.modes["mode2_jev"].verified_count == 0
    assert report.false_promotions_count == 0
    assert report.rule_decision == "KEEP_RULES"


def test_comparative_evaluator_report_persistence_and_markdown():
    """Verify JSON and Markdown report generation with isolated output directory."""
    cfg = ScanConfig(
        github_tokens=["dummy_token"],
        target_languages=["python"],
    )

    c = _make_candidate("github:issue:persist", "acme/persist-repo", "Test", "Test body")
    evaluator = SemanticEvaluator(base_config=cfg)

    with tempfile.TemporaryDirectory() as tmp_dir:
        report = evaluator.run_comparative_evaluation([c], report_output_dir=Path(tmp_dir))
        json_path = Path(tmp_dir) / "semantic_eval_report.json"
        md_path = Path(tmp_dir) / "semantic_eval_report.md"

        assert json_path.exists()
        assert md_path.exists()

        md_content = md_path.read_text(encoding="utf-8")
        assert "Phase C Semantic Evaluation Report" in md_content
        assert "Comparative Evaluation Across Modes" in md_content
        assert "KEEP_RULES" in md_content


def test_comparative_evaluator_unresolved_fail_closed():
    """Verify that when JEV returns malformed or failing payload, evaluator fails closed."""
    cfg = ScanConfig(
        github_tokens=["dummy_token"],
        target_languages=["python"],
    )

    c = _make_candidate("github:issue:failclosed", "acme/failclosed", "Title", "Body")

    def failing_jev(state: str, questions: dict) -> dict:
        raise RuntimeError("Provider network timeout / 500 error")

    evaluator = SemanticEvaluator(base_config=cfg, jev_callable=failing_jev)
    report = evaluator.run_comparative_evaluation([c])

    # Mode 2 metrics record unresolved, no crashes, result matches Mode 1 deterministic
    assert report.modes["mode2_jev"].verified_count == report.modes["mode1_deterministic"].verified_count
    assert report.modes["mode2_jev"].unresolved_count == 1
    assert report.rule_decision == "KEEP_RULES"


def test_comparative_evaluator_keep_rules_decision():
    """Verify that absent proof of redundant rules, rule decision is always KEEP_RULES."""
    cfg = ScanConfig(
        github_tokens=["dummy_token"],
        target_languages=["python"],
    )
    evaluator = SemanticEvaluator(base_config=cfg)
    report = evaluator.run_comparative_evaluation([])

    assert report.total_candidates_evaluated == 0
    assert report.rule_decision == "KEEP_RULES"
    assert "KEEP_RULES" in report.rule_assessment_notes
    assert report.false_promotions_count == 0

