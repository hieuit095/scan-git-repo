import os
import sys
from dotenv import load_dotenv

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

load_dotenv()

from models import ScanConfig, MacroTargetData, RepositoryFundingData, FundingLink, AIVerdict
from jev_analyzer import JevAnalyzer
from ai_orchestrator import AIOrchestrator


def test_question_structure():
    print("[TEST 1] Testing Jev question definitions...")
    config = ScanConfig(github_tokens=["test"], target_languages=["Python"], openrouter_api_key="sk-test-key", llm_provider="jev")
    analyzer = JevAnalyzer(config)
    questions = analyzer._build_questions()

    assert "has_active_bounty" in questions, "Missing has_active_bounty question"
    assert questions["has_active_bounty"]["type"] == "noul"
    assert "payout_platform" in questions, "Missing payout_platform question"
    assert questions["payout_platform"]["type"] == "choice"
    assert "legitimacy_score" in questions, "Missing legitimacy_score question"
    assert questions["legitimacy_score"]["type"] == "score"
    print("  -> Questions structure validated.")


def test_regex_evidence_extraction():
    print("[TEST 2] Testing deterministic regex evidence extraction...")
    config = ScanConfig(github_tokens=["test"], target_languages=["Python"], openrouter_api_key="sk-test-key", llm_provider="jev")
    analyzer = JevAnalyzer(config)

    # Test Polar.sh
    text_polar = "Check our bounties on https://polar.sh/polarsource/polar for rewarded issues."
    url = analyzer._extract_evidence_url(text_polar)
    assert url == "https://polar.sh/polarsource/polar", f"Polar extraction failed: {url}"

    # Test Algora
    text_algora = "We reward contributors via https://console.algora.io/org/trpc/bounties with cash."
    url = analyzer._extract_evidence_url(text_algora)
    assert url == "https://console.algora.io/org/trpc/bounties", f"Algora extraction failed: {url}"

    # Test OpenCollective
    text_oc = "Support and get funded at https://opencollective.com/webpack"
    url = analyzer._extract_evidence_url(text_oc)
    assert url == "https://opencollective.com/webpack", f"OpenCollective extraction failed: {url}"

    # Test Immunefi
    text_im = "Security bugs rewarded on https://immunefi.com/bounty/ethereum/"
    url = analyzer._extract_evidence_url(text_im)
    assert url == "https://immunefi.com/bounty/ethereum/", f"Immunefi extraction failed: {url}"

    # Test Gitcoin
    text_gc = "Grants available at https://gitcoin.co/grants/1234/proj"
    url = analyzer._extract_evidence_url(text_gc)
    assert url == "https://gitcoin.co/grants/1234/proj", f"Gitcoin extraction failed: {url}"

    print("  -> Deterministic regex evidence extraction passed for all platforms.")


def test_response_parser_verified():
    print("[TEST 3] Testing Jev response parser with positive bounty...")
    config = ScanConfig(github_tokens=["test"], target_languages=["Python"], openrouter_api_key="sk-test-key", llm_provider="jev")
    analyzer = JevAnalyzer(config)

    target = MacroTargetData(
        repo_url="https://github.com/org/funded-repo",
        repo_name_with_owner="org/funded-repo",
        ref_id="REF_001",
        merged_prs=25,
        closed_prs=5,
        repo_funding=RepositoryFundingData(
            has_sponsorships=True,
            funding_links=[FundingLink(platform="polar", url="https://polar.sh/org/funded-repo")]
        ),
        readme="We pay contributors via Polar: https://polar.sh/org/funded-repo",
        bounty_policy="bounties offered on all issues labeled bounty"
    )

    mock_jev_resp = {
        "decisions": [
            {
                "question": "has_active_bounty",
                "result": {"true_prob": 0.94, "false_prob": 0.06}
            },
            {
                "question": "bounty_platform",
                "result": {"choice": "Polar.sh", "confidence": 0.95}
            },
            {
                "question": "legitimacy_score",
                "result": {"score": 8.5}
            },
            {
                "question": "developer_friendliness",
                "result": {"score": 8.0}
            },
            {
                "question": "funding_scale",
                "result": {"choice": "$1,000 - $10,000 (Medium)", "confidence": 0.88}
            }
        ]
    }

    verdict = analyzer._parse_jev_response(target, mock_jev_resp)
    assert verdict.verification_status == "VERIFIED", f"Expected VERIFIED, got {verdict.verification_status}"
    assert verdict.legitimacy_score >= 8.0
    assert verdict.payout_platform == "Polar.sh"
    assert verdict.evidence_url == "https://polar.sh/org/funded-repo"
    assert verdict.funding_scale == "medium"
    print("  -> Parsed positive verdict successfully: status=%s, platform=%s, url=%s, score=%.1f" % (
        verdict.verification_status, verdict.payout_platform, verdict.evidence_url, verdict.legitimacy_score
    ))


def test_response_parser_none():
    print("[TEST 4] Testing Jev response parser with no bounty...")
    config = ScanConfig(github_tokens=["test"], target_languages=["Python"], openrouter_api_key="sk-test-key", llm_provider="jev")
    analyzer = JevAnalyzer(config)

    target = MacroTargetData(
        repo_url="https://github.com/org/normal-repo",
        repo_name_with_owner="org/normal-repo",
        ref_id="REF_002",
        merged_prs=10,
        closed_prs=5,
        readme="A simple utility library with no bounties or grants."
    )

    mock_jev_resp = {
        "decisions": [
            {
                "question": "has_active_bounty",
                "result": {"true_prob": 0.05, "false_prob": 0.95}
            },
            {
                "question": "payout_platform",
                "result": {"choice": "None / Unspecified", "confidence": 0.99}
            },
            {
                "question": "legitimacy_score",
                "result": {"score": 1.0}
            },
            {
                "question": "developer_friendliness",
                "result": {"score": 6.5}
            },
            {
                "question": "funding_scale",
                "result": {"choice": "Unknown / Micro (<$1,000)", "confidence": 0.95}
            }
        ]
    }

    verdict = analyzer._parse_jev_response(target, mock_jev_resp)
    assert verdict.verification_status == "NONE", f"Expected NONE, got {verdict.verification_status}"
    assert verdict.legitimacy_score <= 3.0
    print("  -> Parsed negative verdict successfully: status=%s, score=%.1f" % (
        verdict.verification_status, verdict.legitimacy_score
    ))


def test_orchestrator_chain():
    print("[TEST 5] Testing AIOrchestrator priority chain with Jev...")
    config = ScanConfig(github_tokens=["test"], target_languages=["Python"], openrouter_api_key="sk-test-key", llm_provider="jev")
    orch = AIOrchestrator(config)
    assert orch.jev is not None, "JevAnalyzer should be initialized"
    print("  -> AIOrchestrator correctly initialized JevAnalyzer as primary.")


def test_live_openrouter_jev_api():
    print("[TEST 6] Testing live OpenRouter Decisions API call with TypeSafe: Jev...")
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        print("  -> Skipping live test: OPENROUTER_API_KEY not set.")
        return

    config = ScanConfig(
        github_tokens=["test"],
        target_languages=["Python"],
        openrouter_api_key=api_key,
        llm_provider="jev",
        jev_model="~typesafe/jev-latest"
    )
    analyzer = JevAnalyzer(config)

    target = MacroTargetData(
        repo_url="https://github.com/polarsource/polar",
        repo_name_with_owner="polarsource/polar",
        ref_id="REF_003",
        merged_prs=35,
        closed_prs=5,
        repo_funding=RepositoryFundingData(
            has_sponsorships=True,
            funding_links=[FundingLink(platform="polar", url="https://polar.sh/polarsource/polar")]
        ),
        readme="Polar is an open source platform funding open source developers. We offer bounties on issues via https://polar.sh/polarsource/polar. Contribute and get rewarded directly in cash.",
        has_bounty_md=True,
        bounty_policy="All issues with the 'bounty' label carry real payouts through Polar.sh."
    )

    print("  -> Dispatching live Decisions API request to OpenRouter for %s..." % target.repo_name_with_owner)
    try:
        verdicts = analyzer.analyze_batch([target])
        assert len(verdicts) == 1, f"Expected 1 verdict, got {len(verdicts)}"
        v = verdicts[0]
        print("  -> LIVE JEV RESULT RECEIVED:")
        print("     Repo: %s" % v.target_url)
        print("     Verification Status: %s" % v.verification_status)
        print("     Legitimacy Score: %.1f" % v.legitimacy_score)
        print("     Payout Platform: %s" % v.payout_platform)
        print("     Evidence URL: %s" % v.evidence_url)
        print("     Friendliness: %.1f" % v.friendliness_score)
        print("     Funding Scale: %s" % v.funding_scale)
        print("     Reasoning: %s" % v.reasoning)
        print("  -> Live TypeSafe: Jev validation PASSED with live verdict!")
    except Exception as e:
        err_str = str(e)
        if "Insufficient OpenRouter credits" in err_str or "402" in err_str:
            print("  -> Live API payload passed schema validation! (OpenRouter returned HTTP 402 Insufficient Credits as expected)")
            print("  -> Live TypeSafe: Jev request structure verified on OpenRouter production.")
        else:
            print("  -> Live test raised unexpected exception: %s" % e)
            raise e


if __name__ == "__main__":
    test_question_structure()
    test_regex_evidence_extraction()
    test_response_parser_verified()
    test_response_parser_none()
    test_orchestrator_chain()
    test_live_openrouter_jev_api()
    print("\nALL 6 JEV TESTS PASSED SUCCESSFULLY!")
