import logging
import time
from typing import Any, Dict, List, Optional

from models import ScanConfig, MacroTargetData, AIVerdict, finalize_verdict
from jev_analyzer import JevAnalyzer
from minimax_analyzer import MiniMaxAnalyzer
from openrouter_analyzer import OpenRouterAnalyzer
from commandcode_client import CommandCodeClient

logger = logging.getLogger("gitscan.orchestrator")


class AIOrchestrator:
    """
    Orchestrates AI analysis with multi-provider routing (Command Code, TypeSafe: Jev, OpenRouter, MiniMax)
    and graceful failover. Enforces Zero-Trust deterministic verification on all provider outputs.
    """
    def __init__(self, config: ScanConfig):
        self.config = config
        self._minimax_cooldown_until: float = 0.0

        # Initialize analyzers based on availability
        self.commandcode: Optional[CommandCodeClient] = None
        if config.commandcode_api_key:
            try:
                self.commandcode = CommandCodeClient(
                    api_key=config.commandcode_api_key,
                    base_url=config.commandcode_base_url,
                )
            except Exception as e:
                logger.warning("Failed to initialize CommandCodeClient: %s", e)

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
        is_cmdc_jev = (getattr(self.config, "jev_provider", "") or "").lower().strip() == "commandcode" and self.commandcode

        if preferred in ("jev", "commandcode"):
            if is_cmdc_jev: chain.append(("CommandCode:Jev", self._analyze_batch_commandcode))
            if self.jev: chain.append(("TypeSafe:Jev", self.jev.analyze_batch))
            if self.openrouter: chain.append(("OpenRouter", self.openrouter.analyze_batch))
            if self.minimax and now >= self._minimax_cooldown_until: chain.append(("MiniMax", self.minimax.analyze_batch))
        elif preferred == "openrouter":
            if self.openrouter: chain.append(("OpenRouter", self.openrouter.analyze_batch))
            if is_cmdc_jev: chain.append(("CommandCode:Jev", self._analyze_batch_commandcode))
            if self.jev: chain.append(("TypeSafe:Jev", self.jev.analyze_batch))
            if self.minimax and now >= self._minimax_cooldown_until: chain.append(("MiniMax", self.minimax.analyze_batch))
        else: # minimax
            if self.minimax and now >= self._minimax_cooldown_until: chain.append(("MiniMax", self.minimax.analyze_batch))
            if is_cmdc_jev: chain.append(("CommandCode:Jev", self._analyze_batch_commandcode))
            if self.jev: chain.append(("TypeSafe:Jev", self.jev.analyze_batch))
            if self.openrouter: chain.append(("OpenRouter", self.openrouter.analyze_batch))

        if not chain:
            logger.critical("❌ No AI analyzer configured or available (check COMMANDCODE_API_KEY / OPENROUTER_API_KEY / MINIMAX_API_KEY).")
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

    def _analyze_batch_commandcode(self, targets: List[MacroTargetData]) -> List[AIVerdict]:
        """Call Command Code SystemOne (typesafe/jev) for batch repository analysis."""
        from jev_analyzer import (
            _build_target_state,
            _get_decision_questions,
            parse_jev_signals,
            evaluate_signals_to_verdict,
        )

        verdicts: List[AIVerdict] = []
        questions = _get_decision_questions()
        model = getattr(self.config, "commandcode_jev_model", "typesafe/jev") or "typesafe/jev"

        for target in targets:
            state_text = _build_target_state(target)
            try:
                data = self.commandcode.decide_systemone(state_text, questions, model=model)
                signals = parse_jev_signals(data)
                verdict = evaluate_signals_to_verdict(target, signals, state_text)
                verdicts.append(verdict)
            except Exception as exc:
                logger.error("CommandCode Jev evaluation failed for %s: %s", target.repo_url, exc)
                verdicts.append(AIVerdict(
                    ref_id=target.ref_id,
                    target_url=target.repo_url,
                    entry_type="repo",
                    verification_status="SUSPECTED",
                    language=target.language or "unknown",
                    funding_scale="unknown",
                    payout_platform="unknown",
                    evidence_url="",
                    legitimacy_score=1,
                    friendliness_score=5,
                    roi_summary="Error",
                    reasoning=f"CommandCode JEV error: {exc}",
                    priority_score="Standard Recon",
                    repo_summary=target.description or "",
                    opportunity_types=[],
                    evidences=[],
                    requires_deep_review=True,
                ))
        return verdicts

    # ── Phase 11: semantic ESCALATION (distinct from provider FAILOVER) ───────
    # FAILOVER  = provider A failed -> provider B (above, analyze_batch).
    # ESCALATION = JEV succeeded but stayed ambiguous -> one semantic LLM review.

    # ── Phase 11 & Phase B: semantic review (Command Code / OpenRouter / JEV) ─
    def analyze_semantic_issue(self, state_text: str, questions: dict) -> Optional[dict]:
        """Primary semantic classifier: JEV decisions on a compact issue packet.

        Routes according to config.jev_provider:
          - 'commandcode': calls CommandCode Provider API (/provider/v1/systemone)
            with automatic fallback to OpenRouter JEV if available.
          - 'openrouter' (default): calls OpenRouter Decisions API with fallback.

        Returns the raw decisions payload, or None on provider failure (the
        deterministic result is then kept unchanged).
        """
        preferred = (self.config.jev_provider or "openrouter").lower().strip()

        chain = []
        if preferred == "commandcode":
            if self.commandcode:
                chain.append((
                    "CommandCode:Jev",
                    lambda: self.commandcode.decide_systemone(
                        state_text, questions, model=self.config.commandcode_jev_model
                    ),
                ))
            if self.jev:
                chain.append(("OpenRouter:Jev", lambda: self.jev.analyze_semantic_state(state_text, questions)))
        else:
            if self.jev:
                chain.append(("OpenRouter:Jev", lambda: self.jev.analyze_semantic_state(state_text, questions)))
            if self.commandcode:
                chain.append((
                    "CommandCode:Jev",
                    lambda: self.commandcode.decide_systemone(
                        state_text, questions, model=self.config.commandcode_jev_model
                    ),
                ))

        for name, fn in chain:
            try:
                res = fn()
                if res is not None:
                    return res
            except Exception as exc:
                logger.warning("JEV semantic review via %s unavailable: %s", name, exc)

        return None

    def escalate_semantic_issue(self, state_text: str, max_tokens: int = 700) -> Optional[str]:
        """ONE escalation LLM call on the explicit configured model (no rotation).

        Routes according to config.semantic_llm_provider:
          - 'commandcode': calls CommandCode Provider API (/provider/v1/chat/completions or /messages)
            with fallback to OpenRouter if configured.
          - 'openrouter' (default): calls OpenRouter with fallback to CommandCode if configured.
        """
        preferred = (self.config.semantic_llm_provider or "openrouter").lower().strip()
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

        chain = []
        if preferred == "commandcode":
            if self.commandcode and self.config.commandcode_chat_model:
                chain.append((
                    "CommandCode:Chat",
                    lambda: self.commandcode.chat_completion(
                        state_text, system_prompt=sys_prompt,
                        model=self.config.commandcode_chat_model, max_tokens=max_tokens,
                    ),
                ))
            if self.openrouter and self.config.semantic_llm_model:
                chain.append((
                    "OpenRouter:Chat",
                    lambda: self.openrouter.call_with_prompt(
                        sys_prompt, state_text, "semantic-issue",
                        model=self.config.semantic_llm_model, max_tokens=max_tokens,
                        allow_model_rotation=False,
                    ),
                ))
        else:
            if self.openrouter and self.config.semantic_llm_model:
                chain.append((
                    "OpenRouter:Chat",
                    lambda: self.openrouter.call_with_prompt(
                        sys_prompt, state_text, "semantic-issue",
                        model=self.config.semantic_llm_model, max_tokens=max_tokens,
                        allow_model_rotation=False,
                    ),
                ))
            if self.commandcode and self.config.commandcode_chat_model:
                chain.append((
                    "CommandCode:Chat",
                    lambda: self.commandcode.chat_completion(
                        state_text, system_prompt=sys_prompt,
                        model=self.config.commandcode_chat_model, max_tokens=max_tokens,
                    ),
                ))

        for name, fn in chain:
            try:
                res = fn()
                if res is not None:
                    return res
            except Exception as exc:
                logger.warning("LLM semantic escalation via %s unavailable: %s", name, exc)

        return None

    def probe_provider_status(self) -> Dict[str, Any]:
        """Probe configured providers status without leaking keys."""
        status = {
            "jev_provider": self.config.jev_provider,
            "semantic_llm_provider": self.config.semantic_llm_provider,
            "openrouter_configured": bool(self.config.openrouter_api_key),
            "commandcode_configured": bool(self.config.commandcode_api_key),
            "commandcode_probe": None,
        }
        if self.commandcode:
            status["commandcode_probe"] = self.commandcode.probe_status()
        elif self.config.jev_provider == "commandcode" or self.config.semantic_llm_provider == "commandcode":
            status["commandcode_probe"] = {
                "status": "INTEGRATION_PENDING",
                "reason": "COMMANDCODE_API_KEY not configured in environment",
            }
        return status
