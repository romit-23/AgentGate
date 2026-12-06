"""`POST /api/v1/ingest` (ADR 0014, D2/D3): the action uploads one gate decision.

    Authorization: Bearer <GitHub Actions OIDC token, audience = this app's origin>
    Content-Type: application/json
    <body: web/upload.py's format, at most 2 MB>

In this order, so the cheap checks come first and nothing is read for nobody:
1. The token: GitHub-signed for this site, from a `pull_request` or `pull_request_target` run
   (the action only uploads from pull requests). It names the repository; the body can't.
2. Rate limits (`web/limits.py`): upload attempts per client address and per repository,
   counted only for verified tokens, so junk never reaches the database.
3. The repository: the AgentGate GitHub App must be installed on it and not suspended.
   Refusals are remembered for a minute in this process and answered before step 2, so a
   stream of tokens for repositories without the App doesn't open a database connection each.
4. The body: read up to 2 MB, then validated (anything not in the format is dropped).
5. Stored within `UploadLimits` (per hour, per day, newest 200 kept, a cap on the whole table),
   once per decision.

From step 4 on, the repository's last attempt and its outcome are noted (`record_upload`), so the
setup checklist can tell "the workflow sends results" from "a result was stored".

The run link stored with a result is built from the token's repository and run id, never taken
from the body, and a decision time in the future is clamped to now. Answers are short JSON
with no detail about tokens or keys. The gate never waits on this: a failed upload only adds a
line to the PR comment (agentgate/upload.py).
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from web.body import read_capped
from web.limits import UPLOAD_ADDRESS, UPLOAD_REPO, Limiter
from web.oidc import ActionsTokenVerifier, OidcError
from web.settings import WebSettings
from web.store import GateResult, OpenStore, UploadLimits, UploadOutcome
from web.upload import MAX_BYTES, Upload

log = logging.getLogger(__name__)

INGEST_PATH = "/api/v1/ingest"
UPLOAD_EVENTS = ("pull_request", "pull_request_target")
REFUSAL_TTL_S = 60.0
MAX_REMEMBERED = 10_000


def _reply(code: int, **body: object) -> JSONResponse:
    return JSONResponse(body, status_code=code, headers={"cache-control": "no-store"})


def _not_installed() -> JSONResponse:
    return _reply(403, error="the AgentGate GitHub App isn't installed on this repository")


def _unauthorized() -> JSONResponse:
    resp = _reply(401, error="unauthorized")
    resp.headers["www-authenticate"] = "Bearer"
    return resp


def router(
    cfg: WebSettings,
    verifier: ActionsTokenVerifier,
    open_store: OpenStore,
    limiter: Limiter,
    limits: UploadLimits | None = None,
) -> APIRouter:
    if not cfg.ingest_live:
        raise ValueError("uploads aren't configured (WebSettings.ingest_live)")
    limits = limits or UploadLimits()
    not_installed: dict[int, float] = {}  # repository id -> until when we don't ask again
    r = APIRouter()

    def remembered_refusal(repository_id: int) -> bool:
        until = not_installed.get(repository_id)
        return until is not None and until > time.monotonic()

    def remember_refusal(repository_id: int) -> None:
        if len(not_installed) >= MAX_REMEMBERED:
            not_installed.clear()
        not_installed[repository_id] = time.monotonic() + REFUSAL_TTL_S

    async def record(repository_id: int, outcome: UploadOutcome) -> None:
        """For the setup checklist: this repository's workflow sends results (phase 4)."""
        async with open_store() as store:
            await store.record_upload(repository_id, outcome)

    @r.post(INGEST_PATH, include_in_schema=False)
    async def ingest(request: Request) -> JSONResponse:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            return _unauthorized()
        try:
            who = await verifier.verify(token.strip())
        except OidcError as e:
            log.info("upload refused: %s", e)
            return _unauthorized()
        if who.event_name not in UPLOAD_EVENTS:
            return _reply(403, error="uploads come only from pull_request workflow runs")

        if remembered_refusal(who.repository_id):
            return _not_installed()
        async with open_store() as store:
            wait = await limiter.check(
                store,
                (UPLOAD_ADDRESS, limiter.address_key(request)),
                (UPLOAD_REPO, limiter.key(f"repository:{who.repository_id}")),
            )
            repo = None if wait is not None else await store.repo(who.repository_id)
        if wait is not None:
            resp = _reply(429, error="too many upload attempts; try later")
            resp.headers["retry-after"] = str(wait)
            return resp
        if repo is None or repo.suspended:
            remember_refusal(who.repository_id)
            return _not_installed()

        body = await read_capped(request, MAX_BYTES)
        if body is None:
            await record(repo.repository_id, "too_large")
            return _reply(413, error="the upload is over 2 MB")
        try:
            upload = Upload.model_validate_json(body)
        except ValidationError as e:
            await record(repo.repository_id, "invalid")
            # Where and what, never the input: the client sees what to fix, the log stays clean.
            problems = [
                {"loc": ".".join(str(p) for p in err["loc"]), "msg": err["msg"]}
                for err in e.errors(include_input=False, include_url=False)[:20]
            ]
            return _reply(422, error="not a valid agentgate.upload/v1", problems=problems)

        report = upload.report
        run_url = (
            f"https://github.com/{who.repository}/actions/runs/{who.run_id}"
            if who.run_id and who.run_id.isdigit()
            else None
        )
        result = GateResult(
            repository_id=who.repository_id,
            decision_id=report.decision_id,
            pr_number=upload.pull_request.number,
            head_sha=upload.pull_request.head_sha,
            base_sha=upload.pull_request.base_sha,
            run_url=run_url,
            verdict=report.verdict.verdict,
            decided_at=min(report.created_at, datetime.now(UTC)),
            report=report.model_dump(mode="json"),
            runs=[run.model_dump(mode="json") for run in upload.runs],
            event_name=who.event_name,
            run_id=who.run_id,
        )
        async with open_store() as store:
            if repo.full_name != who.repository:  # renamed or transferred since installation
                await store.rename_repo(repo.repository_id, who.repository)
            outcome = await store.save_result(result, limits)
            await store.record_upload(repo.repository_id, outcome)
        decision = str(report.decision_id)
        if outcome == "duplicate":
            return _reply(200, status="duplicate", decision_id=decision)
        if outcome == "rate_limited":
            return _reply(429, error="too many uploads from this repository; try later")
        if outcome == "full":
            log.warning("upload refused: the results table is at its size limit")
            return _reply(503, error="the dashboard is out of space; the upload was not stored")
        return _reply(201, status="stored", decision_id=decision)

    return r
