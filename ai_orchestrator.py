import logging
import time
from typing import List

from models import ScanConfig, MacroTargetData, AIVerdict
from minimax_analyzer import MiniMaxAnalyzer
from openrouter_analyzer import OpenRouterAnalyzer

logger = logging.getLogger("gitscan.orchestrator")

class AIOrchestrator:
    """Orchestrates AI providers with a primary/fallback mechanism."""
    def __init__(self, config: ScanConfig):
        self.config = config
        self.minimax = MiniMaxAnalyzer(config)
        self.openrouter = OpenRouterAnalyzer(config)
        self._minimax_cooldown_until: float = 0.0

    def analyze_batch(self, targets: List[MacroTargetData]) -> List[AIVerdict]:
        if not targets:
            return []

        now = time.time()
        use_fallback = False

        if now < self._minimax_cooldown_until:
            use_fallback = True
            current_model = self.openrouter._models[self.openrouter._model_index]
            logger.info(f"🔄 [FAILOVER] Routing batch to OpenRouter Free ({current_model})")

        if not use_fallback:
            try:
                # Primary Call
                return self.minimax.analyze_batch(targets)
            except Exception as e:
                err_str = str(e).lower()
                # Detect rate limits, auth errors, and server errors
                if any(x in err_str for x in ["429", "401", "402", "500", "502", "503", "504", "timeout", "rate limit", "unauthorized", "invalid key"]):
                    logger.critical(f"⚠️ MiniMax Primary Provider unavailable ({e}). Engaging OpenRouter Fallback Fleet...")
                    self._minimax_cooldown_until = now + (15 * 60) # 15 minutes cooldown
                else:
                    logger.critical(f"⚠️ MiniMax Primary Provider failed ({e}). Engaging OpenRouter Fallback Fleet...")
                    self._minimax_cooldown_until = now + (5 * 60) # 5 minutes cooldown for other errors

        # Secondary Call (Fallback)
        return self.openrouter.analyze_batch(targets)
