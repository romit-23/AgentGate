"""The GitHub client for sign-in (web/github.py), against a mock transport: no network."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

import web.github
from web.github import (
    GitHubError,
    GitHubUser,
    Grant,
    HttpGitHub,
    authorize_url,
    pkce_challenge,
)

CALLBACK = "https://app.example.dev/auth/github/callback"


def _github(handler: httpx.MockTransport) -> HttpGitHub:
    return HttpGitHub("Iv23li-client", "s3cret", transport=handler)


async def test_exchange_posts_the_code_and_verifier() -> None:
    seen: list[httpx.Request] = []

    def handle(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"access_token": "ghu_x", "token_type": "bearer"})

    token = await _github(httpx.MockTransport(handle)).exchange("c0de", "v" * 43, CALLBACK)
    assert token == "ghu_x"
    [req] = seen
    assert str(req.url) == "https://github.com/login/oauth/access_token"
    assert req.headers["accept"] == "application/json"
    form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
    assert form == {
        "client_id": "Iv23li-client",
        "client_secret": "s3cret",
        "code": "c0de",
        "redirect_uri": CALLBACK,
        "code_verifier": "v" * 43,
    }


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"error": "bad_verification_code"}),
        httpx.Response(500, text="oops"),
        httpx.Response(200, json={"access_token": ""}),
    ],
)
async def test_exchange_failures_raise_without_secrets(response: httpx.Response) -> None:
    gh = _github(httpx.MockTransport(lambda req: response))
    with pytest.raises(GitHubError) as err:
        await gh.exchange("c0de", "v", CALLBACK)
    assert "s3cret" not in str(err.value) and "c0de" not in str(err.value)


async def test_user_reads_id_login_and_avatar() -> None:
    def handle(req: httpx.Request) -> httpx.Response:
        assert req.url == "https://api.github.com/user"
        assert req.headers["authorization"] == "Bearer ghu_x"
        assert req.headers["x-github-api-version"] == "2022-11-28"
        avatar = "https://avatars.githubusercontent.com/u/7?v=4"
        return httpx.Response(200, json={"id": 7, "login": "mona", "avatar_url": avatar})

    user = await _github(httpx.MockTransport(handle)).user("ghu_x")
    assert user == GitHubUser(7, "mona", "https://avatars.githubusercontent.com/u/7?v=4")


async def test_user_failures_raise() -> None:
    for response in (httpx.Response(401), httpx.Response(200, json={"login": "no-id"})):
        with pytest.raises(GitHubError):
            await _github(httpx.MockTransport(lambda req, r=response: r)).user("ghu_x")


async def test_revoke_deletes_the_token_with_app_credentials() -> None:
    seen: list[httpx.Request] = []

    def handle(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(204)

    await _github(httpx.MockTransport(handle)).revoke("ghu_x")
    [req] = seen
    assert req.method == "DELETE"
    assert str(req.url) == "https://api.github.com/applications/Iv23li-client/token"
    assert json.loads(req.content) == {"access_token": "ghu_x"}
    assert req.headers["authorization"].startswith("Basic ")


async def test_revoke_failures_are_only_logged(caplog: pytest.LogCaptureFixture) -> None:
    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    await _github(httpx.MockTransport(boom)).revoke("ghu_x")
    await _github(httpx.MockTransport(lambda req: httpx.Response(422))).revoke("ghu_x")
    assert "ghu_x" not in caplog.text and "revoke" in caplog.text


def test_authorize_url_carries_only_public_values() -> None:
    url = authorize_url("Iv23li-client", CALLBACK, "st4te", "verifier-1")
    q = {k: v[0] for k, v in parse_qs(url.split("?", 1)[1]).items()}
    assert q["state"] == "st4te" and q["code_challenge"] == pkce_challenge("verifier-1")
    assert "verifier-1" not in url


def _raise(exc: Exception) -> httpx.MockTransport:
    def handle(req: httpx.Request) -> httpx.Response:
        raise exc

    return httpx.MockTransport(handle)


BROKEN = [
    httpx.Response(200, content=b"{not json", headers={"content-type": "application/json"}),
    httpx.Response(200, json=["a", "list"]),
]


@pytest.mark.parametrize("response", BROKEN)
async def test_odd_exchange_responses_raise_github_error(response: httpx.Response) -> None:
    with pytest.raises(GitHubError):
        await _github(httpx.MockTransport(lambda req: response)).exchange("c0de", "v", CALLBACK)


@pytest.mark.parametrize("response", BROKEN)
async def test_odd_user_responses_raise_github_error(response: httpx.Response) -> None:
    with pytest.raises(GitHubError):
        await _github(httpx.MockTransport(lambda req: response)).user("ghu_x")


@pytest.mark.parametrize(
    "exc", [httpx.ConnectError("down"), httpx.ReadTimeout("slow"), httpx.RemoteProtocolError("x")]
)
async def test_network_failures_raise_github_error_naming_only_the_type(exc: Exception) -> None:
    gh = _github(_raise(exc))
    with pytest.raises(GitHubError) as err:
        await gh.exchange("c0de", "v", CALLBACK)
    assert str(err.value) == f"code exchange failed: {type(exc).__name__}"
    assert "s3cret" not in str(err.value) and "c0de" not in str(err.value)
    with pytest.raises(GitHubError) as err:
        await gh.user("ghu_x")
    assert "ghu_x" not in str(err.value)


@pytest.mark.parametrize(
    "avatar",
    [
        "javascript:alert(1)",
        "https://evil.example/pixel.png",
        "https://avatars.githubusercontent.com.evil.example/u/7",
        "http://avatars.githubusercontent.com/u/7",
        42,
        None,
    ],
)
async def test_only_github_avatar_urls_are_kept(avatar: object) -> None:
    body = {"id": 7, "login": "mona", "avatar_url": avatar}
    user = await _github(httpx.MockTransport(lambda req: httpx.Response(200, json=body))).user("t")
    assert user == GitHubUser(7, "mona", None)


# --- the repositories a user can access through the App (phase 4) -----------------------------


def _listing(installations: list[Any], repos: dict[int, list[Any]]) -> httpx.MockTransport:
    """GitHub's /user/installations and /user/installations/{id}/repositories, paged by 100."""

    def handle(req: httpx.Request) -> httpx.Response:
        assert req.headers["authorization"] == "Bearer ghu_x"
        path, page = req.url.path, int(req.url.params.get("page", "1"))
        if path == "/user/installations":
            return httpx.Response(200, json={"installations": installations})
        iid = int(path.split("/")[3])
        items = repos.get(iid, [])[(page - 1) * 100 : page * 100]
        return httpx.Response(
            200, json={"total_count": len(repos.get(iid, [])), "repositories": items}
        )

    return httpx.MockTransport(handle)


async def test_accessible_repos_reads_every_page_of_every_installation() -> None:
    many = [{"id": 1000 + i, "full_name": f"o/r{i}"} for i in range(150)]
    transport = _listing([{"id": 7}, {"id": 8}], {7: many, 8: [{"id": 5}, {"id": 1000}]})
    grants = await _github(transport).accessible_repos("ghu_x")
    assert len(grants) == 151  # repository 1000 is in both; the first installation keeps it
    assert grants[0] == Grant(1000, 7) and Grant(5, 8) in grants


async def test_accessible_repos_skips_malformed_items() -> None:
    transport = _listing(
        [{"id": 7}, {"id": "8"}, {"id": True}, "junk", {"id": -1}],
        {7: [{"id": 1}, {"id": None}, {"id": 2.5}, [], {"id": 3}]},
    )
    assert await _github(transport).accessible_repos("ghu_x") == [Grant(1, 7), Grant(3, 7)]


async def test_accessible_repos_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web.github, "MAX_GRANTS", 120)
    monkeypatch.setattr(web.github, "MAX_INSTALLATIONS", 2)
    seen: list[str] = []
    inner = _listing(
        [{"id": i} for i in range(1, 6)],
        {i: [{"id": i * 1000 + j} for j in range(100)] for i in range(1, 6)},
    )

    def handle(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        return inner.handle_request(req)

    grants = await _github(httpx.MockTransport(handle)).accessible_repos("ghu_x")
    assert len(grants) == 120
    assert all(g.installation_id in (1, 2) for g in grants)
    assert len(seen) <= 1 + 2 * 2  # the list, then at most two pages per installation


@pytest.mark.parametrize("status", [401, 403, 500])
async def test_accessible_repos_failures_raise_without_the_token(status: int) -> None:
    gh = _github(httpx.MockTransport(lambda req: httpx.Response(status, text="nope")))
    with pytest.raises(GitHubError) as err:
        await gh.accessible_repos("ghu_secret_token")
    assert "ghu_secret_token" not in str(err.value)


async def test_accessible_repos_network_errors_raise() -> None:
    def handle(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(GitHubError):
        await _github(httpx.MockTransport(handle)).accessible_repos("ghu_x")


async def test_accessible_repos_stops_at_its_time_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    transport = _listing([{"id": 7}, {"id": 8}], {7: [{"id": 1}], 8: [{"id": 2}]})
    clock = iter([0.0, 0.0, 99.0, 99.0])  # the deadline, the first installation, then late
    monkeypatch.setattr(web.github, "_clock", lambda: next(clock))
    grants = await _github(transport).accessible_repos("ghu_x")
    assert grants == [Grant(1, 7)]  # what was read in time, and nothing invented
