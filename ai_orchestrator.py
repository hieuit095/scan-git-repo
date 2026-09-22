import logging
import time
from typing import List, Optional

from models import ScanConfig, MacroTargetData, AIVerdict
from jev_analyzer import JevAnalyzer
from minimax_analyzer import MiniMaxAnalyzer
from openrouter_analyzer import OpenRouterAnalyzer

logger = logging.getLogger("gitscan.orchestrator")


class AIOrchestrator:
    """
    Orchestrates AI analysis with multi-provider routing (TypeSafe: Jev, OpenRouter, MiniMax)
    and graceful failover.
    """
    def __init__(self, config: ScanConfig):
        self.config = config
        self._minimax_cooldown_until: float = 0.0

        # Initialize analyzers based on availability
        self.jev: Optional[JevAnalyzer] = None
        self.openrouter: Optional[OpenRouterAnalyzer] = None
        if config.openrouter_api_key:
            try:
                self.jev = JevAnalyzer(config)
            except Exception as e:
                logger.warning("Failed to initialize JevAnalyzer: %s", e)

            try:
                self.openrouter = OpenRouterAnalyzer(config)
            except Exception as e:
                logger.warning("Failed to initialize OpenRouterAnalyzer: %s", e)

        self.minimax: Optional[MiniMaxAnalyzer] = None
        if config.minimax_api_key:
            try:
                self.minimax = MiniMaxAnalyzer(config)
            except Exception as e:
                logger.warning("Failed to initialize MiniMaxAnalyzer: %s", e)

    def analyze_batch(self, targets: List[MacroTargetData]) -> List[AIVerdict]:
        if not targets:
            return []

        now = time.time()
        preferred = self.config.llm_provider.lower()

        # Decide primary and fallbacks list
        chain = []
        if preferred == "jev":
            if self.jev: chain.append(("TypeSafe:Jev", self.jev.analyze_batch))
            if self.openrouter: chain.append(("OpenRouter", self.openrouter.analyze_batch))
            if self.minimax and now >= self._minimax_cooldown_until: chain.append(("MiniMax", self.minimax.analyze_batch))
        elif preferred == "openrouter":
            if self.openrouter: chain.append(("OpenRouter", self.openrouter.analyze_batch))
            if self.jev: chain.append(("TypeSafe:Jev", self.jev.analyze_batch))
            if self.minimax and now >= self._minimax_cooldown_until: chain.append(("MiniMax", self.minimax.analyze_batch))
        else: # minimax
            if self.minimax and now >= self._minimax_cooldown_until: chain.append(("MiniMax", self.minimax.analyze_batch))
            if self.jev: chain.append(("TypeSafe:Jev", self.jev.analyze_batch))
            if self.openrouter: chain.append(("OpenRouter", self.openrouter.analyze_batch))

        if not chain:
            logger.critical("❌ No AI analyzer configured or available (check OPENROUTER_API_KEY / MINIMAX_API_KEY).")
            return []

        # Attempt in order
        last_exc: Optional[Exception] = None
        for i, (name, fn) in enumerate(chain):
            try:
                if i == 0:
                    logger.info("🧠 [ANALYSIS] Routing %d targets to %s...", len(targets), name)
                else:
                    logger.info("🔄 [FAILOVER] Falling back to %s for %d targets...", name, len(targets))

                results = fn(targets)
                return results
            except Exception as exc:
                last_exc = exc
                logger.warning("⚠️ %s analysis failed: %s", name, exc)
                if name == "MiniMax":
                    self._minimax_cooldown_until = time.time() + 300.0

        logger.error("❌ All AI providers in failover chain exhausted.")
        if last_exc:
            raise last_exc
        return []
