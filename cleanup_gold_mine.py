#!/usr/bin/env python3
"""
Gold Mine Cleanup Script

Removes all entries from target_repo.json where:
  - verification_status != "VERIFIED"  OR
  - legitimacy_score < 6

Run once before deploying the Gold Mine filter, or any time to purge legacy data.
"""

import json
import shutil
import sys
from pathlib import Path


def cleanup_target_repo(input_path: str, dry_run: bool = True) -> int:
    """
    Read target_repo.json, filter to Gold Mine standard, write back.

    Args:
        input_path: Path to target_repo.json
        dry_run: If True, only report what would be removed (no file changes)

    Returns:
        Number of entries removed
    """
    path = Path(input_path)
    if not path.exists():
        print(f"[CLEANUP] File not found: {path}")
        return 0

    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, list):
        print(f"[CLEANUP] Unexpected format in {path}: expected list, got {type(data).__name__}")
        return 0

    original_count = len(data)
    gold_mine_entries = [
        entry for entry in data
        if entry.get("verification_status") == "VERIFIED"
        and int(entry.get("legitimacy_score", 0)) >= 6
    ]
    removed_count = original_count - len(gold_mine_entries)

    print(f"[CLEANUP] {path}: {original_count} entries total")
    print(f"[CLEANUP] {path}: {len(gold_mine_entries)} entries survive Gold Mine filter")
    print(f"[CLEANUP] {path}: {removed_count} entries will be {'REMOVED' if not dry_run else 'removed (dry-run)'}")

    if dry_run:
        print(f"[CLEANUP] DRY RUN — no changes written. Re-run with --confirm to apply.")
        return removed_count

    # Backup before writing
    backup_path = path.with_suffix(".json.pre-gold-mine-backup")
    shutil.copyfile(path, backup_path)
    print(f"[CLEANUP] Backup written to: {backup_path}")

    with open(path, "w", encoding="utf-8") as f:
        json.dump(gold_mine_entries, f, indent=2)

    print(f"[CLEANUP] Written {len(gold_mine_entries)} Gold Mine entries to {path}")
    return removed_count


if __name__ == "__main__":
    dry_run = "--confirm" not in sys.argv
    input_file = sys.argv[1] if len(sys.argv) > 1 else "target_repo.json"
    removed = cleanup_target_repo(input_file, dry_run=dry_run)
    sys.exit(0)
