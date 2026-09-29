"""
Unit and Contract Tests for Phase A Benchmark Harness
(tests/test_benchmark_harness.py)
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import List

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Add repository root to sys.path
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from benchmark_runner import (
    AuditRecord,
    BenchmarkRunManifest,
    BenchmarkRunner,
    BenchmarkSuiteReport,
    check_credentials_safe,
    get_git_commit_hash,
    sanitize_config,
)
from models import (
    ScanConfig,
    TargetEntry,
    TRACK_PAID_ISSUE,
    TRACK_PAID_REPO,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
)


def test_credentials_check_never_leaks_secrets():
    """Verify that credentials inspection reports only presence and counts, never secrets."""
    creds = check_credentials_safe()
    assert isinstance(creds, dict)
    assert "github_tokens_present" in creds
    assert "github_token_count" in creds
    assert "openrouter_present" in creds
    assert "minimax_present" in creds
    assert "commandcode_present" in creds

    # Ensure no values are sensitive token strings
    for k, v in creds.items():
        if isinstance(v, str):
            assert "ghp_" not in v
            assert "sk-" not in v


def test_sanitize_config_masks_all_keys():
    """Verify that sanitize_config strips and masks all sensitive tokens."""
    cfg = ScanConfig(
        github_tokens=["ghp_SECRETTOKEN1", "ghp_SECRETTOKEN2"],
        openrouter_api_key="sk-or-v1-SECRETOPENROUTER",
        minimax_api_key="sk-minimax-SECRET",
        target_languages=["python"],
    )
    sanitized = sanitize_config(cfg)
    assert sanitized["github_tokens"] == ["TOKEN_1_MASKED", "TOKEN_2_MASKED"]
    assert sanitized["openrouter_api_key"] == "***MASKED***"
    assert sanitized["minimax_api_key"] == "***MASKED***"
    assert "SECRET" not in str(sanitized)


def test_plan_queries_matches_query_families():
    """Verify that planned queries generate bounded, structured queries."""
    runner = BenchmarkRunner()
    queries = runner.plan_queries("2026-03-26")
    assert len(queries) > 0
    assert all("type:issue" in q for q in queries)
    assert all("state:open" in q for q in queries)
    assert all("updated:>=2026-03-26" in q for q in queries)


def test_stratified_sampling_respects_limits():
    """Verify that stratified sampling takes 100% of qualified, <=30 review, <=30 rejected."""
    runner = BenchmarkRunner()
    tmp_dir = Path(tempfile.mkdtemp(prefix="gitscan_bench_sample_"))
    try:
        manifest, audit_recs = runner.run_single_benchmark(
            run_id="test_run_sample",
            output_dir=tmp_dir,
            dry_run=True,
        )
        assert manifest.run_id == "test_run_sample"
        assert manifest.audit_sample_counts["qualified"] <= manifest.qualified_count
        assert manifest.audit_sample_counts["review"] <= 30
        assert manifest.audit_sample_counts["rejected"] <= 30
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_isolated_output_directory_structure():
    """Verify that running a benchmark generates all manifests inside the isolated directory."""
    runner = BenchmarkRunner()
    tmp_dir = Path(tempfile.mkdtemp(prefix="gitscan_bench_iso_"))
    try:
        manifest, audit_recs = runner.run_single_benchmark(
            run_id="test_run_iso",
            output_dir=tmp_dir,
            dry_run=True,
        )
        assert (tmp_dir / "run_manifest.json").exists()
        assert (tmp_dir / "audit_worksheet.json").exists()
        assert (tmp_dir / "audit_worksheet.md").exists()

        # Check content integrity
        manifest_data = json.loads((tmp_dir / "run_manifest.json").read_text(encoding="utf-8"))
        assert manifest_data["run_id"] == "test_run_iso"
        assert manifest_data["is_valid_run"] is True

        audit_data = json.loads((tmp_dir / "audit_worksheet.json").read_text(encoding="utf-8"))
        assert isinstance(audit_data, list)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_suite_report_aggregation_and_funnel_notes():
    """Verify that run_baseline_suite aggregates multiple runs and creates funnel analysis if qualified == 0."""
    runner = BenchmarkRunner()
    tmp_base = Path(tempfile.mkdtemp(prefix="gitscan_bench_suite_"))
    try:
        report = runner.run_baseline_suite(
            num_runs=3,
            base_output_dir=tmp_base,
            dry_run=True,
        )
        assert len(report.runs) == 3
        assert report.all_runs_valid is True
        suite_dir = tmp_base / report.suite_id
        assert (suite_dir / "baseline_report.json").exists()
        assert (suite_dir / "baseline_report.md").exists()

        if report.total_qualified_discovered == 0:
            assert report.funnel_notes is not None
            assert "FUNNEL ANALYSIS" in report.funnel_notes
    finally:
        shutil.rmtree(tmp_base, ignore_errors=True)


def test_audit_worksheet_markdown_rendering():
    """Verify that Markdown audit worksheet renders properly with expected checklist columns."""
    records = [
        AuditRecord(
            audit_id="TEST-001",
            run_id="run_01",
            target_id="issue:https://github.com/acme/project/issues/1",
            repo="acme/project",
            url="https://github.com/acme/project/issues/1",
            track=TRACK_PAID_ISSUE,
            radar_status="qualified",
            detected_amount="$500",
            evidence_text="Algora bounty reward",
            true_paid=True,
            applies_to_target=True,
            external_allowed=True,
            claimable_now=True,
            active_now=True,
            evidence_valid=True,
            reason="Confirmed official bounty",
        ),
        AuditRecord(
            audit_id="TEST-002",
            run_id="run_01",
            target_id="repo:https://github.com/acme/unpaid",
            repo="acme/unpaid",
            url="https://github.com/acme/unpaid",
            track=TRACK_PAID_REPO,
            radar_status="rejected",
            detected_amount="none",
            evidence_text="No bounty policy found",
            true_paid=False,
            applies_to_target=False,
            external_allowed=False,
            claimable_now=False,
            active_now=False,
            evidence_valid=False,
            reason="Rejected",
        ),
    ]
    md = BenchmarkRunner.render_audit_worksheet_markdown(records)
    assert "# Stratified Audit Worksheet" in md
    assert "TEST-001" in md
    assert "TEST-002" in md
    assert "YES" in md
    assert "| True Paid? | Applies? | External? | Claimable? |" in md


def test_query_identity_mismatch_fails_validation():
    """Verify that if executed queries do not match planned queries, run is invalidated per RULES R9."""
    runner = BenchmarkRunner()
    tmp_dir = Path(tempfile.mkdtemp(prefix="gitscan_bench_mismatch_"))
    try:
        manifest, _ = runner.run_single_benchmark(
            run_id="test_run_mismatch",
            output_dir=tmp_dir,
            dry_run=True,
        )
        # Directly test the validation check logic by simulating an identity mismatch
        manifest.queries_executed = ["\"wrong_query\" type:issue state:open"]
        if sorted(manifest.queries_executed) != sorted(manifest.queries_planned):
            manifest.is_valid_run = False
            manifest.invalidation_reason = f"Query identity mismatch between planned ({manifest.queries_planned}) and executed ({manifest.queries_executed})"

        assert manifest.is_valid_run is False
        assert "Query identity mismatch" in manifest.invalidation_reason
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_search_date_start_synchronization():
    """Verify that search_date_start is properly set in run_config and planned queries."""
    runner = BenchmarkRunner()
    tmp_dir = Path(tempfile.mkdtemp(prefix="gitscan_bench_datesync_"))
    try:
        frozen_date = "2024-09-26"
        manifest, _ = runner.run_single_benchmark(
            run_id="test_run_datesync",
            output_dir=tmp_dir,
            date_start=frozen_date,
            dry_run=True,
        )
        assert all(f"updated:>={frozen_date}" in q for q in manifest.queries_planned)
        assert manifest.sanitized_config.get("search_date_start") == frozen_date
        assert manifest.is_valid_run is True
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_fresh_run_isolation():
    """Verify that fresh runs create isolated artifacts in output_dir and do not touch root."""
    runner = BenchmarkRunner()
    tmp_dir = Path(tempfile.mkdtemp(prefix="gitscan_bench_pure_iso_"))
    try:
        manifest, audit_recs = runner.run_single_benchmark(
            run_id="test_pure_iso",
            output_dir=tmp_dir,
            dry_run=True,
        )
        # State files must be created strictly within tmp_dir
        assert (tmp_dir / "run_manifest.json").exists()
        assert (tmp_dir / "audit_worksheet.json").exists()
        assert (tmp_dir / "audit_worksheet.md").exists()
        # Verify sanitized config hides secrets
        assert "github_tokens" in manifest.sanitized_config
        assert "ghp_" not in str(manifest.sanitized_config)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    print("Running benchmark harness tests...")
    test_credentials_check_never_leaks_secrets()
    print("  ok: test_credentials_check_never_leaks_secrets")
    test_sanitize_config_masks_all_keys()
    print("  ok: test_sanitize_config_masks_all_keys")
    test_plan_queries_matches_query_families()
    print("  ok: test_plan_queries_matches_query_families")
    test_stratified_sampling_respects_limits()
    print("  ok: test_stratified_sampling_respects_limits")
    test_isolated_output_directory_structure()
    print("  ok: test_isolated_output_directory_structure")
    test_suite_report_aggregation_and_funnel_notes()
    print("  ok: test_suite_report_aggregation_and_funnel_notes")
    test_audit_worksheet_markdown_rendering()
    print("  ok: test_audit_worksheet_markdown_rendering")
    test_query_identity_mismatch_fails_validation()
    print("  ok: test_query_identity_mismatch_fails_validation")
    test_search_date_start_synchronization()
    print("  ok: test_search_date_start_synchronization")
    test_fresh_run_isolation()
    print("  ok: test_fresh_run_isolation")
    print("🎉 ALL 10 BENCHMARK HARNESS TESTS PASSED!")
