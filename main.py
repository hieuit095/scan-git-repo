"""
Bounty Hunter Radar — CLI Entrypoint

Parses CLI arguments, loads environment variables, configures logging,
and kicks off the bounty discovery pipeline.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from pydantic import ValidationError

from models import ScanConfig
from scanner import Scanner, ScannerError


def _configure_logging(verbose: bool) -> None:
    """Set up structured logging with timestamps."""
    level = logging.DEBUG if verbose else logging.INFO

    formatter = logging.Formatter(
        fmt="%(asctime)s │ %(levelname)-8s │ %(name)s │ %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    if not root_logger.handlers:
        # Reconfigure sys.stdout to guarantee utf-8 on Windows cp1252 consoles
        if getattr(sys.stdout, "encoding", "").lower() != "utf-8":
            try:
                sys.stdout.reconfigure(encoding="utf-8")
            except Exception:
                pass

        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(level)
        console_handler.setFormatter(formatter)
        root_logger.addHandler(console_handler)

    # Suppress noisy third-party loggers
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def _build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="bounty-radar",
        description=(
            "Bounty Hunter Radar — Discover legitimately paid GitHub bounty issues "
            "AND funded Open-Source Ecosystems (Macro-Targets) across all platforms."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Environment Variables:
  GITHUB_TOKENS         Comma-separated GitHub tokens (required, e.g. "ghp_A,ghp_B,ghp_C")
  MINIMAX_API_KEY       MiniMax API key for AI bounty verification (required)
  TARGET_LANGUAGES      Comma-separated target languages (required, e.g. "Python,JavaScript,Rust")
  SCAN_OUTPUT_DIR       Directory for output files (default: current directory)
  TARGET_ISSUE_FILE     Filename for paid issue targets (default: target_issue.json)
  TARGET_REPO_FILE      Filename for paid ecosystem targets (default: target_repo.json)
  TARGET_FRIENDLY_FILE  Filename for friendly/training targets (default: target.json)
  MIN_FRIENDLY_SCORE    Minimum friendliness score (1-10) for unpaid repos (default: 7.0)
  STAR_RANGE_MIN        Minimum repo star count for search (default: 50)
  STAR_RANGE_MAX        Maximum repo star count for search (default: 5000)
  MIN_QUALIFIED_REPOS   Target number of bounties to find (default: 10)
  AI_BATCH_SIZE         Issues per AI verification batch (default: 10)
  AI_MAX_TOKENS         Max tokens per AI batch compression (default: 45000, range: 5000-100000)
  DAEMON_MODE           Run continuously if "true" (default: false)
  DAEMON_SLEEP_MINUTES  Minutes between daemon cycles (default: 15)

Examples:
  python main.py --languages "Python,Rust" --stars-min 500 --stars-max 10000
  python main.py --min-qualified 20 --verbose --dry-run
  python main.py --daemon --daemon-sleep 30
  python main.py --output-dir ./data/results
""",
    )

    parser.add_argument(
        "--tokens",
        type=str,
        default=None,
        help=(
            "Comma-separated list of GitHub tokens (overrides GITHUB_TOKENS env var). "
            'Example: --tokens "ghp_A,ghp_B,ghp_C"'
        ),
    )
    parser.add_argument(
        "--languages",
        type=str,
        default=None,
        help=(
            "Comma-separated list of target languages (overrides TARGET_LANGUAGES env var). "
            'Example: --languages "Python,JavaScript,Rust"'
        ),
    )
    parser.add_argument(
        "--stars-min",
        type=int,
        default=None,
        help="Minimum repo star count (default: 50, or STAR_RANGE_MIN env var).",
    )
    parser.add_argument(
        "--stars-max",
        type=int,
        default=None,
        help="Maximum repo star count (default: 5000, or STAR_RANGE_MAX env var).",
    )
    parser.add_argument(
        "--min-qualified",
        type=int,
        default=None,
        help="Target number of bounty issues to find (default: 10, or MIN_QUALIFIED_REPOS env var).",
    )
    parser.add_argument(
        "--max-issues",
        type=int,
        default=None,
        help="Maximum number of issues to fully process per search iteration (default: 20).",
    )
    parser.add_argument(
        "--ai-batch-size",
        type=int,
        default=None,
        help="Number of issues to batch per AI verification call (default: 10, or AI_BATCH_SIZE env var).",
    )
    parser.add_argument(
        "--ai-max-tokens",
        type=int,
        default=None,
        help="Max tokens per AI batch compression (default: 45000, range: 5000-100000, or AI_MAX_TOKENS env var).",
    )
    parser.add_argument(
        "--max-search-pages",
        type=int,
        default=None,
        help="Maximum number of GitHub search result pages to fetch (default: 5).",
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default=None,
        help="Output directory for generated files (default: current directory, or SCAN_OUTPUT_DIR env var).",
    )
    parser.add_argument(
        "--target-issue-file",
        type=str,
        default=None,
        help="Target issue filename (default: target_issue.json, or TARGET_ISSUE_FILE env var).",
    )
    parser.add_argument(
        "--target-repo-file",
        type=str,
        default=None,
        help="Target repository filename (default: target_repo.json, or TARGET_REPO_FILE env var).",
    )
    parser.add_argument(
        "--target-friendly-file",
        type=str,
        default=None,
        help="Friendly/training target filename (default: target.json, or TARGET_FRIENDLY_FILE env var).",
    )
    parser.add_argument(
        "--min-friendly-score",
        type=float,
        default=None,
        help="Min friendliness score (1-10) for unpaid repos to qualify as Training Ground (default: 7.0, or MIN_FRIENDLY_SCORE env var).",
    )
    parser.add_argument(
        "--daemon",
        action="store_true",
        default=False,
        help="Run continuously in an infinite loop (default: False, or DAEMON_MODE env var).",
    )
    parser.add_argument(
        "--daemon-sleep",
        type=int,
        default=None,
        help="Sleep time in minutes between daemon iterations (default: 15, or DAEMON_SLEEP_MINUTES env var).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Scan and log results but do not write target.json.",
    )
    parser.add_argument(
        "--continuous",
        action="store_true",
        default=False,
        help="Run infinite search iterations in a single scan without stopping.",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        default=False,
        help="Enable debug-level logging.",
    )

    return parser


def main() -> int:
    """Main entry point. Returns exit code."""
    parser = _build_parser()
    args = parser.parse_args()

    # Load .env file if present
    env_path = Path(".env")
    if env_path.exists():
        load_dotenv(dotenv_path=env_path, override=False, encoding="utf-8")

    _configure_logging(args.verbose)

    logger = logging.getLogger("gitscan.main")
    logger.info("Bounty Hunter Radar v1.0 starting...")

    # Build config from env + CLI overrides
    cli_overrides: dict[str, object] = {}
    if args.tokens is not None:
        cli_overrides["github_tokens"] = [t.strip() for t in args.tokens.split(",") if t.strip()]
    if args.languages is not None:
        cli_overrides["target_languages"] = args.languages
    if args.stars_min is not None:
        cli_overrides["star_range_min"] = args.stars_min
    if args.stars_max is not None:
        cli_overrides["star_range_max"] = args.stars_max
    if args.min_qualified is not None:
        cli_overrides["min_qualified_repos"] = args.min_qualified
    if args.max_issues is not None:
        cli_overrides["max_repos"] = args.max_issues
    if args.ai_batch_size is not None:
        cli_overrides["ai_batch_size"] = args.ai_batch_size
    if args.ai_max_tokens is not None:
        cli_overrides["ai_max_tokens"] = args.ai_max_tokens
    if args.max_search_pages is not None:
        cli_overrides["max_search_pages"] = args.max_search_pages
    if args.output_dir is not None:
        cli_overrides["output_dir"] = args.output_dir
    if args.target_issue_file is not None:
        cli_overrides["target_issue_file"] = args.target_issue_file
    if args.target_repo_file is not None:
        cli_overrides["target_repo_file"] = args.target_repo_file
    if args.target_friendly_file is not None:
        cli_overrides["target_friendly_file"] = args.target_friendly_file
    if args.min_friendly_score is not None:
        cli_overrides["min_friendly_score"] = args.min_friendly_score
    if args.daemon:
        cli_overrides["daemon_mode"] = True
    if args.daemon_sleep is not None:
        cli_overrides["daemon_sleep_minutes"] = args.daemon_sleep
    if args.continuous:
        cli_overrides["continuous_mode"] = True
    cli_overrides["dry_run"] = args.dry_run
    cli_overrides["verbose"] = args.verbose

    try:
        config = ScanConfig.from_env(**cli_overrides)
    except ValidationError as exc:
        logger.error("Configuration error:\n%s", exc)
        print(
            "\n✗ Configuration is invalid. Make sure GITHUB_TOKENS and "
            "MINIMAX_API_KEY are set in your environment or .env file.\n",
            file=sys.stderr,
        )
        return 1
    except ValueError as exc:
        logger.error("Configuration error: %s", exc)
        return 1

    scanner = Scanner(config)

    if config.daemon_mode:
        logger.info(
            "DAEMON MODE ACTIVE: Running continuously with %d minutes sleep between scans.",
            config.daemon_sleep_minutes,
        )
        while True:
            try:
                results = scanner.run_scan()
                if results.qualified:
                    logger.info(
                        "✓ Cycle complete: %d bounties qualified.", len(results.qualified)
                    )
                else:
                    logger.info("Cycle completed but no bounties qualified.")

                logger.info(
                    "Daemon sleeping for %d minutes before next cycle...",
                    config.daemon_sleep_minutes,
                )
                time.sleep(config.daemon_sleep_minutes * 60)

            except ScannerError as exc:
                logger.error("Scan failed during cycle: %s", exc)
                logger.info(
                    "Daemon sleeping for %d minutes before retrying...",
                    config.daemon_sleep_minutes,
                )
                time.sleep(config.daemon_sleep_minutes * 60)
            except KeyboardInterrupt:
                logger.warning("Daemon interrupted by user. Exiting.")
                return 130
            except Exception as exc:
                logger.critical(
                    "Unhandled exception in daemon loop: %s: %s",
                    type(exc).__name__,
                    exc,
                    exc_info=True,
                )
                return 3
    else:
        try:
            results = scanner.run_scan()
        except ScannerError as exc:
            logger.error("Scan failed: %s", exc)
            return 2
        except KeyboardInterrupt:
            logger.warning("Scan interrupted by user.")
            return 130
        except Exception as exc:
            logger.critical(
                "Unhandled exception during scan: %s: %s",
                type(exc).__name__,
                exc,
                exc_info=True,
            )
            return 3

        if results.qualified:
            logger.info(
                "✓ Success: %d bounties qualified and written to %s and %s",
                len(results.qualified),
                config.resolved_issue_path,
                config.resolved_repo_path,
            )
            return 0
        else:
            logger.info(
                "Scan completed but no bounties qualified. "
                "Consider widening star range or adding more languages."
            )
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
