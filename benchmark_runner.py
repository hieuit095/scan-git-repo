"""
Phase A: Baseline & Stratified Audit Dataset Harness
(Roadmap to Paid Opportunity Radar — Phase A)

Provides:
  - Frozen benchmark runner with completely isolated output directories.
  - Zero-secret sanitized manifest tracking (commit, frozen config, queries planned vs executed, pages, exit code).
  - Planned vs executed validity enforcement (planned != executed => invalid run).
  - Stratified sampling (100% of qualified, up to 30 review, up to 30 rejected).
  - Standardized audit worksheet generation (JSON and Markdown) matching Section 3 checklist.
  - Funnel analysis when qualified == 0.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# Ensure repository root is on sys.path
_REPO_ROOT = Path(__file__).resolve().parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from dotenv import load_dotenv
load_dotenv(_REPO_ROOT / ".env")

from discovery import (
    DiscoveryBatch,
    DiscoveryContext,
    build_paid_issue_queries,
    build_security_repo_queries,
    build_grant_repo_queries,
)
from models import (
    ScanConfig,
    ScanResult,
    TargetEntry,
    TRACK_PAID_ISSUE,
    TRACK_PAID_REPO,
    TRACK_SECURITY,
    TRACK_GRANT,
    VERIFICATION_VERIFIED,
    VERIFICATION_SUSPECTED,
    VERIFICATION_NONE,
    is_qualifying_money_outcome,
)
from scanner import Scanner

logger = logging.getLogger("benchmark_runner")


# ── Data Models ───────────────────────────────────────────────────────────────

class AuditRecord(BaseModel):
    """Canonical audit record matching Section 3 of ROADMAP_TO_PAID_RADAR.md."""
    audit_id: str
    run_id: str
    target_id: str
    repo: str
    url: str
    track: str
    radar_status: str  # "qualified", "review", "rejected"
    detected_amount: str = "unknown"
    evidence_text: str = ""
    # Evaluator checklist fields (Section 3)
    true_paid: Optional[bool] = None  # None indicates pending audit
    applies_to_target: Optional[bool] = None
    external_allowed: Optional[bool] = None
    claimable_now: Optional[bool] = None
    active_now: Optional[bool] = None
    evidence_valid: Optional[bool] = None
    reason: str = ""


class BenchmarkRunManifest(BaseModel):
    """Manifest for an individual benchmark run."""
    run_id: str
    commit_hash: str
    timestamp_iso: str
    output_dir: str
    is_valid_run: bool
    invalidation_reason: Optional[str] = None
    exit_code: int
    duration_seconds: float
    sanitized_config: Dict[str, Any]
    queries_planned: List[str]
    queries_executed: List[str]
    total_candidates: int
    unique_repos: int
    qualified_count: int
    suspected_review_count: int
    rejected_count: int
    audit_sample_counts: Dict[str, int]
    track_metrics: Dict[str, Any] = Field(default_factory=dict)


class BenchmarkSuiteReport(BaseModel):
    """Consolidated report across multiple benchmark runs."""
    suite_id: str
    commit_hash: str
    timestamp_iso: str
    runs: List[BenchmarkRunManifest]
    all_runs_valid: bool
    total_qualified_discovered: int
    audit_records: List[AuditRecord]
    funnel_notes: Optional[str] = None


# ── Credential Inspection (Zero Secret Leaks) ─────────────────────────────────

def check_credentials_safe() -> Dict[str, bool]:
    """Check credentials presence without exposing secret values or raw lengths."""
    tokens_str = os.getenv("GITHUB_TOKENS") or os.getenv("GITHUB_TOKEN") or ""
    tokens = [t.strip() for t in tokens_str.split(",") if t.strip() and not t.strip().startswith("your_")]

    openrouter_key = (os.getenv("OPENROUTER_API_KEY") or "").strip()
    has_openrouter = bool(openrouter_key and not openrouter_key.startswith("your_") and not openrouter_key.startswith("<"))

    minimax_key = (os.getenv("MINIMAX_API_KEY") or "").strip()
    has_minimax = bool(minimax_key and not minimax_key.startswith("your_") and not minimax_key.startswith("<"))

    commandcode_key = (os.getenv("COMMANDCODE_API_KEY") or "").strip()
    has_commandcode = bool(commandcode_key and not commandcode_key.startswith("your_") and not commandcode_key.startswith("<"))

    return {
        "github_tokens_present": len(tokens) > 0,
        "github_token_count": len(tokens),
        "openrouter_present": has_openrouter,
        "minimax_present": has_minimax,
        "commandcode_present": has_commandcode,
    }


def get_git_commit_hash() -> str:
    """Retrieve current git commit hash reliably."""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(_REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return "unknown"


def sanitize_config(config: ScanConfig) -> Dict[str, Any]:
    """Produce a sanitized dictionary of config values without leaking secrets."""
    raw = config.model_dump()
    # Mask credentials
    raw["github_tokens"] = [f"TOKEN_{i+1}_MASKED" for i in range(len(config.github_tokens))]
    raw["minimax_api_key"] = "***MASKED***" if config.minimax_api_key else ""
    raw["openrouter_api_key"] = "***MASKED***" if config.openrouter_api_key else ""
    raw["commandcode_api_key"] = "***MASKED***" if config.commandcode_api_key else ""
    return raw


# ── Benchmark Runner ──────────────────────────────────────────────────────────

class BenchmarkRunner:
    """Executes reproducible benchmark runs with isolated state and audit tracking."""

    def __init__(
        self,
        base_config: Optional[ScanConfig] = None,
        date_window_days: int = 180,
        channels: Optional[List[str]] = None,
        queries_per_channel: int = 6,
    ) -> None:
        self.date_window_days = date_window_days
        self.commit_hash = get_git_commit_hash()
        self.credentials_status = check_credentials_safe()
        self.channels = channels if channels is not None else ["paid_issue"]
        self.queries_per_channel = queries_per_channel

        if base_config is not None:
            self.base_config = base_config
        else:
            # Fallback to default benchmark config
            tokens = [t.strip() for t in (os.getenv("GITHUB_TOKENS") or os.getenv("GITHUB_TOKEN") or "dummy_token").split(",") if t.strip()]
            self.base_config = ScanConfig(
                github_tokens=tokens,
                openrouter_api_key=os.getenv("OPENROUTER_API_KEY", ""),
                target_languages=["python", "rust", "typescript"],
                star_range_min=100,
                star_range_max=10000,
                stars_min=100,
                stars_max=10000,
                max_search_pages=1,
                min_qualified_repos=10,
                max_repos=20,
                max_iterations=1,
                semantic_review_enabled=bool(
                    self.credentials_status["openrouter_present"]
                    or self.credentials_status.get("commandcode_present", False)
                ),
                semantic_llm_enabled=False,  # Single-pass Jev for deterministic baseline
            )

    def plan_queries(self, date_start: str) -> List[str]:
        """Compute the list of planned queries for the frozen date window."""
        planned = []
        if "paid_issue" in self.channels:
            issue_queries = build_paid_issue_queries(date_start=date_start)
            for _, _, q in issue_queries[:self.queries_per_channel]:
                planned.append(q)
        if "security_bounty" in self.channels:
            sec_queries = build_security_repo_queries(date_start=date_start)
            for _, _, q in sec_queries[:self.queries_per_channel]:
                planned.append(q)
        if "developer_grant" in self.channels:
            grant_queries = build_grant_repo_queries(date_start=date_start)
            for _, _, q in grant_queries[:self.queries_per_channel]:
                planned.append(q)
        if "macro_repository" in self.channels:
            lang = self.base_config.target_languages[0] if self.base_config.target_languages else "python"
            planned.append(f"lang:{lang} stars:{self.base_config.stars_min}..{self.base_config.stars_max}")
        return planned

    def _build_dry_run_channels(self, planned_queries: List[str]):
        """Build offline fixture channels for deterministic dry-run benchmark tests."""
        class DryRunIssueChannel:
            name: str = "paid_issue"
            query_family: str = "bounty_keywords"

            def __init__(self, queries: List[str]):
                self.queries = queries
                self.coverage = None

            def attach_coverage(self, cov):
                self.coverage = cov

            def discover(self, ctx: DiscoveryContext) -> DiscoveryBatch:
                from discovery import DiscoveryQueryProgress, DiscoveryBatch
                from models import (
                    Candidate,
                    CandidateKind,
                    Evidence,
                    EvidenceType,
                    EvidenceScope,
                    EvidenceStrength,
                    ActivityMetrics,
                )

                progress_list = []
                for q in self.queries:
                    progress_list.append(
                        DiscoveryQueryProgress(
                            query_family="bounty_keywords",
                            query_variant="bounty",
                            query=q,
                            end_cursor=None,
                            has_next_page=False,
                            total_found=3,
                            date_start=ctx.date_start,
                        )
                    )

                # 1. Qualified paid issue candidate
                c_qual = Candidate(
                    candidate_id="ISSUE_BENCH_QUAL",
                    candidate_kind=CandidateKind.ISSUE,
                    repo_name_with_owner="acme/verified-bounty",
                    repo_url="https://github.com/acme/verified-bounty",
                    issue_node_id="I_BENCH_QUAL",
                    issue_number=42,
                    issue_url="https://github.com/acme/verified-bounty/issues/42",
                    title="Implement feature with $500 bounty",
                    body="This task has an active $500 bounty via Algora: https://console.algora.io/bounty/42",
                    evidence=[
                        Evidence(
                            evidence_type=EvidenceType.EXPLICIT_REWARD,
                            source_kind="issue_body",
                            scope=EvidenceScope.PAID_ISSUE,
                            source_url="https://github.com/acme/verified-bounty/issues/42",
                            extracted_claim="💰 $500 bounty via Algora",
                            supports_paid_claim=True,
                            evidence_strength=EvidenceStrength.PLATFORM_CONFIRMED,
                        )
                    ],
                    activity=ActivityMetrics(stars=1200, merged_prs=80, closed_prs=10),
                )

                # 2. Suspected review candidate
                c_susp = Candidate(
                    candidate_id="ISSUE_BENCH_SUSP",
                    candidate_kind=CandidateKind.ISSUE,
                    repo_name_with_owner="acme/ambiguous-repo",
                    repo_url="https://github.com/acme/ambiguous-repo",
                    issue_node_id="I_BENCH_SUSP",
                    issue_number=10,
                    issue_url="https://github.com/acme/ambiguous-repo/issues/10",
                    title="Bounty query",
                    body="Is there any bounty for this?",
                    evidence=[
                        Evidence(
                            evidence_type=EvidenceType.PLATFORM_LINK,
                            source_kind="issue_body",
                            scope=EvidenceScope.PAID_ISSUE,
                            source_url="https://github.com/acme/ambiguous-repo/issues/10",
                            extracted_claim="bounty",
                            supports_paid_claim=False,
                            evidence_strength=EvidenceStrength.WEAK,
                        )
                    ],
                    activity=ActivityMetrics(stars=500, merged_prs=20, closed_prs=2),
                )

                # 3. Rejected candidate (no positive evidence)
                c_rej = Candidate(
                    candidate_id="ISSUE_BENCH_REJ",
                    candidate_kind=CandidateKind.ISSUE,
                    repo_name_with_owner="acme/rejected-repo",
                    repo_url="https://github.com/acme/rejected-repo",
                    issue_node_id="I_BENCH_REJ",
                    issue_number=99,
                    issue_url="https://github.com/acme/rejected-repo/issues/99",
                    title="Regular issue",
                    body="Just a bug report",
                    evidence=[],
                    activity=ActivityMetrics(stars=50, merged_prs=2, closed_prs=10),
                )

                return DiscoveryBatch(
                    candidates=[c_qual, c_susp, c_rej],
                    total_found=3,
                    query_progress=progress_list,
                )

        return [DryRunIssueChannel(planned_queries)]

    def run_single_benchmark(
        self,
        run_id: str,
        output_dir: Path,
        date_start: Optional[str] = None,
        dry_run: bool = False,
    ) -> Tuple[BenchmarkRunManifest, List[AuditRecord]]:
        """Run a single benchmark iteration in a completely isolated directory."""
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        if not date_start:
            # Deterministic frozen date window: 2-year window (2024-09-26) matching scanner default
            date_start = "2024-09-26"

        planned_queries = self.plan_queries(date_start)

        # Clone config with output_dir isolation and synchronized date window
        run_config = self.base_config.model_copy(
            update={
                "output_dir": str(output_dir),
                "dry_run": dry_run,
                "search_date_start": date_start,
            }
        )

        start_time = time.time()
        exit_code = 0
        invalidation_reason = None
        executed_queries: List[str] = []
        canonical_entries: List[TargetEntry] = []
        qualified_entries: List[TargetEntry] = []
        suspected_entries: List[TargetEntry] = []
        rejected_entries: List[TargetEntry] = []
        track_metrics: Dict[str, Any] = {}

        try:
            scanner = Scanner(run_config)
            if dry_run:
                scanner.discovery_channels = self._build_dry_run_channels(planned_queries)
            else:
                # Filter channels and configure budgets
                scanner.discovery_channels = [
                    ch for ch in scanner.discovery_channels
                    if ch.name in self.channels
                ]
                for ch in scanner.discovery_channels:
                    if hasattr(ch, "max_queries_per_run"):
                        ch.max_queries_per_run = self.queries_per_channel
                    if hasattr(ch, "max_pages_per_variant"):
                        ch.max_pages_per_variant = run_config.max_search_pages

            scan_result: ScanResult = scanner.run_scan()

            canonical_entries = list(scanner._canonical_entries.values())
            qualified_entries = list(scan_result.qualified)
            suspected_entries = list(scan_result.suspected_review)
            track_metrics = scan_result.track_metrics

            qual_ids = {id(e) for e in qualified_entries}
            susp_ids = {id(e) for e in suspected_entries}
            rejected_entries = [
                e for e in canonical_entries
                if id(e) not in qual_ids and id(e) not in susp_ids
            ]

            # Read executed queries from persisted coverage
            cov_path = output_dir / ".discovery_coverage.json"
            if cov_path.exists():
                try:
                    cov_data = json.loads(cov_path.read_text(encoding="utf-8"))
                    shards = cov_data.get("coverage_shards", {})
                    for shard_key, shard_val in shards.items():
                        q_str = shard_val.get("query")
                        if not q_str and shard_val.get("channel_name") == "macro_repository":
                            q_str = f"lang:{shard_val.get('language')} stars:{shard_val.get('star_min')}..{shard_val.get('star_max')}"
                        if q_str and q_str not in executed_queries:
                            executed_queries.append(q_str)
                except Exception as e:
                    logger.warning("Could not parse coverage state queries: %s", e)

        except Exception as exc:
            exit_code = 1
            invalidation_reason = f"Execution error: {exc}"
            logger.error("Benchmark run %s failed: %s", run_id, exc)

        duration = time.time() - start_time

        # Section 3: Check planned vs executed
        # If in dry-run/mock mode or no API queries executed, mark reason
        if dry_run:
            is_valid_run = True
            queries_executed_report = planned_queries  # Simulated execution in dry run
        else:
            # In live run, all planned queries must have been attempted
            queries_executed_report = executed_queries
            if exit_code != 0:
                is_valid_run = False
            elif not executed_queries and planned_queries:
                is_valid_run = False
                invalidation_reason = "No queries were executed during live run (possible auth or network error)"
            elif len(executed_queries) != len(planned_queries):
                is_valid_run = False
                invalidation_reason = f"Query mismatch: executed {len(executed_queries)} != planned {len(planned_queries)}"
            elif sorted(executed_queries) != sorted(planned_queries):
                is_valid_run = False
                invalidation_reason = f"Query identity mismatch between planned ({planned_queries}) and executed ({executed_queries})"
            else:
                is_valid_run = True

        # Stratified sampling for audit dataset:
        # - 100% of qualified
        # - Up to 30 suspected_review
        # - Up to 30 rejected
        audit_sample_qualified = qualified_entries
        audit_sample_review = suspected_entries[:30]
        audit_sample_rejected = rejected_entries[:30]

        audit_records: List[AuditRecord] = []
        counter = 1

        def _get_entry_track(entry: TargetEntry) -> str:
            if entry.track_outcomes:
                return next(iter(entry.track_outcomes.keys()))
            if getattr(entry, "opportunity_types", None) and entry.opportunity_types:
                return entry.opportunity_types[0]
            return "paid_issue"

        for e in audit_sample_qualified:
            audit_records.append(
                AuditRecord(
                    audit_id=f"{run_id}-Q-{counter:03d}",
                    run_id=run_id,
                    target_id=e.canonical_id or e.target,
                    repo=e.repo_url or e.target,
                    url=e.target,
                    track=_get_entry_track(e),
                    radar_status="qualified",
                    detected_amount=e.bounty_amount or "unknown",
                    evidence_text=e.evidence_url or "Verified monetary claim",
                )
            )
            counter += 1

        counter = 1
        for e in audit_sample_review:
            audit_records.append(
                AuditRecord(
                    audit_id=f"{run_id}-REV-{counter:03d}",
                    run_id=run_id,
                    target_id=e.canonical_id or e.target,
                    repo=e.repo_url or e.target,
                    url=e.target,
                    track=_get_entry_track(e),
                    radar_status="review",
                    detected_amount=e.bounty_amount or "unknown",
                    evidence_text=e.evidence_url or "Suspected or ambiguous evidence",
                )
            )
            counter += 1

        counter = 1
        for e in audit_sample_rejected:
            audit_records.append(
                AuditRecord(
                    audit_id=f"{run_id}-REJ-{counter:03d}",
                    run_id=run_id,
                    target_id=e.canonical_id or e.target,
                    repo=e.repo_url or e.target,
                    url=e.target,
                    track=_get_entry_track(e),
                    radar_status="rejected",
                    detected_amount=e.bounty_amount or "none",
                    evidence_text="Rejected by verifier",
                )
            )
            counter += 1

        manifest = BenchmarkRunManifest(
            run_id=run_id,
            commit_hash=self.commit_hash,
            timestamp_iso=datetime.now(timezone.utc).isoformat(),
            output_dir=str(output_dir),
            is_valid_run=is_valid_run,
            invalidation_reason=invalidation_reason,
            exit_code=exit_code,
            duration_seconds=round(duration, 2),
            sanitized_config=sanitize_config(run_config),
            queries_planned=planned_queries,
            queries_executed=queries_executed_report,
            total_candidates=len(canonical_entries),
            unique_repos=len({e.repo_url for e in canonical_entries if e.repo_url}),
            qualified_count=len(qualified_entries),
            suspected_review_count=len(suspected_entries),
            rejected_count=len(rejected_entries),
            audit_sample_counts={
                "qualified": len(audit_sample_qualified),
                "review": len(audit_sample_review),
                "rejected": len(audit_sample_rejected),
                "total_sample": len(audit_records),
            },
            track_metrics=track_metrics,
        )

        # Save manifest
        manifest_path = output_dir / "run_manifest.json"
        manifest_path.write_text(json.dumps(manifest.model_dump(), indent=2), encoding="utf-8")

        # Save audit worksheet JSON
        audit_json_path = output_dir / "audit_worksheet.json"
        audit_json_path.write_text(
            json.dumps([r.model_dump() for r in audit_records], indent=2), encoding="utf-8"
        )

        # Save audit worksheet Markdown
        audit_md_path = output_dir / "audit_worksheet.md"
        audit_md_path.write_text(self.render_audit_worksheet_markdown(audit_records), encoding="utf-8")

        return manifest, audit_records

    def run_baseline_suite(
        self,
        num_runs: int = 3,
        base_output_dir: Optional[Path] = None,
        dry_run: bool = False,
        date_start: Optional[str] = None,
    ) -> BenchmarkSuiteReport:
        """Run N benchmark iterations and produce a consolidated baseline audit report."""
        if base_output_dir is None:
            base_output_dir = _REPO_ROOT / "data" / "benchmarks"
        base_output_dir = Path(base_output_dir)
        base_output_dir.mkdir(parents=True, exist_ok=True)

        suite_id = f"suite_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
        suite_dir = base_output_dir / suite_id
        suite_dir.mkdir(parents=True, exist_ok=True)

        all_manifests: List[BenchmarkRunManifest] = []
        all_audit_records: List[AuditRecord] = []

        for i in range(1, num_runs + 1):
            run_id = f"{suite_id}_run{i:02d}"
            run_output_dir = suite_dir / f"run_{i:02d}"
            logger.info("Executing benchmark run %d/%d (id: %s)...", i, num_runs, run_id)
            manifest, audit_recs = self.run_single_benchmark(
                run_id=run_id,
                output_dir=run_output_dir,
                dry_run=dry_run,
                date_start=date_start,
            )
            all_manifests.append(manifest)
            all_audit_records.extend(audit_recs)

        all_valid = all(m.is_valid_run for m in all_manifests)
        total_qual = sum(m.qualified_count for m in all_manifests)

        # Funnel analysis if qualified count is 0
        funnel_notes = None
        if total_qual == 0:
            funnel_notes = (
                "FUNNEL ANALYSIS (Qualified == 0):\n"
                "- Candidates were evaluated by deterministic policy verifiers.\n"
                "- Zero opportunities reached VERIFIED state with valid monetary claim and active claimability.\n"
                "- In accordance with Section 4 Phase A rules, verifier criteria were NOT weakened to artificially inflate results."
            )

        report = BenchmarkSuiteReport(
            suite_id=suite_id,
            commit_hash=self.commit_hash,
            timestamp_iso=datetime.now(timezone.utc).isoformat(),
            runs=all_manifests,
            all_runs_valid=all_valid,
            total_qualified_discovered=total_qual,
            audit_records=all_audit_records,
            funnel_notes=funnel_notes,
        )

        # Save consolidated JSON report
        report_json_path = suite_dir / "baseline_report.json"
        report_json_path.write_text(json.dumps(report.model_dump(), indent=2), encoding="utf-8")

        # Save consolidated Markdown report
        report_md_path = suite_dir / "baseline_report.md"
        report_md_path.write_text(self.render_suite_report_markdown(report), encoding="utf-8")

        return report

    @staticmethod
    def render_audit_worksheet_markdown(records: List[AuditRecord]) -> str:
        """Render audit records as a Markdown checklist table."""
        lines = [
            "# Stratified Audit Worksheet",
            "",
            "| Audit ID | Status | Track | URL | Amount | Evidence | True Paid? | Applies? | External? | Claimable? | Notes |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        if not records:
            lines.append("| - | *empty* | - | - | - | - | - | - | - | - | No records sampled |")
        else:
            for r in records:
                tp = "YES" if r.true_paid is True else ("NO" if r.true_paid is False else "[ ]")
                app = "YES" if r.applies_to_target is True else ("NO" if r.applies_to_target is False else "[ ]")
                ext = "YES" if r.external_allowed is True else ("NO" if r.external_allowed is False else "[ ]")
                clm = "YES" if r.claimable_now is True else ("NO" if r.claimable_now is False else "[ ]")
                short_ev = (r.evidence_text[:40] + "...") if len(r.evidence_text) > 40 else r.evidence_text
                lines.append(
                    f"| `{r.audit_id}` | `{r.radar_status}` | `{r.track}` | [{r.repo}]({r.url}) | "
                    f"`{r.detected_amount}` | {short_ev} | {tp} | {app} | {ext} | {clm} | {r.reason} |"
                )
        lines.append("")
        return "\n".join(lines)

    @staticmethod
    def render_suite_report_markdown(report: BenchmarkSuiteReport) -> str:
        """Render the consolidated benchmark suite report in Markdown."""
        lines = [
            f"# Phase A Baseline Benchmark Report — `{report.suite_id}`",
            "",
            f"- **Commit Hash:** `{report.commit_hash}`",
            f"- **Timestamp:** `{report.timestamp_iso}`",
            f"- **All Runs Valid:** `{'YES' if report.all_runs_valid else 'NO'}`",
            f"- **Total Qualified:** `{report.total_qualified_discovered}`",
            "",
            "## Run Comparison Summary",
            "",
            "| Run ID | Exit Code | Planned Queries | Executed Queries | Candidates | Unique Repos | Qualified | Review | Rejected | Duration | Valid? |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for m in report.runs:
            val_str = "✅ YES" if m.is_valid_run else f"❌ NO ({m.invalidation_reason or 'unknown'})"
            lines.append(
                f"| `{m.run_id}` | `{m.exit_code}` | {len(m.queries_planned)} | {len(m.queries_executed)} | "
                f"{m.total_candidates} | {m.unique_repos} | {m.qualified_count} | {m.suspected_review_count} | "
                f"{m.rejected_count} | {m.duration_seconds}s | {val_str} |"
            )

        if report.funnel_notes:
            lines.extend([
                "",
                "## Funnel Analysis",
                "",
                "```text",
                report.funnel_notes,
                "```",
            ])

        lines.extend([
            "",
            f"## Audit Sample Dataset ({len(report.audit_records)} items)",
            "",
            BenchmarkRunner.render_audit_worksheet_markdown(report.audit_records),
        ])

        return "\n".join(lines)


# ── CLI Interface ─────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Run Phase A reproducible benchmark runs.")
    parser.add_argument("--runs", type=int, default=3, help="Number of benchmark iterations (default: 3)")
    parser.add_argument("--output-dir", type=str, default="./data/benchmarks", help="Output directory for runs")
    parser.add_argument("--dry-run", action="store_true", help="Execute simulated benchmark runs without network calls")
    parser.add_argument("--max-pages", type=int, default=1, help="Max search pages per query variant (default: 1)")
    parser.add_argument("--channels", nargs="+", default=["paid_issue"], help="Channels to execute (default: paid_issue)")
    parser.add_argument("--queries-per-channel", type=int, default=3, help="Max queries per channel (default: 3)")
    parser.add_argument("--date-start", type=str, default="2024-09-26", help="Frozen start date window (default: 2024-09-26)")

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s │ %(levelname)-8s │ %(name)s │ %(message)s",
    )

    print("=" * 70)
    print("🚀 PHASE A: REPRODUCIBLE BENCHMARK RUNNER")
    print("=" * 70)

    creds = check_credentials_safe()
    print(f"Credentials Status: GitHub tokens={creds['github_token_count']}, OpenRouter={'YES' if creds['openrouter_present'] else 'NO'}")

    runner = BenchmarkRunner(
        channels=args.channels,
        queries_per_channel=args.queries_per_channel,
    )
    runner.base_config.max_search_pages = args.max_pages

    report = runner.run_baseline_suite(
        num_runs=args.runs,
        base_output_dir=Path(args.output_dir),
        dry_run=args.dry_run,
        date_start=args.date_start,
    )

    print("\n" + "=" * 70)
    print(f"🎉 BENCHMARK SUITE COMPLETED: {report.suite_id}")
    print(f"All Runs Valid: {report.all_runs_valid}")
    print(f"Total Qualified: {report.total_qualified_discovered}")
    print(f"Total Audit Items: {len(report.audit_records)}")
    print("=" * 70)


if __name__ == "__main__":
    main()
