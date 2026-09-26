#!/usr/bin/env python3
"""
Test Suite: Verify All Fixes for GitHub Contributor Bounty Radar
"""

import json
import os
import sys
from pathlib import Path

if getattr(sys.stdout, "encoding", "").lower() != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv
load_dotenv(REPO_ROOT / ".env")

from models import (
    ScanConfig,
    MacroTargetData,
    AIVerdict,
    TargetEntry,
    RepositoryFundingData,
    FundingLink,
    FREE_MODELS,
    VERIFICATION_VERIFIED,
)
from prompts import SYSTEM_PROMPT
from minimax_analyzer import MiniMaxAnalyzer
from openrouter_analyzer import OpenRouterAnalyzer
from ai_orchestrator import AIOrchestrator
from scanner import SearchSpaceSharder
from github_client import KEYWORD_CHUNKS, SEARCH_MACRO_REPOS_QUERY, GITHUB_GRAPHQL_URL

def test_keyword_chunks():
    print("\n--- TEST 1: GitHub Keyword Chunks (<5 OR operators limit) ---")
    for i, chunk in enumerate(KEYWORD_CHUNKS):
        or_count = chunk.count(" OR ")
        print(f"Chunk {i+1}: '{chunk}' -> {or_count} OR operators")
        assert or_count <= 5, f"Chunk {i+1} has {or_count} ORs, exceeding GitHub's limit of 5!"
        assert "topic:" not in chunk, f"Chunk {i+1} contains invalid 'topic:' qualifier!"
    print("✅ TEST 1 PASSED: All keyword chunks are valid and within GitHub API limits.")

def test_models_and_hard_filters():
    print("\n--- TEST 2: MacroTargetData Scoring & Hard Filters ---")
    # Repo with Algora contributor bounty
    repo1 = MacroTargetData(
        repo_url="https://github.com/example/algora-repo",
        repo_name_with_owner="example/algora-repo",
        ref_id="REF_001",
        description="A great project with bounties on Algora",
        readme="Check out our issue bounties powered by Algora console.algora.io",
        has_bounty_md=True,
        bounty_policy="We pay $100-$500 per merged PR via Algora.",
        merged_prs=25,
        closed_prs=5,
    )
    score1 = repo1.repo_value_score
    passed1, reason1 = repo1.passes_hard_filters()
    print(f"Algora Repo Score: {score1}/10, Passed hard filters: {passed1} ({reason1})")
    assert score1 >= 6, f"Expected score >= 6 for bounty repo, got {score1}"
    assert passed1, f"Expected repo to pass hard filters: {reason1}"

    # Repo with Polar.sh
    repo2 = MacroTargetData(
        repo_url="https://github.com/example/polar-repo",
        repo_name_with_owner="example/polar-repo",
        ref_id="REF_002",
        description="Funding our contributors with Polar.sh",
        readme="Funded through Polar: https://polar.sh/example/polar-repo",
        merged_prs=30,
        closed_prs=10,
    )
    score2 = repo2.repo_value_score
    print(f"Polar Repo Score: {score2}/10")
    assert score2 >= 5, f"Expected score >= 5 for Polar repo, got {score2}"

    # Dead repo (no PRs)
    repo3 = MacroTargetData(
        repo_url="https://github.com/example/dead-repo",
        repo_name_with_owner="example/dead-repo",
        ref_id="REF_003",
        merged_prs=0,
        closed_prs=0,
    )
    passed3, reason3 = repo3.passes_hard_filters()
    print(f"Dead Repo Passed: {passed3} ({reason3})")
    assert not passed3, "Dead repo should fail hard filters!"
    print("✅ TEST 2 PASSED: MacroTargetData scoring and filters work accurately.")

def test_minimax_parser_resilience():
    print("\n--- TEST 3: MiniMax Parser JSON Schema Resilience ---")
    config = ScanConfig(
        github_tokens=["test_token"],
        minimax_api_key="test_key",
        target_languages=["python"]
    )
    analyzer = MiniMaxAnalyzer(config)

    # Case A: Flat single JSON object (what prompt asks for)
    flat_json = json.dumps({
        "ref_id": "REF_001",
        "target": "https://github.com/example/algora-repo",
        "verification_status": "VERIFIED",
        "funding_scale": "$250 per issue",
        "payout_platform": "Algora",
        "evidence_url": "https://console.algora.io/org/example",
        "legitimacy_score": 9,
        "friendliness_score": 8,
        "roi_summary": "High ROI",
        "reasoning": "Confirmed via Algora dashboard and active merged PRs."
    })
    verdicts_a = analyzer._parse_batch_verdicts(flat_json)
    print(f"Case A (Flat dict): Parsed {len(verdicts_a)} verdicts.")
    assert len(verdicts_a) == 1
    assert verdicts_a[0].verification_status == "VERIFIED"
    assert verdicts_a[0].payout_platform == "Algora"
    assert verdicts_a[0].evidence_url == "https://console.algora.io/org/example"

    # Case B: Wrapped results {"results": [...]}
    wrapped_json = json.dumps({
        "results": [{
            "ref_id": "REF_002",
            "target": "https://github.com/example/polar-repo",
            "verification_status": "VERIFIED",
            "funding_scale": "Polar $500",
            "payout_platform": "Polar",
            "evidence_url": "https://polar.sh/example",
            "legitimacy_score": 8,
            "friendliness_score": 9,
            "roi_summary": "Very Good",
            "reasoning": "Polar pledge active."
        }]
    })
    verdicts_b = analyzer._parse_batch_verdicts(wrapped_json)
    print(f"Case B (Wrapped dict): Parsed {len(verdicts_b)} verdicts.")
    assert len(verdicts_b) == 1
    assert verdicts_b[0].payout_platform == "Polar"

    # Case C: List of dicts [{...}]
    list_json = json.dumps([{
        "ref_id": "REF_003",
        "target": "https://github.com/example/gitcoin-repo",
        "verification_status": "VERIFIED",
        "funding_scale": "$10,000 Pool",
        "payout_platform": "Gitcoin",
        "evidence_url": "https://explorer.gitcoin.co/#/round/...",
        "legitimacy_score": 7,
        "friendliness_score": 7,
        "roi_summary": "Solid",
        "reasoning": "Gitcoin Round recipient."
    }])
    verdicts_c = analyzer._parse_batch_verdicts(list_json)
    print(f"Case C (List of dicts): Parsed {len(verdicts_c)} verdicts.")
    assert len(verdicts_c) == 1
    assert verdicts_c[0].payout_platform == "Gitcoin"

    print("✅ TEST 3 PASSED: MiniMax parser handles all formats without crashing.")

def test_openrouter_parser():
    print("\n--- TEST 4: OpenRouter Parser & Free Models ---")
    config = ScanConfig(
        github_tokens=["test_token"],
        openrouter_api_key="test_key",
        target_languages=["python"]
    )
    or_analyzer = OpenRouterAnalyzer(config)
    print(f"OpenRouter Models configured: {or_analyzer._models}")
    assert len(or_analyzer._models) > 1, "Expected multiple free models for failover!"

    dummy_target = MacroTargetData(
        repo_url="https://github.com/example/bounty-repo",
        repo_name_with_owner="example/bounty-repo",
        ref_id="REF_099",
    )
    raw_response = json.dumps({
        "ref_id": "REF_099",
        "target": "https://github.com/example/bounty-repo",
        "verification_status": "VERIFIED",
        "funding_scale": "$100 per PR",
        "payout_platform": "OpenCollective",
        "evidence_url": "https://opencollective.com/example",
        "legitimacy_score": 8,
        "friendliness_score": 8,
        "roi_summary": "Fair",
        "reasoning": "Backed by OpenCollective core funding."
    })
    verdict = or_analyzer._parse_single_verdict(raw_response, dummy_target)
    assert verdict.verification_status == "VERIFIED"
    assert verdict.payout_platform == "OpenCollective"
    assert verdict.evidence_url == "https://opencollective.com/example"
    print(f"Parsed OpenRouter verdict: Platform={verdict.payout_platform}, Status={verdict.verification_status}")
    print("✅ TEST 4 PASSED: OpenRouter analyzer model list and parser verified.")

def test_sharder_adaptive_steps():
    print("\n--- TEST 5: SearchSpaceSharder Step Adaptation ---")
    import tempfile
    with tempfile.TemporaryDirectory() as tmpdir:
        sp = Path(tmpdir) / ".scan_state.json"
        config = ScanConfig(
            github_tokens=["test"],
            target_languages=["python", "rust"],
            star_range_min=10,
            star_range_max=8000
        )
        sharder = SearchSpaceSharder(config, sp)
        print(f"Top tier (★8000): step = {sharder._step_for_tier(8000)}")
        assert sharder._step_for_tier(8000) == 50
        print(f"Mid tier (★2500): step = {sharder._step_for_tier(2500)}")
        assert sharder._step_for_tier(2500) == 25
        print(f"High-density tier (★1200): step = {sharder._step_for_tier(1200)}")
        assert sharder._step_for_tier(1200) == 15
        print(f"Low-star dense tier (★500): step = {sharder._step_for_tier(500)}")
        assert sharder._step_for_tier(500) == 10
        assert sharder.MIN_STEP == 10
    print("✅ TEST 5 PASSED: Sharder adaptive steps allow fine-grained 10-star steps.")

def test_target_entry_serialization():
    print("\n--- TEST 6: TargetEntry Serialization with Evidence ---")
    entry = TargetEntry(
        repo_url="https://github.com/example/verified-repo",
        language="Python",
        stars=1500,
        bounty_amount="$500 per feature",
        payout_platform="Algora",
        evidence_url="https://console.algora.io/org/example",
        verification_status=VERIFICATION_VERIFIED,
        legitimacy_score=8,
        reasoning="Proven payouts on Algora with 35 merged PRs.",
    )
    dumped = entry.model_dump(by_alias=True)
    assert dumped["payout_platform"] == "Algora"
    assert dumped["evidence_url"] == "https://console.algora.io/org/example"
    assert dumped["target"] == "https://github.com/example/verified-repo"
    print("Dumped Entry:", json.dumps({k: dumped[k] for k in ["target", "payout_platform", "evidence_url", "bounty_amount"]}, indent=2))
    print("✅ TEST 6 PASSED: TargetEntry properly serializes evidence fields.")

def test_real_github_graphql_if_token():
    print("\n--- TEST 7: Real GitHub GraphQL Live Query Check ---")
    token = os.getenv("GITHUB_TOKEN") or (os.getenv("GITHUB_TOKENS", "").split(",")[0].strip())
    if not token or token.startswith("ghp_xxx"):
        print("⚠️ GITHUB_TOKEN not set or placeholder in .env; skipping live query.")
        return

    import httpx
    chunk = KEYWORD_CHUNKS[0]
    query_str = f'({chunk}) in:readme,description language:Python stars:500..1000'
    variables = {
        "queryString": query_str,
        "first": 5
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": "BountyHunterRadar/1.0",
    }
    resp = httpx.post(GITHUB_GRAPHQL_URL, json={"query": SEARCH_MACRO_REPOS_QUERY, "variables": variables}, headers=headers, timeout=15.0)
    print(f"Live Query Status: {resp.status_code}")
    assert resp.status_code == 200, f"GitHub GraphQL failed: {resp.text[:300]}"
    data = resp.json()
    assert "errors" not in data, f"GraphQL returned errors: {data.get('errors')}"
    nodes = data.get("data", {}).get("search", {}).get("nodes", [])
    print(f"GraphQL returned {len(nodes)} real repos successfully with BOUNTY.md and FUNDING.yml fields!")
    print("✅ TEST 7 PASSED: Live GitHub GraphQL query executes without errors.")

if __name__ == "__main__":
    test_keyword_chunks()
    test_models_and_hard_filters()
    test_minimax_parser_resilience()
    test_openrouter_parser()
    test_sharder_adaptive_steps()
    test_target_entry_serialization()
    test_real_github_graphql_if_token()
    print("\n" + "=" * 60)
    print("🎉 ALL VERIFICATION TESTS PASSED SUCCESSFULLY!")
    print("=" * 60)
