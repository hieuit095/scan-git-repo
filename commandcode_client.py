"""
Command Code Provider API Client
(Phase B — Roadmap to Paid Opportunity Radar)

Provides:
  - Lightweight httpx transport for Command Code Provider API.
  - POST /provider/v1/systemone for TypeSafe JEV decisions.
  - POST /provider/v1/chat/completions and POST /provider/v1/messages for LLM escalation.
  - GET /provider/v1/models for supported endpoints and model catalog.
  - Strict error classification (401, 403, 429, 5xx, 400).
  - Exponential backoff for transient errors without model shopping.
  - Zero-secret safety (API keys never printed in logs or exceptions).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger("gitscan.commandcode")


# ── Exceptions ────────────────────────────────────────────────────────────────

class CommandCodeClientError(Exception):
    """Base exception for Command Code Provider API errors."""
    pass


class CommandCodeAuthError(CommandCodeClientError):
    """HTTP 401: Invalid API key or unauthorized."""
    pass


class CommandCodeForbiddenError(CommandCodeClientError):
    """HTTP 403: Plan quota exceeded or model access forbidden."""
    pass


class CommandCodeRateLimitError(CommandCodeClientError):
    """HTTP 429: Rate limit exceeded."""
    pass


class CommandCodeServerError(CommandCodeClientError):
    """HTTP 5xx: Command Code server error."""
    pass


class CommandCodeEndpointError(CommandCodeClientError):
    """HTTP 400: Malformed request or endpoint unsupported for model."""
    pass


# ── Model Catalog ─────────────────────────────────────────────────────────────

@dataclass
class CommandCodeModel:
    id: str
    supported_endpoints: List[str] = field(default_factory=list)
    name: Optional[str] = None
    context_length: Optional[int] = None


# ── Transport Client ──────────────────────────────────────────────────────────

class CommandCodeClient:
    """Client for Command Code Provider API."""

    DEFAULT_BASE_URL = "https://api.commandcode.ai"

    def __init__(
        self,
        api_key: str,
        base_url: Optional[str] = None,
        timeout: float = 30.0,
        max_retries: int = 3,
        client: Optional[httpx.Client] = None,
    ) -> None:
        raw_key = (api_key or "").strip()
        if not raw_key:
            raise CommandCodeAuthError("COMMANDCODE_API_KEY must not be empty")
        self._api_key = raw_key
        self.base_url = (base_url or self.DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries

        self._client = client or httpx.Client(
            base_url=self.base_url,
            timeout=self.timeout,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "User-Agent": "BountyRadar/5.0 (CommandCode Provider)",
            },
        )
        self._model_catalog: Dict[str, CommandCodeModel] = {}
        self._catalog_fetched = False

    def _url(self, path: str) -> str:
        """Resolve full URL using configured base_url."""
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return f"{self.base_url}/{path.lstrip('/')}"

    def _sanitize_error_msg(self, msg: str) -> str:
        """Strip any instance of API key from error messages."""
        if self._api_key and self._api_key in msg:
            return msg.replace(self._api_key, "***MASKED***")
        return msg

    def get_models(self) -> List[Dict[str, Any]]:
        """Fetch model catalog from GET /provider/v1/models."""
        try:
            resp = self._client.get(self._url("/provider/v1/models"))
            if resp.status_code == 401:
                raise CommandCodeAuthError("Command Code auth failed (401)")
            if resp.status_code == 403:
                raise CommandCodeForbiddenError("Command Code forbidden (403)")
            if resp.status_code != 200:
                raise CommandCodeClientError(f"Failed to fetch models ({resp.status_code}): {resp.text[:200]}")

            data = resp.json()
            raw_models = data.get("data") if isinstance(data, dict) and "data" in data else data
            if not isinstance(raw_models, list):
                raw_models = []

            self._model_catalog.clear()
            for m in raw_models:
                if isinstance(m, dict) and "id" in m:
                    m_id = m["id"]
                    endpoints = m.get("supported_endpoints", [])
                    if isinstance(endpoints, list):
                        self._model_catalog[m_id] = CommandCodeModel(
                            id=m_id,
                            supported_endpoints=endpoints,
                            name=m.get("name"),
                            context_length=m.get("context_length"),
                        )
            self._catalog_fetched = True
            return raw_models
        except CommandCodeClientError:
            raise
        except Exception as exc:
            msg = self._sanitize_error_msg(str(exc))
            raise CommandCodeClientError(f"Error fetching Command Code model catalog: {msg}") from exc

    def decide_systemone(
        self,
        state: str,
        questions: Dict[str, Any],
        model: str = "typesafe/jev",
    ) -> Dict[str, Any]:
        """
        Execute JEV System One decisions via POST /provider/v1/systemone.
        Returns payload in shape recognized by parse_jev_semantic_answers.
        """
        payload = {
            "model": model,
            "state": state,
            "questions": questions,
        }

        attempt = 1
        while attempt <= self.max_retries:
            try:
                resp = self._client.post(self._url("/provider/v1/systemone"), json=payload)
                status = resp.status_code

                if status == 200:
                    data = resp.json()
                    return self._normalize_systemone_response(data)

                if status == 401:
                    raise CommandCodeAuthError("Command Code authorization failed (401)")
                if status == 403:
                    raise CommandCodeForbiddenError(
                        f"Command Code quota/model access forbidden (403): {self._sanitize_error_msg(resp.text[:200])}"
                    )
                if status == 400:
                    raise CommandCodeEndpointError(
                        f"Command Code endpoint or model error (400): {self._sanitize_error_msg(resp.text[:200])}"
                    )

                if status == 429 or status in (500, 502, 503, 504):
                    if attempt >= self.max_retries:
                        if status == 429:
                            raise CommandCodeRateLimitError("Command Code rate limited (429) after retries")
                        raise CommandCodeServerError(f"Command Code server error ({status}) after retries")
                    backoff = 0.5 * (2 ** (attempt - 1))
                    logger.warning("Command Code transient error (%d). Retrying in %.1fs...", status, backoff)
                    time.sleep(backoff)
                    attempt += 1
                    continue

                raise CommandCodeClientError(
                    f"Command Code systemone returned HTTP {status}: {self._sanitize_error_msg(resp.text[:200])}"
                )

            except httpx.TimeoutException as exc:
                if attempt >= self.max_retries:
                    raise CommandCodeClientError(f"Command Code systemone request timed out after {attempt} attempts") from exc
                backoff = 0.5 * (2 ** (attempt - 1))
                logger.warning("Command Code systemone timeout. Retrying in %.1fs...", backoff)
                time.sleep(backoff)
                attempt += 1
            except CommandCodeClientError:
                raise
            except Exception as exc:
                msg = self._sanitize_error_msg(str(exc))
                raise CommandCodeClientError(f"Command Code unexpected error: {msg}") from exc

        raise CommandCodeClientError("Command Code max retries exhausted")

    def _normalize_systemone_response(self, data: Any) -> Dict[str, Any]:
        """
        Normalize systemone response to match shape expected by parse_jev_semantic_answers.
        Preserves probabilities, answers, supporting citations, and usage tokens/cost.
        """
        if not isinstance(data, dict):
            return {"answers": {}, "usage": {}}

        # Answers extraction
        answers = data.get("answers")
        if not isinstance(answers, dict):
            answers = data.get("decisions")
        if not isinstance(answers, dict):
            answers = data

        usage = data.get("usage")
        if not isinstance(usage, dict):
            usage = {}

        return {
            "answers": answers,
            "usage": usage,
            "supporting_source_ids": data.get("supporting_source_ids", []),
            "model": data.get("model", "typesafe/jev"),
        }

    def chat_completion(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        model: Optional[str] = None,
        max_tokens: int = 700,
    ) -> str:
        """
        Execute chat completion for semantic escalation.
        Selects /provider/v1/messages or /provider/v1/chat/completions based on model catalog.
        """
        target_model = (model or "").strip()
        if not target_model:
            raise CommandCodeEndpointError("Chat model must be specified for Command Code escalation")

        # Check endpoint preference from catalog if available
        preferred_endpoint = "/provider/v1/chat/completions"
        if target_model in self._model_catalog:
            m_info = self._model_catalog[target_model]
            if "/provider/v1/messages" in m_info.supported_endpoints:
                preferred_endpoint = "/provider/v1/messages"
        elif "claude" in target_model.lower():
            preferred_endpoint = "/provider/v1/messages"

        if preferred_endpoint == "/provider/v1/messages":
            payload: Dict[str, Any] = {
                "model": target_model,
                "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}],
            }
            if system_prompt:
                payload["system"] = system_prompt
        else:
            messages: List[Dict[str, str]] = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({"role": "user", "content": prompt})
            payload = {
                "model": target_model,
                "max_tokens": max_tokens,
                "messages": messages,
            }

        attempt = 1
        while attempt <= self.max_retries:
            try:
                resp = self._client.post(self._url(preferred_endpoint), json=payload)
                status = resp.status_code

                if status == 200:
                    data = resp.json()
                    # Parse messages or chat completion response
                    if "content" in data:
                        # Anthropic format: content can be string or list of blocks
                        c = data["content"]
                        if isinstance(c, list):
                            text_blocks = [b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"]
                            return "".join(text_blocks)
                        if isinstance(c, str):
                            return c
                    if "choices" in data and isinstance(data["choices"], list) and len(data["choices"]) > 0:
                        choice = data["choices"][0]
                        if isinstance(choice, dict):
                            msg = choice.get("message", {})
                            return msg.get("content", "") or ""
                    return resp.text

                if status == 401:
                    raise CommandCodeAuthError("Command Code auth failed (401)")
                if status == 403:
                    raise CommandCodeForbiddenError(
                        f"Command Code model forbidden (403): {self._sanitize_error_msg(resp.text[:200])}"
                    )
                if status == 400:
                    raise CommandCodeEndpointError(
                        f"Command Code bad request or unsupported endpoint (400): {self._sanitize_error_msg(resp.text[:200])}"
                    )

                if status == 429 or status in (500, 502, 503, 504):
                    if attempt >= self.max_retries:
                        if status == 429:
                            raise CommandCodeRateLimitError("Command Code rate limited (429) after retries")
                        raise CommandCodeServerError(f"Command Code server error ({status}) after retries")
                    backoff = 0.5 * (2 ** (attempt - 1))
                    logger.warning("Command Code chat transient error (%d). Retrying in %.1fs...", status, backoff)
                    time.sleep(backoff)
                    attempt += 1
                    continue

                raise CommandCodeClientError(
                    f"Command Code chat returned HTTP {status}: {self._sanitize_error_msg(resp.text[:200])}"
                )

            except httpx.TimeoutException as exc:
                if attempt >= self.max_retries:
                    raise CommandCodeClientError(f"Command Code chat timed out after {attempt} attempts") from exc
                backoff = 0.5 * (2 ** (attempt - 1))
                time.sleep(backoff)
                attempt += 1
            except CommandCodeClientError:
                raise
            except Exception as exc:
                msg = self._sanitize_error_msg(str(exc))
                raise CommandCodeClientError(f"Command Code chat error: {msg}") from exc

        raise CommandCodeClientError("Command Code chat max retries exhausted")

    def probe_status(self) -> Dict[str, Any]:
        """
        Probe live capability and plan permissions.
        Returns structured probe report without leaking sensitive secrets.
        """
        report: Dict[str, Any] = {
            "api_key_configured": bool(self._api_key),
            "base_url": self.base_url,
            "catalog_accessible": False,
            "models_count": 0,
            "has_jev": False,
            "status": "UNKNOWN",
            "reason": "",
        }
        try:
            models = self.get_models()
            report["catalog_accessible"] = True
            report["models_count"] = len(models)
            report["has_jev"] = any("jev" in m.get("id", "").lower() for m in models if isinstance(m, dict))
            report["status"] = "LIVE_READY"
        except CommandCodeAuthError:
            report["status"] = "AUTH_FAILED"
            report["reason"] = "Invalid API key (HTTP 401)"
        except CommandCodeForbiddenError:
            report["status"] = "FORBIDDEN"
            report["reason"] = "Key forbidden or plan quota exceeded (HTTP 403)"
        except Exception as exc:
            report["status"] = "PROBE_FAILED"
            report["reason"] = self._sanitize_error_msg(str(exc))
        return report
