"""The GitHub client for sign-in (web/github.py), against a mock transport: no network."""

from __future__ import annotations

import json
from urllib.parse import parse_qs

import httpx
import pytest

from web.github import GitHubError, GitHubUser, HttpGitHub, authorize_url, pkce_challenge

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
