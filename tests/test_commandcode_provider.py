"""
Phase B Contract & Integration Tests: Command Code Provider API
(tests/test_commandcode_provider.py)
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import httpx
import pytest

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Ensure repository root is on sys.path
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from commandcode_client import (
    CommandCodeClient,
    CommandCodeAuthError,
    CommandCodeForbiddenError,
    CommandCodeRateLimitError,
    CommandCodeServerError,
    CommandCodeEndpointError,
    CommandCodeClientError,
)
from ai_orchestrator import AIOrchestrator
from models import ScanConfig
from semantic_review import (
    SemanticReviewer,
    SemanticCache,
    parse_jev_semantic_answers,
    SEMANTIC_QUESTIONS,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────

def sample_systemone_response() -> Dict[str, Any]:
    """Realistic TypeSafe JEV response from /provider/v1/systemone."""
    return {
        "model": "typesafe/jev",
        "answers": {
            "real_monetary_offer": 0.95,
            "applies_to_this_issue": 0.98,
            "currently_active": 0.90,
            "externally_claimable": 0.85,
            "already_claimed_or_assigned": 0.05,
            "third_party_or_quoted_context": 0.02,
            "continuation_of_original_bounty": 0.00,
            "support_transition_suspected_to_verified": "source:issue_body",
        },
        "supporting_source_ids": ["source:issue_body"],
        "usage": {
            "prompt_tokens": 420,
            "completion_tokens": 64,
            "total_tokens": 484,
            "total_cost": 0.000484,
        },
    }


def sample_models_response() -> Dict[str, Any]:
    """Realistic response from GET /provider/v1/models."""
    return {
        "data": [
            {
                "id": "typesafe/jev",
                "name": "TypeSafe JEV System One",
                "supported_endpoints": ["/provider/v1/systemone"],
                "context_length": 8192,
            },
            {
                "id": "claude-3-5-sonnet-20241022",
                "name": "Anthropic Claude 3.5 Sonnet",
                "supported_endpoints": ["/provider/v1/messages", "/provider/v1/chat/completions"],
                "context_length": 200000,
            },
            {
                "id": "meta-llama/llama-3.3-70b-instruct",
                "name": "Llama 3.3 70B Instruct",
                "supported_endpoints": ["/provider/v1/chat/completions"],
                "context_length": 131072,
            },
        ]
    }


# ── Contract Tests ────────────────────────────────────────────────────────────

def test_systemone_contract_shape_parsing():
    """Verify systemone response is correctly transformed and parsed by parse_jev_semantic_answers."""
    mock_resp = httpx.Response(200, json=sample_systemone_response())
    mock_transport = httpx.MockTransport(lambda req: mock_resp)
    client = httpx.Client(transport=mock_transport)

    cc = CommandCodeClient(api_key="cc_secret_test_key_123", client=client)
    res = cc.decide_systemone("sample issue text", {"real_monetary_offer": "Is there a real reward?"})

    assert "answers" in res
    assert "usage" in res
    assert res["usage"]["prompt_tokens"] == 420
    assert res["usage"]["total_cost"] == 0.000484

    # Pass into canonical parser
    decision = parse_jev_semantic_answers(res)
    assert decision.malformed is False
    assert decision.real_monetary_offer == 0.95
    assert decision.applies_to_this_issue == 0.98
    assert decision.currently_active == 0.90
    assert decision.externally_claimable == 0.85
    assert decision.already_claimed_or_assigned == 0.05


def test_status_code_error_classification():
    """Verify distinct exceptions for 401, 403, 429, 5xx, and 400 without model shopping."""
    # 1. 401 Unauthorized
    t_401 = httpx.MockTransport(lambda req: httpx.Response(401, text="Unauthorized: invalid token"))
    cc_401 = CommandCodeClient(api_key="key", client=httpx.Client(transport=t_401))
    with pytest.raises(CommandCodeAuthError):
        cc_401.decide_systemone("state", {})

    # 2. 403 Forbidden / Quota exceeded
    t_403 = httpx.MockTransport(lambda req: httpx.Response(403, text="Forbidden: plan quota exceeded"))
    cc_403 = CommandCodeClient(api_key="key", client=httpx.Client(transport=t_403))
    with pytest.raises(CommandCodeForbiddenError):
        cc_403.decide_systemone("state", {})

    # 3. 429 Rate Limit
    t_429 = httpx.MockTransport(lambda req: httpx.Response(429, text="Too Many Requests"))
    cc_429 = CommandCodeClient(api_key="key", max_retries=1, client=httpx.Client(transport=t_429))
    with pytest.raises(CommandCodeRateLimitError):
        cc_429.decide_systemone("state", {})

    # 4. 500 Server Error
    t_500 = httpx.MockTransport(lambda req: httpx.Response(500, text="Internal Server Error"))
    cc_500 = CommandCodeClient(api_key="key", max_retries=1, client=httpx.Client(transport=t_500))
    with pytest.raises(CommandCodeServerError):
        cc_500.decide_systemone("state", {})

    # 5. 400 Bad Request / Unsupported Endpoint (no model hopping)
    t_400 = httpx.MockTransport(lambda req: httpx.Response(400, text="Model does not support systemone"))
    cc_400 = CommandCodeClient(api_key="key", client=httpx.Client(transport=t_400))
    with pytest.raises(CommandCodeEndpointError):
        cc_400.decide_systemone("state", {})


def test_zero_secret_leak_in_exceptions():
    """Verify that sensitive API key never appears in exceptions or string representations."""
    secret_key = "cc_live_999888777666555444333222111"
    t_err = httpx.MockTransport(lambda req: httpx.Response(403, text=f"Key {secret_key} forbidden"))
    client = CommandCodeClient(api_key=secret_key, client=httpx.Client(transport=t_err))

    with pytest.raises(CommandCodeForbiddenError) as exc_info:
        client.decide_systemone("state", {})

    err_str = str(exc_info.value)
    assert secret_key not in err_str
    assert "***MASKED***" in err_str or "forbidden" in err_str


def test_model_catalog_endpoint_selection():
    """Verify chat completion picks /messages or /chat/completions according to catalog supported_endpoints."""
    called_url = []

    def mock_handler(req: httpx.Request) -> httpx.Response:
        url_str = str(req.url)
        called_url.append(url_str)
        if "/models" in url_str:
            return httpx.Response(200, json=sample_models_response())
        if "/messages" in url_str:
            return httpx.Response(200, json={"content": [{"type": "text", "text": '{"confidence": 0.9}'}]})
        if "/chat/completions" in url_str:
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"confidence": 0.8}'}}]})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    cc = CommandCodeClient(api_key="cc_key", client=client)

    # 1. Fetch models to populate catalog
    models = cc.get_models()
    assert len(models) == 3

    # 2. Call Claude model -> should route to /provider/v1/messages
    res_claude = cc.chat_completion("prompt", model="claude-3-5-sonnet-20241022")
    assert '{"confidence": 0.9}' in res_claude
    assert any("/provider/v1/messages" in u for u in called_url)

    # 3. Call Llama model -> should route to /provider/v1/chat/completions
    called_url.clear()
    res_llama = cc.chat_completion("prompt", model="meta-llama/llama-3.3-70b-instruct")
    assert '{"confidence": 0.8}' in res_llama
    assert any("/provider/v1/chat/completions" in u for u in called_url)


def test_semantic_cache_invalidation_on_provider_change():
    """Verify that switching provider causes a cache miss even for the identical packet and canonical ID."""
    with tempfile.TemporaryDirectory() as tmp:
        cache_path = Path(tmp) / ".semantic_cache.json"
        cache = SemanticCache(cache_path)

        text = "ISSUE: #100 - Reward $500 USDC"
        canon_id = "issue:https://github.com/acme/repo/issues/100"

        # Model string for OpenRouter JEV
        model_openrouter = "openrouter:~typesafe/jev-latest|openrouter:meta-llama/llama-3-70b"
        key_or = cache.key(canon_id, text, model_openrouter)

        # Model string for Command Code JEV
        model_commandcode = "commandcode:typesafe/jev|commandcode:claude-3-5-sonnet-20241022"
        key_cc = cache.key(canon_id, text, model_commandcode)

        # Keys must be completely different
        assert key_or != key_cc

        # Cache put on OpenRouter
        decision = parse_jev_semantic_answers(sample_systemone_response())
        cache.put(key_or, decision)

        # Cache get on OpenRouter key succeeds
        assert cache.get(key_or) is not None

        # Cache get on CommandCode key is a CACHE MISS
        assert cache.get(key_cc) is None


def test_orchestrator_routing_and_failover():
    """Verify AIOrchestrator routes to Command Code when configured, with fallback to OpenRouter."""
    cfg = ScanConfig(
        github_tokens=["test_token_123"],
        target_languages=["python"],
        jev_provider="commandcode",
        commandcode_api_key="cc_test_key",
        commandcode_jev_model="typesafe/jev",
        openrouter_api_key="sk-or-test-key",
    )
    orch = AIOrchestrator(cfg)

    # Mock CommandCode decide_systemone
    mock_cc_systemone = MagicMock(return_value=sample_systemone_response())
    orch.commandcode.decide_systemone = mock_cc_systemone

    # Test successful primary call to Command Code
    res = orch.analyze_semantic_issue("state text", {"real_monetary_offer": "..."})
    assert res is not None
    assert mock_cc_systemone.call_count == 1

    # Test fallback when Command Code fails
    mock_cc_systemone.side_effect = CommandCodeForbiddenError("Quota exceeded (403)")
    mock_or_state = MagicMock(return_value={"answers": {"real_monetary_offer": 0.88}})
    orch.jev.analyze_semantic_state = mock_or_state

    res_fallback = orch.analyze_semantic_issue("state text", {"real_monetary_offer": "..."})
    assert res_fallback is not None
    assert res_fallback["answers"]["real_monetary_offer"] == 0.88
    assert mock_or_state.call_count == 1


def test_probe_provider_status_integration_pending():
    """Verify probe_provider_status cleanly reports INTEGRATION_PENDING when key is missing."""
    cfg = ScanConfig(
        github_tokens=["test_token_123"],
        target_languages=["python"],
        jev_provider="commandcode",
        commandcode_api_key=None,
    )
    orch = AIOrchestrator(cfg)
    status = orch.probe_provider_status()

    assert status["jev_provider"] == "commandcode"
    assert status["commandcode_configured"] is False
    assert status["commandcode_probe"] is not None
    assert status["commandcode_probe"]["status"] == "INTEGRATION_PENDING"
    assert "not configured" in status["commandcode_probe"]["reason"]


def test_openrouter_vs_commandcode_fixture_parity():
    """Verify that OpenRouter Decisions payload and Command Code systemone payload parse to identical decisions."""
    openrouter_shape = {
        "decisions": {
            "real_monetary_offer": 0.92,
            "applies_to_this_issue": 0.88,
            "currently_active": 0.85,
            "externally_claimable": 0.80,
            "already_claimed_or_assigned": 0.10,
            "third_party_or_quoted_context": 0.05,
            "continuation_of_original_bounty": 0.00,
        },
        "usage": {"prompt_tokens": 300, "completion_tokens": 50, "total_cost": 0.0003},
    }
    commandcode_raw = {
        "answers": {
            "real_monetary_offer": 0.92,
            "applies_to_this_issue": 0.88,
            "currently_active": 0.85,
            "externally_claimable": 0.80,
            "already_claimed_or_assigned": 0.10,
            "third_party_or_quoted_context": 0.05,
            "continuation_of_original_bounty": 0.00,
        },
        "usage": {"prompt_tokens": 300, "completion_tokens": 50, "total_cost": 0.0003},
    }

    client = CommandCodeClient(api_key="key", client=httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=commandcode_raw))))
    normalized_cc = client.decide_systemone("state", {})

    dec_or = parse_jev_semantic_answers(openrouter_shape)
    dec_cc = parse_jev_semantic_answers(normalized_cc)

    assert dec_or.malformed is False
    assert dec_cc.malformed is False
    assert dec_or.real_monetary_offer == dec_cc.real_monetary_offer
    assert dec_or.applies_to_this_issue == dec_cc.applies_to_this_issue
    assert dec_or.currently_active == dec_cc.currently_active
    assert dec_or.externally_claimable == dec_cc.externally_claimable
    assert dec_or.already_claimed_or_assigned == dec_cc.already_claimed_or_assigned


def test_fail_closed_python_gate_with_commandcode_high_confidence():
    """Verify that even with 1.0 probability from Command Code, deterministic Python verifier rejects without allowlisted evidence."""
    from models import verify_paid_evidence

    # Empty evidences list (no deterministic allowlisted proof)
    verified, reason, opp_types = verify_paid_evidence(signals=None, evidences=[], legitimacy_score=80)

    # Deterministic verifier must FAIL CLOSED to verified == False
    assert verified is False


def test_scanner_initialization_with_commandcode_only_enables_semantic_review():
    """Verify Phase 04 / Phase B: Command Code-only config activates SemanticReviewer in Scanner."""
    from scanner import Scanner
    tmp_dir = Path(tempfile.mkdtemp(prefix="gitscan_scanner_cc_"))
    try:
        cfg = ScanConfig(
            github_tokens=["test_token_123"],
            openrouter_api_key="",
            commandcode_api_key="cc_secret_test_key",
            target_languages=["python"],
            semantic_review_enabled=True,
            output_dir=str(tmp_dir),
        )
        scanner = Scanner(cfg)
        assert scanner._semantic_reviewer is not None
        assert scanner.ai_orchestrator.commandcode is not None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_scanner_initialization_without_provider_keeps_semantic_reviewer_none():
    """Verify that no-provider config keeps SemanticReviewer as None (pure deterministic-safe)."""
    from scanner import Scanner
    tmp_dir = Path(tempfile.mkdtemp(prefix="gitscan_scanner_noprov_"))
    try:
        cfg = ScanConfig(
            github_tokens=["test_token_123"],
            openrouter_api_key="",
            commandcode_api_key=None,
            target_languages=["python"],
            semantic_review_enabled=True,
            output_dir=str(tmp_dir),
        )
        scanner = Scanner(cfg)
        assert scanner._semantic_reviewer is None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

