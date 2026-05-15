import sys

# 1. Patch scanner.py
with open("scanner.py", "r", encoding="utf-8") as f:
    s = f.read()

s = s.replace(
    "is_warmup = (time.time() - self._start_time) < 1800\n                should_flush_early = is_warmup and len(self._ai_pending_queue) >= 1",
    "is_first_flush = not hasattr(self, '_has_flushed') or not self._has_flushed\n                should_flush_early = (is_first_flush and len(self._ai_pending_queue) >= 1) or \\\n                                     (len(self._ai_pending_queue) >= self._config.ai_batch_size // 2)"
)

s = s.replace(
    'def _flush_ai_queue(self, qualified_entries: List[TargetEntry], stats: dict, force: bool = False) -> None:\n        """Process pending macro targets in token-aware batches."""\n        max_tokens = self._config.ai_max_tokens',
    'def _flush_ai_queue(self, qualified_entries: List[TargetEntry], stats: dict, force: bool = False) -> None:\n        """Process pending macro targets in token-aware batches."""\n        self._has_flushed = True\n        max_tokens = self._config.ai_max_tokens'
)

s = s.replace('prefix=".gitscan-tmp-") as tf:', 'prefix=".gitscan-tmp-", encoding="utf-8") as tf:')

s = s.replace(
    "verdicts = {v.target_url: v for v in verdicts_list}\n\n                # ── Single-Sink Write: target_repo.json ───────────────\n                for macro in current_batch:\n                    url = macro.repo_url\n                    verdict = verdicts.get(url)",
    "verdicts = {v.target_url.lower().rstrip('/'): v for v in verdicts_list}\n\n                # ── Single-Sink Write: target_repo.json ───────────────\n                for macro in current_batch:\n                    url = macro.repo_url\n                    normalized_macro_url = url.lower().rstrip('/')\n                    verdict = verdicts.get(normalized_macro_url)"
)

with open("scanner.py", "w", encoding="utf-8") as f:
    f.write(s)

# 2. Patch github_client.py
with open("github_client.py", "r", encoding="utf-8") as f:
    g = f.read()

g = g.replace(
    'f"stars:{star_min}..{star_max}"\n            )',
    'f"stars:{star_min}..{star_max} "\n                f"pushed:>{date_start}"\n            )'
)

g = g.replace(
    '# HTTP 429: Primary rate limit - rotate token and retry immediately\n                if response.status_code == 429:',
    '# HTTP 401: Unauthorized - rotate token and retry\n                if response.status_code == 401:\n                    logger.warning(f"Token {current_token[-4:]} is unauthorized/invalid (401). Marking as exhausted.")\n                    self._fleet.update_token_state(current_token, 0, 5000, None)\n                    continue\n\n                # HTTP 429: Primary rate limit - rotate token and retry immediately\n                if response.status_code == 429:'
)

with open("github_client.py", "w", encoding="utf-8") as f:
    f.write(g)

print("All fixes applied.")
