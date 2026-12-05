"""`POST /api/v1/ingest` (ADR 0014, D2/D3): the action uploads one gate decision.

    Authorization: Bearer <GitHub Actions OIDC token, audience = this app's origin>
    Content-Type: application/json
    <body: web/upload.py's format, at most 2 MB>

The token is verified before the body is read. It names the repository; the upload is stored
only if the AgentGate GitHub App is installed on that repository and not suspended, and at most
`MAX_UPLOADS_PER_HOUR` times an hour per repository. A retried upload (same decision) is stored
once. Answers are short JSON with no detail about tokens or keys. The gate never waits on this:
a failed upload only adds a line to the PR comment (agentgate/upload.py).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from web.body import read_capped
from web.oidc import ActionsTokenVerifier, OidcError
from web.settings import WebSettings
from web.store import GateResult, OpenStore
from web.upload import MAX_BYTES, Upload

log = logging.getLogger(__name__)

INGEST_PATH = "/api/v1/ingest"
MAX_UPLOADS_PER_HOUR = 60


def _reply(code: int, **body: object) -> JSONResponse:
    return JSONResponse(body, status_code=code, headers={"cache-control": "no-store"})


def _unauthorized() -> JSONResponse:
    resp = _reply(401, error="unauthorized")
    resp.headers["www-authenticate"] = "Bearer"
    return resp


def router(cfg: WebSettings, verifier: ActionsTokenVerifier, open_store: OpenStore) -> APIRouter:
    if not cfg.ingest_live:
        raise ValueError("uploads aren't configured (WebSettings.ingest_live)")
    r = APIRouter()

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

        body = await read_capped(request, MAX_BYTES)
        if body is None:
            return _reply(413, error="the upload is over 2 MB")
        try:
            upload = Upload.model_validate_json(body)
        except ValidationError as e:
            # Where and what, never the input: the client sees what to fix, the log stays clean.
            problems = [
                {"loc": ".".join(str(p) for p in err["loc"]), "msg": err["msg"]}
                for err in e.errors(include_input=False, include_url=False)[:20]
            ]
            return _reply(422, error="not a valid agentgate.upload/v1", problems=problems)

        report = upload.report
        result = GateResult(
            repository_id=who.repository_id,
            decision_id=report.decision_id,
            pr_number=upload.pull_request.number,
            head_sha=upload.pull_request.head_sha,
            base_sha=upload.pull_request.base_sha,
            run_url=upload.pull_request.run_url,
            verdict=report.verdict.verdict,
            decided_at=report.created_at,
            report=report.model_dump(mode="json"),
            runs=[run.model_dump(mode="json") for run in upload.runs],
        )
        async with open_store() as store:
            repo = await store.repo(who.repository_id)
            if repo is None or repo.suspended:
                return _reply(
                    403,
                    error="the AgentGate GitHub App isn't installed on this repository",
                )
            since = datetime.now(UTC) - timedelta(hours=1)
            if await store.uploads_since(repo.repository_id, since) >= MAX_UPLOADS_PER_HOUR:
                return _reply(429, error="too many uploads from this repository; try later")
            if repo.full_name != who.repository:  # renamed or transferred since installation
                await store.rename_repo(repo.repository_id, who.repository)
            stored = await store.save_result(result)
        if not stored:
            return _reply(200, status="duplicate", decision_id=str(report.decision_id))
        return _reply(201, status="stored", decision_id=str(report.decision_id))

    return r
