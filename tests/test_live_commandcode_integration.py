"""
Live Integration Contract Test: Command Code Provider API
Tests live connectivity, TypeSafe JEV SystemOne, and Space Bunny Alpha LLM escalation.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from dotenv import load_dotenv
import pytest

# Ensure repository root is on sys.path
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

load_dotenv(_REPO_ROOT / ".env", override=True)

from commandcode_client import CommandCodeClient
from models import ScanConfig
from ai_orchestrator import AIOrchestrator
from semantic_review import (
    SEMANTIC_QUESTIONS,
    parse_jev_semantic_answers,
    parse_llm_semantic_json,
)
from scanner import Scanner


@pytest.fixture(scope="module")
def live_commandcode_key() -> str:
    key = os.getenv("COMMANDCODE_API_KEY", "").strip()
    if not key or key.startswith("mock_"):
        pytest.skip("Live COMMANDCODE_API_KEY not provided")
    return key


def test_live_commandcode_probe(live_commandcode_key: str):
    """Verify live Command Code API catalog access."""
    client = CommandCodeClient(api_key=live_commandcode_key)
    probe = client.probe_status()
    assert probe["status"] == "LIVE_READY", f"Probe failed: {probe}"
    assert probe["catalog_accessible"] is True
    assert probe["models_count"] > 0


def test_live_commandcode_jev_systemone(live_commandcode_key: str):
    """Verify live TypeSafe JEV SystemOne decisions call."""
    client = CommandCodeClient(api_key=live_commandcode_key)
    state = (
        "Issue #100: Memory leak in auth session handler.\n"
        "Maintainer: We are offering a $500 bounty for anyone who submits a clean PR fixing this."
    )
    res = client.decide_systemone(state=state, questions=SEMANTIC_QUESTIONS, model="typesafe/jev")
    assert isinstance(res, dict)
    assert "answers" in res
    decision = parse_jev_semantic_answers(res)
    assert decision.malformed is False
    assert decision.source == "jev"
    assert decision.real_monetary_offer is not None
    assert decision.applies_to_this_issue is not None


def test_live_commandcode_space_bunny_alpha(live_commandcode_key: str):
    """Verify live Space Bunny Alpha chat completion escalation."""
    client = CommandCodeClient(api_key=live_commandcode_key)
    sys_prompt = (
        "You are a strict semantic extractor. Read the SOURCES and answer with JSON only: "
        '{"real_monetary_offer":0-1,"applies_to_this_issue":0-1,"currently_active":0-1,'
        '"externally_claimable":0-1,"already_claimed_or_assigned":0-1,'
        '"third_party_or_quoted_context":0-1,"continuation_of_original_bounty":0-1,'
        '"supporting_source_ids":["#100"],"short_reason":"...","confidence":0-1}.'
    )
    raw_response = client.chat_completion(
        prompt="Issue #100 body: We offer a $300 bounty for solving this issue.",
        system_prompt=sys_prompt,
        model="stealth/space-bunny-alpha",
        max_tokens=300,
    )
    assert raw_response and len(raw_response.strip()) > 0
    decision = parse_llm_semantic_json(raw_response)
    assert decision.malformed is False
    assert decision.source == "llm"
    assert decision.real_monetary_offer is not None


def test_live_scanner_initialization():
    """Verify Scanner initializes with live Command Code provider enabled."""
    cfg = ScanConfig.from_env()
    assert cfg.jev_provider == "commandcode"
    assert cfg.commandcode_api_key is not None
    scanner = Scanner(cfg)
    assert scanner.ai_orchestrator is not None
    assert scanner.ai_orchestrator.commandcode is not None
    assert scanner._semantic_reviewer is not None
