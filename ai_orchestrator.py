import logging
import time
from typing import Any, Dict, List, Optional

from models import ScanConfig, MacroTargetData, AIVerdict, finalize_verdict
from jev_analyzer import JevAnalyzer
from minimax_analyzer import MiniMaxAnalyzer
from openrouter_analyzer import OpenRouterAnalyzer

logger = logging.getLogger("gitscan.orchestrator")


class AIOrchestrator:
    """
    Orchestrates AI analysis with multi-provider routing (TypeSafe: Jev, OpenRouter, MiniMax)
    and graceful failover. Enforces Zero-Trust deterministic verification on all provider outputs.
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

                # Phase 2.6 Task 2: ZERO-TRUST post-processing after every AI provider
                target_map = {t.ref_id: t for t in targets if t.ref_id}
                target_url_map = {t.repo_url: t for t in targets}
                finalized_results: List[AIVerdict] = []
                for verdict in results:
                    target_obj = target_map.get(verdict.ref_id) or target_url_map.get(verdict.target_url)
                    if target_obj:
                        finalized_results.append(finalize_verdict(target_obj, verdict))
                    else:
                        # Phase 3A Pre-Flight 3: Fail-closed on unmatched provider verdicts.
                        # Never return an unfinalized VERIFIED verdict.
                        logger.warning(
                            "⚠️ Unmatched AI verdict (ref_id=%s, target_url=%s) could not be mapped to any input target. "
                            "Failing closed: converting to safe SUSPECTED record.",
                            verdict.ref_id, verdict.target_url,
                        )
                        safe_verdict = verdict.model_copy()
                        safe_verdict.verification_status = "SUSPECTED"
                        safe_verdict.is_confirmed_paid = False
                        safe_verdict.requires_deep_review = True
                        safe_verdict.priority_score = "Review Required"
                        safe_verdict.funding_scale = "Unmatched Target"
                        safe_verdict.reasoning = (
                            f"[UNMATCHED TARGET] Provider verdict could not be matched to input targets. "
                            f"Failing closed to safe SUSPECTED. Original reasoning: {verdict.reasoning}"
                        )
                        finalized_results.append(safe_verdict)
                return finalized_results
            except Exception as exc:
                last_exc = exc
                logger.warning("⚠️ %s analysis failed: %s", name, exc)
                if name == "MiniMax":
                    self._minimax_cooldown_until = time.time() + 300.0

        logger.error("❌ All AI providers in failover chain exhausted.")
        if last_exc:
            raise last_exc
        return []

    # ── Phase 11: semantic ESCALATION (distinct from provider FAILOVER) ───────
    # FAILOVER  = provider A failed -> provider B (above, analyze_batch).
    # ESCALATION = JEV succeeded but stayed ambiguous -> one semantic LLM review.

    def analyze_semantic_issue(self, state_text: str, questions: dict) -> Optional[dict]:
        """Primary semantic classifier: JEV decisions on a compact issue packet.

        Returns the raw decisions payload, or None on provider failure (the
        deterministic result is then kept unchanged).
        """
        if not self.jev:
            return None
        try:
            return self.jev.analyze_semantic_state(state_text, questions)
        except Exception as exc:
            logger.warning("JEV semantic review unavailable: %s", exc)
            return None

    def escalate_semantic_issue(self, state_text: str, max_tokens: int = 700) -> Optional[str]:
        """ONE escalation LLM call on the explicit configured model (no rotation).

        Phase 11.1 §13–§15: runs ONLY when SEMANTIC_LLM_MODEL names a real model.
        An empty model skips escalation immediately (never the free fleet), and a
        pinned model never rotates on 429/402/404 — the scan continues closed.
        """
        if not self.openrouter:
            return None
        model = (self.config.semantic_llm_model or "").strip()
        if not model:
            return None
        sys_prompt = (
            "You are a strict semantic extractor. Read the SOURCES and answer with JSON only: "
            '{"real_monetary_offer":0-1,"applies_to_this_issue":0-1,"currently_active":0-1,'
            '"externally_claimable":0-1,"already_claimed_or_assigned":0-1,'
            '"third_party_or_quoted_context":0-1,"continuation_of_original_bounty":0-1,'
            '"supporting_source_ids":["<source id>"],"short_reason":"...","confidence":0-1}. '
            "Every number is a probability between 0 and 1. Cite only SOURCE ids that appear in "
            "the input text. Never invent money, actors, timestamps or URLs. "
            "If the text does not state a real monetary offer, use 0."
        )
        try:
            return self.openrouter.call_with_prompt(
                sys_prompt, state_text, "semantic-issue", model=model, max_tokens=max_tokens,
                allow_model_rotation=False)
        except Exception as exc:
            logger.warning("LLM semantic escalation unavailable: %s", exc)
            return None
