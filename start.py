"""
Bounty Hunter Radar — V5.3 Ecosystem Due Diligence Dashboard

Rich terminal UI. Tracks ecosystem fund/grant targets with verification status.
Displays: Ecosystems Scanned, Funded Ecosystems Found, and potential USD total.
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

# ── Logging Setup ─────────────────────────────────────────────────────────────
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

# ── Global State ──────────────────────────────────────────────────────────────
config = ScanConfig.from_env(daemon_mode=True, continuous_mode=True, daemon_sleep_minutes=5)
ecosystems_file = Path(config.resolved_repo_path)
history_file = Path(config.output_dir) / "scanned_history.json"
scan_state_file = Path(config.output_dir) / ".scan_state.json"

stats = {
    # Counts
    "ecosystem_count": 0,
    "history_count": 0,
    "verified_count": 0,
    "unverified_count": 0,
    "suspected_count": 0,
    "friendly_seed_count": 0,
    "verified_usd": 0.0,
    "potential_usd": 0.0,
    # Operational
    "status": "Starting...",
    "current_shard": "Locating Shard...",
    "fleet_status": "Initializing...",
    "active_token_suffix": "????",
    "ai_provider": "MiniMax",
    "ai_model": "MiniMax-M2.7",
    # Timer
    "elapsed_seconds": 0,
    "session_scanned": 0,
}

last_mtime = {"ecosystems": 0.0, "history": 0.0, "state": 0.0}
current_scanner = None
initial_history_count = -1

# ── Runtime Timer ─────────────────────────────────────────────────────────────
_start_time: float = time.time()


def _parse_funding_scale(amount_str: str) -> float:
    """Parse funding scale strings like '$50k Grant Pool' → 50000.0."""
    try:
        clean = (
            amount_str.lower()
            .replace("$", "")
            .replace(",", "")
            .replace("usd", "")
            .replace("grant pool", "")
            .replace("grant", "")
            .replace("monthly", "")
            .replace("stipend", "")
            .replace("per month", "")
            .strip()
        )
        # Handle '50k', '25000', '1m' formats
        multipliers = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}
        for suffix, mult in multipliers.items():
            if suffix in clean:
                num_part = clean.replace(suffix, "").strip()
                value = float(num_part) * mult
                return max(0.0, value)
        value = float(clean)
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

    if current_scanner and hasattr(current_scanner, "ai_orchestrator"):
        try:
            orch = current_scanner.ai_orchestrator
            preferred = getattr(orch.config, "llm_provider", "jev").lower()
            if preferred == "jev" and orch.jev:
                stats["ai_provider"] = "TypeSafe: Jev"
                stats["ai_model"] = getattr(orch.config, "jev_model", "~typesafe/jev-latest")
            elif preferred == "openrouter" and orch.openrouter:
                stats["ai_provider"] = "OpenRouter"
                stats["ai_model"] = orch.openrouter._models[orch.openrouter._model_index] + " (Free)"
            elif orch.minimax and time.time() >= orch._minimax_cooldown_until:
                stats["ai_provider"] = "MiniMax"
                stats["ai_model"] = "MiniMax-M2.7"
            elif orch.jev:
                stats["ai_provider"] = "TypeSafe: Jev"
                stats["ai_model"] = getattr(orch.config, "jev_model", "~typesafe/jev-latest")
            elif orch.openrouter:
                stats["ai_provider"] = "OpenRouter"
                stats["ai_model"] = orch.openrouter._models[orch.openrouter._model_index] + " (Free)"
            else:
                stats["ai_provider"] = "None"
                stats["ai_model"] = "N/A"
        except Exception:
            pass

    try:
        eco_mtime = ecosystems_file.stat().st_mtime if ecosystems_file.exists() else 0.0

        if eco_mtime > last_mtime["ecosystems"]:
            eco_data: list = []
            if ecosystems_file.exists():
                try:
                    eco_data = json.loads(ecosystems_file.read_bytes())
                except Exception:
                    pass

            verified_count = 0
            unverified_count = 0
            suspected_count = 0
            friendly_seed_count = 0
            verified_usd = 0.0
            potential_usd = 0.0

            for item in eco_data:
                vstatus = item.get("verification_status", "SUSPECTED")
                funding_scale = item.get("funding_scale", "unknown")
                friendliness = item.get("friendliness_score", 0)
                legitimacy_score = item.get("legitimacy_score", 0)

                if friendliness >= 9:
                    friendly_seed_count += 1

                if vstatus == VERIFICATION_VERIFIED and legitimacy_score >= 6:
                    verified_count += 1
                    verified_usd += _parse_funding_scale(funding_scale)
                elif vstatus == VERIFICATION_UNVERIFIED:
                    unverified_count += 1
                    potential_usd += _parse_funding_scale(funding_scale)
                else:
                    suspected_count += 1
                    potential_usd += _parse_funding_scale(funding_scale)

            stats["ecosystem_count"] = len(eco_data)
            stats["verified_count"] = verified_count
            stats["unverified_count"] = unverified_count
            stats["suspected_count"] = suspected_count
            stats["friendly_seed_count"] = friendly_seed_count
            stats["verified_usd"] = verified_usd
            stats["potential_usd"] = potential_usd

            last_mtime["ecosystems"] = eco_mtime
    except Exception:
        pass

    try:
        if history_file.exists():
            mtime = history_file.stat().st_mtime
            global initial_history_count

            if initial_history_count == -1:
                try:
                    data = json.loads(history_file.read_bytes())
                    stats["history_count"] = len(data) if isinstance(data, (dict, list)) else 0
                    initial_history_count = stats["history_count"]
                    last_mtime["history"] = mtime
                except Exception:
                    initial_history_count = 0
                    stats["history_count"] = 0

            elif mtime > last_mtime["history"]:
                try:
                    data = json.loads(history_file.read_bytes())
                    stats["history_count"] = len(data) if isinstance(data, (dict, list)) else 0
                    last_mtime["history"] = mtime
                except Exception:
                    pass

            stats["session_scanned"] = max(0, stats.get("history_count", 0) - initial_history_count)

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

                    if "current_star_min" in data:
                        star_min = data["current_star_min"]
                    else:
                        star_min = max(config.star_range_min, star_max - 50 + 1)
                        if star_min > star_max:
                            star_min = star_max
                    shard_str = f"[bold cyan]{lang}[/] ★ {star_min}..{star_max}"

                stats["current_shard"] = shard_str
                last_mtime["state"] = mtime
    except Exception:
        pass


# ── Daemon Thread ─────────────────────────────────────────────────────────────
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


# ── UI Layout ─────────────────────────────────────────────────────────────────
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

    # ── Verification breakdown ──
    v_total = stats["verified_count"]
    u_total = stats["unverified_count"]
    s_total = stats["suspected_count"]
    eco_total = stats["ecosystem_count"]

    verified_usd_str = f"[bold green]✅ Verified: ${stats['verified_usd']:,.2f}[/bold green]"
    potential_usd_str = f"[bold yellow]⚠️  Potential: ${stats['potential_usd']:,.2f}[/bold yellow]"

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
        f"🎯 Provider: {stats['ai_provider']} | Model: {stats['ai_model']} | Max: {config.ai_max_tokens // 1000}K tokens",
        f"Env: {os.getenv('AI_MAX_TOKENS', 'N/A')}",
    )
    table.add_row(
        "Ecosystem Verification",
        (
            f"✅ VERIFIED: {v_total}  ·  "
            f"⚠️ UNVERIFIED: {u_total}  ·  "
            f"🔍 SUSPECTED: {s_total}"
        ),
        verified_usd_str,
    )
    table.add_row(
        "Ecosystem Radar",
        (
            f"🛍️ [bold purple]Funded Ecosystems:[/bold purple] {eco_total}  "
            f"🌱 [bold green]Friendly Seeds:[/bold green] {stats['friendly_seed_count']}"
        ),
        potential_usd_str,
    )
    table.add_row(
        "Data Storage",
        f"Dir: {Path(config.output_dir).absolute()}\n[dim]{config.target_repo_file}[/dim]",
        f"[dim]Scanned: {stats['history_count']:,} total[/dim]",
    )

    header_panel = Panel(
        table,
        title="[bold red]🛍️ ECOSYSTEM DUE DILIGENCE RADAR v5.3[/bold red]",
        border_style="red",
    )

    log_text = Text()
    for line in list(log_queue):
        if "[FILTERED]" in line:
            log_text.append(line + "\n", style="dim white")
        elif "[WARM-UP]" in line:
            log_text.append(line + "\n", style="bold yellow")
        elif "[FAILOVER]" in line or "Failover Active" in line:
            log_text.append(line + "\n", style="bold red")
        elif "[ROTATION]" in line:
            log_text.append(line + "\n", style="bold magenta")
        elif "✅" in line or "🌱" in line:
            log_text.append(line + "\n", style="bold green")
        elif "⚠️" in line:
            log_text.append(line + "\n", style="bold yellow")
        elif "[ERROR]" in line:
            log_text.append(line + "\n", style="bold red")
        else:
            log_text.append(line + "\n")

    log_panel = Panel(
        log_text,
        title="[bold green]Strategic Intelligence Stream[/bold green]",
        border_style="green",
    )

    layout["header"].update(header_panel)
    layout["logs"].update(log_panel)


# ── Main Entry ────────────────────────────────────────────────────────────────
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
