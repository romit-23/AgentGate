"""POST /api/runs (PRD 11): start an eval run of the deployed checkout. Admin key only.

A run calls the agent and the judge and costs about $2, so the endpoint fails closed: 503 when
no admin key is configured (the public deployment leaves it unset), 401 on a wrong key. Requests
are rate-limited per client BEFORE the key is checked, so the key can't be guessed quickly.

The run is `python -m agentgate run --version HEAD --suite <s> --run-id <id>` in a child process
(an argv list, no shell). One run at a time: a second request gets 409. agentgate.yaml's budget
cap applies, as for any run. The id is generated here, so the answer can point at
GET /api/runs/{id} before the child has written its first row.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import sys
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from agentgate.provenance import git_sha
from agentgate.settings import GateSettings
from app.security import UNKNOWN_CLIENT, RateLimiter
from app.settings import AppSettings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["runs"])

ADMIN_KEY_HEADER = "X-Admin-Key"
ADMIN_REQUESTS_PER_MINUTE = 5
MAX_LIMIT = 1000

Spawn = Callable[..., Awaitable[Any]]  # asyncio.create_subprocess_exec's shape


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suite: Literal["golden", "security"] = "golden"
    limit: int | None = Field(default=None, ge=1, le=MAX_LIMIT, description="First N cases only.")


class RunAccepted(BaseModel):
    run_id: str
    suite: str
    status_url: str


class RunLauncher:
    """Starts at most one `agentgate run` child process at a time, and reaps it."""

    def __init__(
        self,
        *,
        repo: Path,
        spawn: Spawn = asyncio.create_subprocess_exec,
        python: str = sys.executable,
    ) -> None:
        self.repo = repo
        self._spawn = spawn
        self._python = python
        self._lock = asyncio.Lock()
        self._proc: Any = None
        self._waiter: asyncio.Task[None] | None = None
        self.current_run_id: str | None = None

    @property
    def busy(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    def argv(self, *, run_id: str, suite: str, limit: int | None) -> list[str]:
        argv = [self._python, "-m", "agentgate", "run", "--version", "HEAD"]
        argv += ["--suite", suite, "--run-id", run_id]
        if limit is not None:
            argv += ["--limit", str(limit)]
        return argv

    async def start(self, *, suite: str, limit: int | None) -> str | None:
        """The new run's id, or None when a run is already going."""
        async with self._lock:
            if self.busy:
                return None
            run_id = str(uuid.uuid4())
            argv = self.argv(run_id=run_id, suite=suite, limit=limit)
            # stdout/stderr are inherited: the run's progress lands in the server's log.
            self._proc = await self._spawn(*argv, cwd=str(self.repo))
            self.current_run_id = run_id
            self._waiter = asyncio.create_task(self._reap(self._proc, run_id))
            return run_id

    async def _reap(self, proc: Any, run_id: str) -> None:
        code = await proc.wait()
        logger.info("admin.run_finished", extra={"run_id": run_id, "exit_code": code})


def get_launcher(request: Request) -> RunLauncher:
    launcher = getattr(request.app.state, "launcher", None)
    if launcher is None:
        launcher = RunLauncher(repo=Path(GateSettings().agentgate_config).resolve().parent)
        request.app.state.launcher = launcher
    return cast(RunLauncher, launcher)


async def admin_rate_limit(request: Request) -> None:
    limiter = getattr(request.app.state, "admin_rate_limiter", None)
    if limiter is None:
        limiter = RateLimiter(limit=ADMIN_REQUESTS_PER_MINUTE)
        request.app.state.admin_rate_limiter = limiter
    client = request.client.host if request.client else UNKNOWN_CLIENT
    if cast(RateLimiter, limiter).hit(client) is not None:
        raise HTTPException(status_code=429, detail="rate limit exceeded")


async def require_admin_key(
    request: Request,
    x_admin_key: Annotated[str | None, Header(alias=ADMIN_KEY_HEADER)] = None,
) -> None:
    settings = getattr(request.app.state, "app_settings", None)
    expected = settings.agentgate_admin_key if isinstance(settings, AppSettings) else None
    if expected is None or not expected.get_secret_value():
        raise HTTPException(status_code=503, detail="run trigger is disabled on this server")
    supplied = (x_admin_key or "").encode("utf-8")
    if not hmac.compare_digest(supplied, expected.get_secret_value().encode("utf-8")):
        raise HTTPException(
            status_code=401,
            detail="invalid or missing admin key",
            headers={"WWW-Authenticate": ADMIN_KEY_HEADER},
        )


@router.post(
    "/runs",
    status_code=202,
    response_model=RunAccepted,
    responses={401: {}, 409: {}, 429: {}, 503: {}},
    dependencies=[Depends(admin_rate_limit), Depends(require_admin_key)],
)
async def start_run(
    body: RunRequest,
    launcher: RunLauncher = Depends(get_launcher),  # noqa: B008
) -> RunAccepted:
    """Score the deployed checkout on one suite (admin key; about $2 for a full golden run)."""
    sha = await asyncio.to_thread(git_sha, launcher.repo)
    if sha == "unknown":
        # A run nobody can trace to a commit breaks the provenance rule (CLAUDE.md).
        raise HTTPException(status_code=503, detail="no git checkout or AGENTGATE_GIT_SHA")
    run_id = await launcher.start(suite=body.suite, limit=body.limit)
    if run_id is None:
        raise HTTPException(status_code=409, detail=f"run {launcher.current_run_id} is still going")
    logger.info("admin.run_started", extra={"run_id": run_id, "suite": body.suite})
    return RunAccepted(run_id=run_id, suite=body.suite, status_url=f"/api/runs/{run_id}")
