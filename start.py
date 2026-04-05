"""
Bounty Hunter Radar — V4.2 The Autonomous Predator Dashboard
================================================
Rich terminal UI. Tracks both VERIFIED and UNVERIFIED USD across
Micro-Targets (paid issues) and Macro-Targets (ecosystems).
"""

import json
import logging
import os
import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(dotenv_path=Path(".env"), override=False)

from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from models import ScanConfig, VERIFICATION_VERIFIED, VERIFICATION_UNVERIFIED
from scanner import Scanner

# ── Logging Setup ─────────────────────────────────────────────────────────
log_queue: deque = deque(maxlen=35)


class QueueHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record)
        log_queue.append(msg)


logging.basicConfig(level=logging.INFO, handlers=[])
queue_handler = QueueHandler()
queue_handler.setFormatter(logging.Formatter("%(asctime)s │ %(message)s", datefmt="%H:%M:%S"))
logging.getLogger().addHandler(queue_handler)

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

# ── Global State ──────────────────────────────────────────────────────────
config = ScanConfig.from_env(daemon_mode=True, continuous_mode=True, daemon_sleep_minutes=5)
issue_file = Path(config.resolved_issue_path)
repo_file = Path(config.resolved_repo_path)
friendly_file = Path(config.resolved_friendly_path)
history_file = Path(config.output_dir) / "scanned_history.json"
scan_state_file = Path(config.output_dir) / ".scan_state.json"

stats = {
    # Counts
    "bounty_count": 0,
    "ecosystem_count": 0,
    "friendly_count": 0,
    "history_count": 0,
    "verified_count": 0,
    "unverified_count": 0,
    "suspected_count": 0,
    "verified_usd": 0.0,
    "potential_usd": 0.0,
    "verified_issue_usd": 0.0,
    "verified_issue_count": 0,
    # Operational
    "status": "Starting...",
    "current_shard": "Locating Shard...",
    "hot_repos": [],
    "known_issue_prices": {},
    "fleet_status": "Initializing...",
    "active_token_suffix": "????",
    # Timer
    "elapsed_seconds": 0,
    "session_scanned": 0,
}

last_mtime = {"target": 0.0, "history": 0.0, "state": 0.0}
current_scanner = None
initial_history_count = -1

# ── Runtime Timer ──────────────────────────────────────────────────────────
_start_time: float = time.time()


def _parse_usd(amount_str: str) -> float:
    """Parse '$1,250' → 1250.0. Hard-cap at $50,000 to neutralize hallucinations."""
    USD_HARD_CAP = 50000.0
    try:
        clean = (
            amount_str.lower()
            .replace("$", "")
            .replace(",", "")
            .replace("usd", "")
            .strip()
        )
        value = float(clean)
        # Hard-cap: > $50,000 is a hallucination (ecosystem fund total mistaken for single bounty)
        if value > USD_HARD_CAP:
            return 0.0
        return max(0.0, value)
    except Exception:
        return 0.0


def update_stats() -> None:
    """Poll file system for stat updates (mtime-optimized, only re-parses on change)."""
    global current_scanner
    if current_scanner and hasattr(current_scanner, "_github"):
        try:
            fleet = current_scanner._github.fleet
            stats["fleet_status"] = fleet.get_all_token_gauges()
            stats["active_token_suffix"] = fleet.get_active_token_suffix()
        except Exception:
            pass

    try:
        issue_mtime = issue_file.stat().st_mtime if issue_file.exists() else 0.0
        repo_mtime = repo_file.stat().st_mtime if repo_file.exists() else 0.0
        friendly_mtime = friendly_file.stat().st_mtime if friendly_file.exists() else 0.0
        current_mtime = max(issue_mtime, repo_mtime, friendly_mtime)

        if current_mtime > last_mtime["target"]:
            paid_data: list = []
            if issue_file.exists():
                try: paid_data.extend(json.loads(issue_file.read_bytes()))
                except Exception: pass
            if repo_file.exists():
                try: paid_data.extend(json.loads(repo_file.read_bytes()))
                except Exception: pass

            friendly_data: list = []
            if friendly_file.exists():
                try: friendly_data.extend(json.loads(friendly_file.read_bytes()))
                except Exception: pass

            issues = [d for d in paid_data if d.get("entry_type") == "issue"]
            ecosystems = [d for d in paid_data if d.get("entry_type") == "repo"]
            friendlies = friendly_data  # Already all "friendly" type

            stats["bounty_count"] = len(issues)
            stats["ecosystem_count"] = len(ecosystems)
            stats["friendly_count"] = len(friendlies)

            # ── USD Telemetry: PAID sinks only (issues + ecosystems) ──
            verified_usd = 0.0
            potential_usd = 0.0
            verified_issue_usd = 0.0
            verified_count = 0
            verified_issue_count = 0
            unverified_count = 0
            suspected_count = 0
            repo_counts: dict = {}

            for item in paid_data:  # Friendly targets deliberately excluded from USD
                usd = _parse_usd(item.get("bounty_amount", "unknown"))
                vstatus = item.get("verification_status", "SUSPECTED")
                is_issue = item.get("entry_type") == "issue"

                if vstatus == VERIFICATION_VERIFIED:
                    verified_usd += usd
                    verified_count += 1
                    if is_issue:
                        verified_issue_usd += usd
                        verified_issue_count += 1
                else:
                    potential_usd += usd
                    if vstatus == VERIFICATION_UNVERIFIED:
                        unverified_count += 1
                    else:
                        suspected_count += 1

                # Track hot repos and hot target price changes
                if is_issue:
                    repo_url = item.get("repo_url", "unknown")
                    if repo_url not in repo_counts:
                        repo_counts[repo_url] = {"count": 0, "usd": 0.0, "verified": 0}
                    repo_counts[repo_url]["count"] += 1
                    repo_counts[repo_url]["usd"] += usd
                    if vstatus == VERIFICATION_VERIFIED:
                        repo_counts[repo_url]["verified"] += 1

                    # ── HOT TARGET PRICE CHANGE DETECTION ──
                    issue_url = item.get("issue_url", "")
                    if issue_url:
                        prev_usd = stats.get("known_issue_prices", {}).get(issue_url)
                        if prev_usd is not None and prev_usd != usd and usd > 0:
                            if usd > prev_usd:
                                log_queue.append(f"🚨 [bold red]HOT TARGET[/bold red]: Bounty increased from ${prev_usd:,.0f} to ${usd:,.0f} at {issue_url}")
                            else:
                                log_queue.append(f"🚨 [bold yellow]HOT TARGET[/bold yellow]: Bounty decreased from ${prev_usd:,.0f} to ${usd:,.0f} at {issue_url}")
                        
                        stats["known_issue_prices"][issue_url] = usd

            stats["verified_usd"] = verified_usd
            stats["potential_usd"] = potential_usd
            stats["verified_issue_usd"] = verified_issue_usd
            stats["verified_count"] = verified_count
            stats["verified_issue_count"] = verified_issue_count
            stats["unverified_count"] = unverified_count
            stats["suspected_count"] = suspected_count

            sorted_repos = sorted(
                repo_counts.items(),
                key=lambda x: (x[1]["usd"], x[1]["count"]),
                reverse=True,
            )
            stats["hot_repos"] = sorted_repos[:3]

            last_mtime["target"] = current_mtime
    except Exception:
        pass

    try:
        if history_file.exists():
            mtime = history_file.stat().st_mtime
            global initial_history_count
            
            # If we haven't initialized our baseline yet, force a read
            if initial_history_count == -1:
                try:
                    data = json.loads(history_file.read_bytes())
                    initial_history_count = len(data) if isinstance(data, (dict, list)) else 0
                    stats["history_count"] = initial_history_count
                    stats["session_scanned"] = 0
                    last_mtime["history"] = mtime
                except Exception:
                    initial_history_count = 0
            
            elif mtime > last_mtime["history"]:
                data = json.loads(history_file.read_bytes())
                current_len = len(data) if isinstance(data, (dict, list)) else 0
                stats["history_count"] = current_len
                # Session scanned is the delta since startup
                stats["session_scanned"] = max(0, current_len - initial_history_count)
                last_mtime["history"] = mtime

        if scan_state_file.exists():
            mtime = scan_state_file.stat().st_mtime
            if mtime > last_mtime["state"]:
                data = json.loads(scan_state_file.read_bytes())
                lang_index = data.get("current_lang_index", data.get("current_lang_idx", 0))
                lang = config.target_languages[lang_index] if lang_index < len(config.target_languages) else "Unknown"
                
                sub_shards = data.get("sub_shards", [])
                if sub_shards:
                    shard_str = f"[bold cyan]{lang}[/] ★ {sub_shards[0][0]}..{sub_shards[0][1]} [bold red][Sub-Shard][/bold red]"
                else:
                    star_max = data.get("current_star_max", data.get("current_star_high", config.star_range_max))
                    star_min = data.get("current_star_min", max(config.star_range_min, star_max - 50 + 1))
                    shard_str = f"[bold cyan]{lang}[/] ★ {star_min}..{star_max}"
                    
                stats["current_shard"] = shard_str
                last_mtime["state"] = mtime
    except Exception:
        pass


# ── Daemon Thread ─────────────────────────────────────────────────────────
def daemon_runner() -> None:
    global current_scanner
    while True:
        stats["status"] = "Scanning [bold green]●[/bold green]"
        try:
            current_scanner = Scanner(config)
            current_scanner.run_scan()

            stats["status"] = "Sleeping [bold yellow]●[/bold yellow]"
            sleep_s = config.daemon_sleep_minutes * 60
            log_queue.append(
                f"\n[DAEMON] Cycle complete. Sleeping {config.daemon_sleep_minutes} min...\n"
            )

            for i in range(sleep_s, 0, -1):
                stats["status"] = f"Sleeping ({i}s) [bold yellow]●[/bold yellow]"
                time.sleep(1)

        except Exception as exc:
            tb = traceback.format_exc()
            log_queue.append(f"[ERROR] Scan cycle failed: {exc}\n{tb}")
            stats["status"] = "Error [bold red]●[/bold red]"
            time.sleep(60)


# ── UI Layout ─────────────────────────────────────────────────────────────
layout_manager = Layout()
layout_manager.split_column(
    Layout(name="header", size=14),
    Layout(name="logs"),
)


def update_layout(layout: Layout) -> None:
    update_stats()

    table = Table(expand=True, border_style="red", show_lines=False)
    table.add_column("Module", style="white", ratio=1)
    table.add_column("Target Telemetry", style="red", ratio=3)
    table.add_column("Financial Intelligence", style="green", justify="right", ratio=2)

    lang_str = ", ".join(config.target_languages)
    stars_str = f"★ {config.star_range_min:,} – {config.star_range_max:,}"

    # ── Hot Repos ──
    hot_repos_str = ""
    for r, info in stats["hot_repos"]:
        name_parts = r.rstrip("/").split("/")
        name = "/".join(name_parts[-2:]) if len(name_parts) >= 2 else name_parts[-1]
        verified_marker = " ✅" if info["verified"] > 0 else " ⚠️"
        hot_repos_str += (
            f"{verified_marker} [bold]{name}[/] "
            f"(${info['usd']:,.0f} | {info['count']} bounties)\n"
        )
    if not hot_repos_str:
        hot_repos_str = "[dim]No hot repos yet.[/dim]"

    # ── Verification breakdown ──
    v_total = stats["verified_count"]
    u_total = stats["unverified_count"]
    s_total = stats["suspected_count"]
    eco_total = stats["ecosystem_count"]

    verified_usd_str = f"[bold green]✅ Verified: ${stats['verified_usd']:,.2f}[/bold green]"
    potential_usd_str = f"[bold yellow]⚠️  Potential: ${stats['potential_usd']:,.2f}[/bold yellow]"
    
    avg_usd_str = ""
    if stats.get('verified_issue_count', 0) > 0:
        avg = stats['verified_issue_usd'] / stats['verified_issue_count']
        avg_usd_str = f"[bold cyan]💎 Avg/Issue: ${avg:,.2f}[/bold cyan]\n"

    # ── Runtime Timer ──
    elapsed = int(time.time() - _start_time)
    hours, rem = divmod(elapsed, 3600)
    minutes, seconds = divmod(rem, 60)
    runtime_str = f"{hours:02d}:{minutes:02d}:{seconds:02d}"

    table.add_row(
        "Zero-Trust Engine",
        f"Langs: {lang_str} | Stars: {stars_str}",
        f"Runtime: [bold cyan]{runtime_str}[/bold cyan]\nStatus: {stats['status']}",
    )
    table.add_row(
        "Fleet Tactics",
        f"[bold cyan]{stats['fleet_status']}[/bold cyan]",
        f"[dim]Token: ···{stats['active_token_suffix']}[/dim]",
    )
    table.add_row(
        "Sharding Matrix",
        f"Cursor: {stats['current_shard']}",
        f"[dim]Scanned this session: {stats['session_scanned']:,}[/dim]",
    )
    table.add_row(
        "AI Strategist",
        f"🎯 MiniMax-M2.7 | Max: {config.ai_max_tokens // 1000}K tokens",
        f"Env: {os.getenv('AI_MAX_TOKENS', 'N/A')}\n{avg_usd_str}{verified_usd_str}",
    )
    table.add_row(
        "Verification Matrix",
        (
            f"✅ VERIFIED: {v_total}  ·  "
            f"⚠️  UNVERIFIED: {u_total}  ·  "
            f"🔍 SUSPECTED: {s_total}\n"
            f"🏛️ Ecosystems: {eco_total}  ·  "
            f"🤝 Training: {stats['friendly_count']} [dim](score ≥ {int(config.min_friendly_score)})[/dim]"
        ),
        potential_usd_str,
    )
    table.add_row(
        "Sink Targets",
        hot_repos_str.strip(),
        (
            f"💰 [bold yellow]{stats['bounty_count']}[/] Bounties\n"
            f"🏛️ [bold purple]{stats['ecosystem_count']}[/] Ecosystems\n"
            f"🤝 [bold green]{stats['friendly_count']}[/] Training Grounds\n"
            f"[dim]Scanned: {stats['history_count']}[/dim]"
        ),
    )
    table.add_row(
        "Data Storage",
        f"Dir: {Path(config.output_dir).absolute()}\n[dim]{config.target_issue_file} / {config.target_repo_file} / {config.target_friendly_file}[/dim]",
        f"[dim]{history_file.name}[/dim]",
    )

    header_panel = Panel(
        table,
        title="[bold red]🎖️ B O U N T Y   H U N T E R   R A D A R  V4.2  ·  T H E   A U T O N O M O U S   P R E D A T O R[/bold red]",
        border_style="red",
    )

    log_text = Text("\n".join(log_queue))
    log_panel = Panel(
        log_text,
        title="[bold green]Strategic Intelligence Stream[/bold green]",
        border_style="green",
    )

    layout["header"].update(header_panel)
    layout["logs"].update(log_panel)


# ── Main Entry ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    thread = threading.Thread(target=daemon_runner, daemon=True)
    thread.start()

    console = Console()
    try:
        update_layout(layout_manager)
        with Live(layout_manager, refresh_per_second=4, console=console, screen=True):
            while thread.is_alive():
                update_layout(layout_manager)
                time.sleep(0.25)
    except KeyboardInterrupt:
        console.print("[bold red]Interrupt received (Ctrl+C). Shutting down...[/bold red]")
        sys.exit(0)
