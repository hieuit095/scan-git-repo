"""
Phase D Tests: Discovery Recall & Intermediate Comments Retrieval
(tests/test_phase_d_discovery_recall.py)
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Ensure repository root is on sys.path
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from discovery import (
    PAID_ISSUE_QUERY_FAMILIES,
    PaidIssueDiscoveryChannel,
    build_paid_issue_queries,
    candidate_from_issue_node,
)
from models import (
    CandidateKind,
    EvidenceType,
    EvidenceStrength,
    VERIFICATION_VERIFIED,
)
from paid_issues import verify_paid_issue_candidate


class MockGitHubClient:
    """Mock GitHub client for testing on-demand comment retrieval."""

    def __init__(self, intermediate_comments: Optional[List[Dict[str, Any]]] = None) -> None:
        self.intermediate_comments = intermediate_comments or []
        self.fetch_calls: List[Dict[str, Any]] = []

    def fetch_issue_comments(
        self,
        issue_node_id: str,
        first: int = 50,
        after_cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.fetch_calls.append({
            "issue_id": issue_node_id,
            "first": first,
            "after_cursor": after_cursor,
        })
        return {
            "total_count": 45,
            "nodes": self.intermediate_comments,
            "has_next_page": False,
            "end_cursor": "cursor_end",
        }


def test_expanded_paid_issue_query_families():
    """Verify that expanded query families contain targeted high-precision bounty expressions."""
    families = PAID_ISSUE_QUERY_FAMILIES

    # 1. Bounty keywords
    assert '"bounties"' in families["bounty_keywords"]
    assert '"paid issue"' in families["bounty_keywords"]
    assert '"sponsored issue"' in families["bounty_keywords"]

    # 2. Actionable paid intersection
    assert '"bounty" "good first issue"' in families["actionable_paid"]
    assert 'label:bounty label:"good first issue"' in families["actionable_paid"]
    assert '"bounty attached"' in families["actionable_paid"]
    assert '"funded issue"' in families["actionable_paid"]

    # 3. Bot commands
    assert '"bounty:"' in families["bot_command_signals"]
    assert '"bounty allocated"' in families["bot_command_signals"]

    # Verify build_paid_issue_queries generates valid query triples
    queries = build_paid_issue_queries(date_start="2026-03-26")
    assert len(queries) > 0
    for family, variant, query_str in queries:
        assert "type:issue" in query_str
        assert "state:open" in query_str
        assert "updated:>=2026-03-26" in query_str


def test_intermediate_comments_retrieval_on_demand_recovers_hidden_bounty():
    """Verify that on-demand comment fetch retrieves a maintainer bounty command hidden in the middle."""
    # An issue with 45 comments total:
    # First 10 comments: no bounty commands (just discussions)
    # Latest 20 comments: discussions from community
    # Middle comment (e.g. comment #15): Maintainer posted `/bounty $750`
    node = {
        "id": "I_LONG_THREAD_45",
        "number": 42,
        "title": "Complex optimization task",
        "url": "https://github.com/acme/speed/issues/42",
        "body": "Need help optimizing this core loop. There is a bounty attached. Available to work on",
        "state": "OPEN",
        "createdAt": "2026-09-01T00:00:00Z",
        "updatedAt": "2026-09-25T00:00:00Z",
        "author": {"login": "reporter"},
        "authorAssociation": "NONE",
        "repository": {
            "id": "R_SPEED",
            "nameWithOwner": "acme/speed",
            "url": "https://github.com/acme/speed",
            "stargazerCount": 500,
        },
        "labels": {"nodes": [{"name": "bounty"}, {"name": "help wanted"}]},
        "assignees": {"nodes": []},
        "commentsCount": {"totalCount": 45},
        "firstComments": {
            "pageInfo": {"hasNextPage": True, "endCursor": "cursor_c10"},
            "nodes": [
                {
                    "author": {"login": "user1"},
                    "authorAssociation": "NONE",
                    "body": "I looked into this, profiling shows hot loop.",
                    "createdAt": "2026-09-02T00:00:00Z",
                    "url": "https://github.com/acme/speed/issues/42#issuecomment-1",
                }
            ],
        },
        "latestComments": {
            "nodes": [
                {
                    "author": {"login": "user2"},
                    "authorAssociation": "NONE",
                    "body": "Any progress on this?",
                    "createdAt": "2026-09-24T00:00:00Z",
                    "url": "https://github.com/acme/speed/issues/42#issuecomment-45",
                }
            ],
        },
    }

    # Middle comment from authorized maintainer
    middle_comment = {
        "author": {"login": "lead_maintainer"},
        "authorAssociation": "OWNER",
        "body": "/bounty $750 for solving the hotspot before next release",
        "createdAt": "2026-09-10T12:00:00Z",
        "url": "https://github.com/acme/speed/issues/42#issuecomment-15",
    }

    mock_client = MockGitHubClient(intermediate_comments=[middle_comment])

    candidate = candidate_from_issue_node(
        node,
        query_family="actionable_paid",
        query='"bounty" "help wanted"',
        github_client=mock_client,
    )

    # 1. Verify mock client was called with after_cursor="cursor_c10"
    assert len(mock_client.fetch_calls) == 1
    assert mock_client.fetch_calls[0]["issue_id"] == "I_LONG_THREAD_45"
    assert mock_client.fetch_calls[0]["after_cursor"] == "cursor_c10"

    # 2. Verify candidate extracted the middle bounty evidence
    assert candidate.signals.has_active_issue_bounty is True
    bounty_ev = [
        e for e in candidate.evidences
        if e.evidence_type == EvidenceType.BOUNTY_COMMAND.value and e.supports_paid_claim
    ]
    assert len(bounty_ev) == 1
    assert "$750" in bounty_ev[0].extracted_claim
    assert bounty_ev[0].actor == "lead_maintainer"

    # 3. Verify deterministic verifier accepts candidate as VERIFIED
    res = verify_paid_issue_candidate(candidate)
    assert res.verification_status == VERIFICATION_VERIFIED
    assert res.is_confirmed_paid is True
    assert "$750" in res.payment_claim


def test_intermediate_comments_not_fetched_when_already_verified():
    """Verify that when first comments already contain authoritative evidence, no extra fetch is made."""
    node = {
        "id": "I_ALREADY_VERIFIED",
        "number": 10,
        "title": "Bug with bounty",
        "url": "https://github.com/acme/repo/issues/10",
        "body": "Issue body",
        "state": "OPEN",
        "createdAt": "2026-09-01T00:00:00Z",
        "updatedAt": "2026-09-25T00:00:00Z",
        "commentsCount": {"totalCount": 50},
        "firstComments": {
            "pageInfo": {"hasNextPage": True, "endCursor": "cursor_c10"},
            "nodes": [
                {
                    "author": {"login": "repo_owner"},
                    "authorAssociation": "OWNER",
                    "body": "/bounty $500",
                    "createdAt": "2026-09-01T01:00:00Z",
                    "url": "https://github.com/acme/repo/issues/10#issuecomment-1",
                }
            ],
        },
        "latestComments": {"nodes": []},
    }

    mock_client = MockGitHubClient()
    candidate = candidate_from_issue_node(
        node,
        query_family="bot_command_signals",
        query='"/bounty"',
        github_client=mock_client,
    )

    # Already has authorized evidence in firstComments, so fetch_calls must be empty
    assert len(mock_client.fetch_calls) == 0
    assert candidate.signals.has_active_issue_bounty is True


def test_intermediate_comments_not_fetched_for_short_thread():
    """Verify that when thread <= 30 comments, no extra fetch is made."""
    node = {
        "id": "I_SHORT_THREAD",
        "number": 11,
        "title": "Bounty requested by contributor",
        "url": "https://github.com/acme/repo/issues/11",
        "body": "Can someone add a bounty?",
        "state": "OPEN",
        "createdAt": "2026-09-01T00:00:00Z",
        "updatedAt": "2026-09-25T00:00:00Z",
        "commentsCount": {"totalCount": 12},  # <= 30
        "firstComments": {
            "pageInfo": {"hasNextPage": False, "endCursor": "cursor_c12"},
            "nodes": [],
        },
        "latestComments": {"nodes": []},
    }

    mock_client = MockGitHubClient()
    candidate = candidate_from_issue_node(
        node,
        query_family="bounty_keywords",
        query='"bounty"',
        github_client=mock_client,
    )

    # Thread is short (<= 30 comments), so fetch_calls must be empty
    assert len(mock_client.fetch_calls) == 0
