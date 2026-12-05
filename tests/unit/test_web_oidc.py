"""GitHub Actions OIDC tokens (web/oidc.py), signed by a local key: no network."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import jwt
import pytest

from tests.unit.web_fakes import FakeIssuer
from web.oidc import JWKS_TTL_S, MIN_REFRESH_S, ActionsIdentity, ActionsTokenVerifier, OidcError

AUD = "https://app.example.dev"


@pytest.fixture
def issuer() -> FakeIssuer:
    return FakeIssuer(AUD)


def _verifier(issuer: FakeIssuer, clock: list[float] | None = None) -> ActionsTokenVerifier:
    now = clock if clock is not None else [time.time()]
    return ActionsTokenVerifier(AUD, keys=issuer, clock=lambda: now[0])


async def test_a_valid_token_names_the_repository(issuer: FakeIssuer) -> None:
    who = await _verifier(issuer).verify(issuer.token())
    assert who == ActionsIdentity(1296269, "octo-org/agent", "42", "pull_request")


@pytest.mark.parametrize(
    ("overrides", "why"),
    [
        ({"aud": "https://someone-else.dev"}, "another site's audience"),
        ({"iss": "https://evil.example"}, "another issuer"),
        ({"exp": int(time.time()) - 120}, "expired, past the leeway"),
        ({"nbf": int(time.time()) + 600}, "not valid yet"),
        ({"iat": int(time.time()) + 600}, "issued in the future"),
        ({"exp": None}, "no expiry"),
        ({"repository_id": None}, "no repository id"),
        ({"repository_id": "12ab"}, "a non-numeric repository id"),
        ({"repository": "not a repo"}, "a malformed repository name"),
        ({"key": "attacker-key"}, "signed with another key"),
    ],
)
async def test_bad_tokens_are_rejected(
    issuer: FakeIssuer, overrides: dict[str, Any], why: str
) -> None:
    with pytest.raises(OidcError):
        await _verifier(issuer).verify(issuer.token(**overrides))


async def test_only_signed_rs256_tokens_are_accepted(issuer: FakeIssuer) -> None:
    v = _verifier(issuer)
    for token in ("", "x" * 9000, "not.a.jwt", "e30.e30."):
        with pytest.raises(OidcError):
            await v.verify(token)
    # HS256 "signed" with a string anyone has (the classic algorithm confusion) is refused.
    forged = jwt.encode(
        {"aud": AUD},
        "a-string-anyone-could-know-32-bytes",
        algorithm="HS256",
        headers={"kid": "key-1"},
    )
    with pytest.raises(OidcError):
        await v.verify(forged)


async def test_keys_are_cached_and_refreshed_for_unknown_ids(issuer: FakeIssuer) -> None:
    clock = [1_000_000.0]
    v = _verifier(issuer, clock)
    await v.verify(issuer.token())
    await v.verify(issuer.token())
    assert issuer.fetches == 1
    # A token naming a key we don't know triggers one refresh, then waits a minute.
    other = FakeIssuer(AUD, kid="key-2")
    with pytest.raises(OidcError):
        await v.verify(other.token())
    assert issuer.fetches == 1  # under a minute since the last fetch: no refresh
    clock[0] += MIN_REFRESH_S
    with pytest.raises(OidcError):
        await v.verify(other.token())
    assert issuer.fetches == 2
    clock[0] += JWKS_TTL_S + 1  # stale: fetched again
    await v.verify(issuer.token())
    assert issuer.fetches == 3


async def test_github_being_down_keeps_the_keys_we_have(issuer: FakeIssuer) -> None:
    clock = [1_000_000.0]
    v = _verifier(issuer, clock)
    await v.verify(issuer.token())
    issuer.down = True
    clock[0] += JWKS_TTL_S + 1
    await v.verify(issuer.token())  # stale keys still verify
    fetched = issuer.fetches
    await v.verify(issuer.token())
    assert issuer.fetches == fetched  # and it waits a minute before trying again
    with pytest.raises(OidcError):
        await _verifier(issuer).verify(issuer.token())  # no keys at all: refused


async def test_concurrent_requests_share_one_key_fetch(issuer: FakeIssuer) -> None:
    v = _verifier(issuer)
    tokens = [issuer.token() for _ in range(20)]
    await asyncio.gather(*(v.verify(t) for t in tokens))
    assert issuer.fetches == 1


async def test_made_up_key_ids_dont_make_us_call_github_each_time(issuer: FakeIssuer) -> None:
    issuer.down = True
    v = _verifier(issuer)
    for _ in range(10):
        with pytest.raises(OidcError):
            await v.verify(issuer.token())
    assert issuer.fetches == 1  # GitHub down from the start: one try a minute, not one a request


async def test_a_malformed_key_doesnt_discard_the_good_ones(issuer: FakeIssuer) -> None:
    good = await issuer.fetch()

    class Mixed:
        async def fetch(self) -> dict[str, Any]:
            bad = {"kty": "RSA", "kid": "broken", "n": "!!", "e": "AQAB"}
            return {"keys": [bad, *good["keys"]]}

    v = ActionsTokenVerifier(AUD, keys=Mixed())
    assert (await v.verify(issuer.token())).repository_id == 1296269
