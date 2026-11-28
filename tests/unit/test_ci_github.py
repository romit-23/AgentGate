"""GitHubClient against httpx.MockTransport: comment upsert by marker, check runs, errors."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from agentgate.ci.github import PAGE_SIZE, GitHubClient, GitHubError

MARKER = "<!-- agentgate:report -->"
TOKEN = "ghs_secret_token_value"


class FakeGitHub:
    def __init__(self, comments: list[dict[str, Any]] | None = None, status: int = 200) -> None:
        self.comments = comments or []
        self.status = status
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status >= 300:
            return httpx.Response(self.status, json={"message": f"echo {TOKEN}"})
        path, method = request.url.path, request.method
        if method == "GET" and path.endswith("/comments"):
            page = int(request.url.params["page"])
            chunk = self.comments[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
            return httpx.Response(200, json=chunk)
        if method == "POST" and path.endswith("/comments"):
            return httpx.Response(201, json={"id": 999})
        if method == "PATCH":
            return httpx.Response(200, json={"id": int(path.rsplit("/", 1)[1])})
        if method == "POST" and path.endswith("/check-runs"):
            return httpx.Response(201, json={"id": 77})
        return httpx.Response(404)

    def client(self) -> GitHubClient:
        return GitHubClient(
            TOKEN, "romit-23/AgentGate", transport=httpx.MockTransport(self.handler)
        )


def _comment(i: int, body: str = "lgtm") -> dict[str, Any]:
    return {"id": i, "body": body}


def test_no_comment_yet_creates_one() -> None:
    gh = FakeGitHub([_comment(1)])
    assert gh.client().upsert_comment(5, f"{MARKER}\nreport", MARKER) == (999, True)
    post = gh.requests[-1]
    assert post.method == "POST"
    assert post.url.path == "/repos/romit-23/AgentGate/issues/5/comments"
    assert json.loads(post.content)["body"].startswith(MARKER)


def test_the_marked_comment_on_page_two_is_edited() -> None:
    comments = [_comment(i) for i in range(1, PAGE_SIZE + 1)] + [
        _comment(4242, f"{MARKER}\nold report")
    ]
    gh = FakeGitHub(comments)
    assert gh.client().upsert_comment(5, f"{MARKER}\nnew", MARKER) == (4242, False)
    methods = [(r.method, r.url.params.get("page")) for r in gh.requests]
    assert methods == [("GET", "1"), ("GET", "2"), ("PATCH", None)]
    assert gh.requests[-1].url.path == "/repos/romit-23/AgentGate/issues/comments/4242"


def test_a_quoted_marker_is_not_our_comment() -> None:
    gh = FakeGitHub([_comment(7, f"> {MARKER}\nwhy did this block?")])
    assert gh.client().find_comment(5, MARKER) is None


def test_headers() -> None:
    gh = FakeGitHub()
    gh.client().find_comment(5, MARKER)
    headers = gh.requests[0].headers
    assert headers["authorization"] == f"Bearer {TOKEN}"
    assert headers["accept"] == "application/vnd.github+json"
    assert headers["x-github-api-version"] == "2022-11-28"


def test_check_run_payload() -> None:
    gh = FakeGitHub()
    check_id = gh.client().create_check_run(
        head_sha="a" * 40, name="AgentGate", conclusion="neutral", title="t" * 300, summary="s"
    )
    assert check_id == 77
    payload = json.loads(gh.requests[-1].content)
    assert payload["conclusion"] == "neutral" and payload["status"] == "completed"
    assert payload["head_sha"] == "a" * 40
    assert len(payload["output"]["title"]) == 250


def test_errors_never_leak_the_token() -> None:
    gh = FakeGitHub(status=403)
    with pytest.raises(GitHubError) as err:
        gh.client().upsert_comment(5, "x", MARKER)
    message = str(err.value)
    assert TOKEN not in message
    assert "HTTP 403" in message and "forked PR" in message
    assert "/repos/{repo}/issues/{pr}/comments" in message


def test_network_errors_are_github_errors() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    client = GitHubClient(TOKEN, "o/r", transport=httpx.MockTransport(boom))
    with pytest.raises(GitHubError, match="ConnectError"):
        client.find_comment(1, MARKER)


@pytest.mark.parametrize("repo", ["", "owner", "a/b/c", "../x", "o/..", "o/r?x=1", "o_x/r"])
def test_repo_is_validated(repo: str) -> None:
    with pytest.raises(GitHubError, match="owner/name"):
        GitHubClient(TOKEN, repo)
