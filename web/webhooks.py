"""GitHub App webhooks (ADR 0014, phase 3): where the App is installed, kept in `installations`
and `repos`. Those rows are what lets a repository upload results.

`POST /api/v1/github/webhook`. Every delivery is checked against its `X-Hub-Signature-256`
(HMAC-SHA256 of the raw body with the App's webhook secret, compared in constant time) before
anything is parsed. Each delivery id is applied once, in the same transaction as its changes,
so a replayed delivery can't bring back an installation that was deleted since.

Events (the App subscribes to both; Metadata: read is enough):
- `installation`: created (the account and its selected repositories), deleted (everything of
  it goes, uploaded results included, and the id is remembered so a late `created` can't bring
  it back), suspend / unsuspend (uploads refused while suspended; a `suspend` that arrives
  before `created` still counts).
- `installation_repositories`: added / removed (a removed repository's results go with it).
Anything else is acknowledged and ignored. Nothing is logged from a payload.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from web.body import read_capped
from web.settings import WebSettings
from web.store import Installation, OpenStore, Repo, RepoStore

log = logging.getLogger(__name__)

WEBHOOK_PATH = "/api/v1/github/webhook"
MAX_WEBHOOK_BYTES = 4 * 1024 * 1024  # Vercel's own request limit is 4.5 MB

_PART = r"[A-Za-z0-9_.-]{1,100}"
Name = Annotated[str, StringConstraints(pattern=rf"^{_PART}$")]
FullName = Annotated[str, StringConstraints(pattern=rf"^{_PART}/{_PART}$")]
Id = Annotated[int, Field(gt=0)]


class _Payload(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class _Account(_Payload):
    id: Id
    login: Name
    type: Annotated[str, StringConstraints(max_length=40)]


class _Installation(_Payload):
    id: Id
    account: _Account

    def row(self) -> Installation:
        a = self.account
        return Installation(self.id, a.id, a.login, a.type)


class _Repo(_Payload):
    id: Id
    full_name: FullName
    private: bool

    def row(self) -> Repo:
        return Repo(self.id, self.full_name, self.private)


class _RepoId(_Payload):
    id: Id


class InstallationEvent(_Payload):
    action: str
    installation: _Installation
    repositories: list[_Repo] | None = None


class InstallationRepositoriesEvent(_Payload):
    action: str
    installation: _Installation
    repositories_added: list[_Repo] = []
    repositories_removed: list[_RepoId] = []


async def apply(store: RepoStore, payload: _Payload) -> None:
    if isinstance(payload, InstallationEvent):
        inst = payload.installation
        if payload.action == "created":
            await store.save_installation(inst.row(), [r.row() for r in payload.repositories or []])
        elif payload.action == "deleted":
            await store.delete_installation(inst.id)
        elif payload.action in ("suspend", "unsuspend"):
            await store.set_suspended(inst.row(), payload.action == "suspend")
    elif isinstance(payload, InstallationRepositoriesEvent):
        inst = payload.installation
        await store.save_installation(inst.row(), [r.row() for r in payload.repositories_added])
        if payload.repositories_removed:
            await store.remove_repos(inst.id, [r.id for r in payload.repositories_removed])


EVENTS: dict[str, type[_Payload]] = {
    "installation": InstallationEvent,
    "installation_repositories": InstallationRepositoriesEvent,
}


def _reply(status: int, message: str) -> JSONResponse:
    return JSONResponse({"status": message}, status_code=status)


def signature(secret: bytes, body: bytes) -> str:
    """What GitHub sends in `X-Hub-Signature-256` for this body."""
    return "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()


def router(cfg: WebSettings, open_store: OpenStore) -> APIRouter:
    if cfg.github_app_webhook_secret is None or not cfg.webhooks_live:
        raise ValueError("webhooks aren't configured (WebSettings.webhooks_live)")
    secret = cfg.github_app_webhook_secret.get_secret_value().encode()
    r = APIRouter()

    @r.post(WEBHOOK_PATH, include_in_schema=False)
    async def webhook(request: Request) -> JSONResponse:
        body = await read_capped(request, MAX_WEBHOOK_BYTES)
        if body is None:
            return _reply(413, "too large")
        sent = request.headers.get("x-hub-signature-256", "")
        if not hmac.compare_digest(sent.encode(), signature(secret, body).encode()):
            return _reply(401, "bad signature")
        event = request.headers.get("x-github-event", "")
        delivery = request.headers.get("x-github-delivery", "")
        if not delivery or len(delivery) > 100:
            return _reply(400, "no delivery id")
        if event == "ping":
            return _reply(200, "pong")
        model = EVENTS.get(event)
        if model is None:
            return _reply(202, "ignored")
        try:
            payload: Any = model.model_validate_json(body)
        except ValidationError:
            log.warning("webhook %s: unexpected payload", event)
            return _reply(400, "unexpected payload")
        async with open_store() as store, store.atomic():
            if not await store.first_delivery(delivery):
                return _reply(200, "duplicate")
            await apply(store, payload)
        return _reply(200, "applied")

    return r
