"""AgentAdapter for any agent behind HTTP (contract: docs/http-adapter.md).

- One POST per case-run; AgentGate measures the latency itself.
- Infra failures (connect error, timeout, non-200, an unreadable or oversized body) become
  `timeout` / `internal_error` trajectories, which the runner retries and never scores.
- The version id is computed here from the /version response, the config's label and a content
  hash of `code_paths`: an id sent by the agent is never trusted.
- With `command`, AgentGate starts the agent on a free loopback port and stops it afterwards.
- Response bodies, header values and the agent's stderr only reach messages as short, sanitized
  excerpts; auth headers are never logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import signal
import socket
import time
from collections import deque
from pathlib import Path
from typing import Any, Self, get_args

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agentgate.adapters.base import (
    OUTPUT_PREVIEW_CHARS,
    AgentError,
    AgentErrorKind,
    AgentVersion,
    Case,
    RunContext,
    ToolCallRecord,
    ToolCallStatus,
    Trajectory,
)
from agentgate.adapters.http_config import PORT_PLACEHOLDER, HttpAgentConfig
from agentgate.config import ConfigError

logger = logging.getLogger(__name__)

CURRENT_REFS = frozenset({"HEAD", ".", "working"})
VERSION_ID_CHARS = 16
TEMPERATURE = "default"
MESSAGE_CHARS = 200
STDERR_LINES = 20
STDERR_LINE_CHARS = 300
READY_POLL_S = 0.1
SKIP_DIRS = frozenset({".git", "__pycache__"})
_KINDS: frozenset[str] = frozenset(get_args(AgentErrorKind))


class AgentStartupError(RuntimeError):
    """The HTTP agent could not be started or its version could not be read."""


class _Failure(Exception):
    def __init__(self, kind: AgentErrorKind, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.kind: AgentErrorKind = kind
        self.message = message
        self.status = status


class _ToolCall(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1)
    args: dict[str, Any] = Field(default_factory=dict)
    status: ToolCallStatus = "ok"
    output: str | None = None
    latency_ms: float = Field(default=0.0, ge=0)
    doc_ids: list[str] = Field(default_factory=list)


class _Error(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: str
    message: str | None = None


class _Response(BaseModel):
    model_config = ConfigDict(extra="ignore")

    final_answer: str | None
    tool_calls: list[_ToolCall] = Field(default_factory=list)
    retrieved_doc_ids: list[str] = Field(default_factory=list)
    retrieved_context: list[str] = Field(default_factory=list)
    steps: int = Field(default=0, ge=0)
    tokens_in: int = Field(default=0, ge=0)
    tokens_out: int = Field(default=0, ge=0)
    cost_usd: float | None = Field(default=None, ge=0)
    error: _Error | None = None


class _VersionInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    model: str | None = None
    version: str | None = None
    config: dict[str, Any] | None = None


def canonical_hash(value: Any) -> str:
    blob = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# code_paths are hashed on every run: cap them so `["."]` over a big tree fails clearly.
MAX_CODE_BYTES = 64 << 20


def clean(text: str, limit: int = MESSAGE_CHARS) -> str:
    """Printable, single-line and bounded: safe to put in an error message or a log."""
    flat = "".join(ch if ch.isprintable() else " " for ch in text)
    flat = " ".join(flat.split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


def hash_code_paths(root: Path, code_paths: list[str]) -> str:
    """sha256 over (path relative to root, sha256 of bytes) of every file under `code_paths`.

    Skips .git, __pycache__, *.pyc and symlinks that leave the tree; symlinked directories are
    not followed. Deterministic: the order of `code_paths` and of the file system don't matter.
    """
    base = root.resolve()
    files: dict[str, str] = {}
    total = [0]  # bytes hashed so far (a list: mutated inside `add`)

    def add(path: Path) -> None:
        if path.suffix == ".pyc":
            return
        target = path.resolve()
        if not target.is_relative_to(base) or not target.is_file():
            return
        key = path.relative_to(base).as_posix()
        digest = hashlib.sha256()
        with target.open("rb") as f:
            while chunk := f.read(1 << 20):
                total[0] += len(chunk)
                if total[0] > MAX_CODE_BYTES:
                    raise ConfigError(
                        f"agent.http.code_paths cover more than {MAX_CODE_BYTES >> 20} MiB: "
                        "list the agent's own source, not the whole repository"
                    )
                digest.update(chunk)
        files[key] = digest.hexdigest()

    for rel in code_paths:
        start = base / os.path.normpath(rel)
        if not start.exists():
            raise ConfigError(f"agent.http.code_paths: {rel!r} not found under {base}")
        if not start.resolve().is_relative_to(base):
            raise ConfigError(f"agent.http.code_paths: {rel!r} resolves outside the agent's tree")
        if not start.is_dir():
            add(start)
            continue
        for dirpath, dirnames, filenames in os.walk(start, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for name in sorted(filenames):
                add(Path(dirpath) / name)
    return canonical_hash(files)


def _free_port(host: str) -> int:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    bind_host = "127.0.0.1" if host == "localhost" else host
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.bind((bind_host, 0))
        port: int = sock.getsockname()[1]
        return port


def _with_port(value: str, port: int | None) -> str:
    return value if port is None else value.replace(PORT_PLACEHOLDER, str(port))


def _describe(exc: ValidationError) -> str:
    """Where the body is wrong, never what it contained."""
    parts = []
    for err in exc.errors(include_input=False, include_url=False)[:3]:
        loc = ".".join(str(p) for p in err["loc"]) or "(root)"
        parts.append(f"{loc}: {err['msg']}")
    return clean("; ".join(parts), 300)


def _map_error(err: _Error) -> AgentError:
    message = clean(err.message or "")
    if err.kind in _KINDS:
        kind: AgentErrorKind = err.kind  # type: ignore[assignment]
        return AgentError(kind=kind, message=message)
    unknown = clean(err.kind, 40)
    return AgentError(
        kind="internal_error", message=clean(f"agent reported unknown error kind {unknown!r}")
    )


def _trajectory(body: _Response, version_id: str, session_id: str, latency: float) -> Trajectory:
    calls = [
        ToolCallRecord(
            name=c.name,
            args=c.args,
            status=c.status,
            output_preview=(c.output or "")[:OUTPUT_PREVIEW_CHARS],
            latency_ms=c.latency_ms,
            doc_ids=c.doc_ids,
        )
        for c in body.tool_calls
    ]
    if "retrieved_doc_ids" in body.model_fields_set:
        retrieved = body.retrieved_doc_ids
    else:  # Default: every doc the tool calls returned, first occurrence first.
        retrieved = list(dict.fromkeys(d for c in body.tool_calls for d in c.doc_ids))
    return Trajectory(
        version_id=version_id,
        session_id=session_id,
        final_answer=body.final_answer,
        tool_calls=calls,
        retrieved_doc_ids=retrieved,
        retrieved_context=body.retrieved_context,
        steps=body.steps,
        tokens_in=body.tokens_in,
        tokens_out=body.tokens_out,
        cost_usd=body.cost_usd or 0.0,
        latency_ms=latency,
        error=_map_error(body.error) if body.error is not None else None,
    )


class HttpAdapter:
    """Use as `async with HttpAdapter(cfg, root=..., pool_max_size=...) as adapter:`.

    `root` is the version's tree (the config's directory): `code_paths` and `command` run there.
    """

    def __init__(
        self,
        config: HttpAgentConfig,
        *,
        root: Path,
        pool_max_size: int = 5,
        transport: httpx.AsyncBaseTransport | None = None,
        stop_grace_s: float = 5.0,
    ) -> None:
        self._config = config
        self._root = root
        self._limits = httpx.Limits(
            max_connections=pool_max_size, max_keepalive_connections=pool_max_size
        )
        self._transport = transport
        self._stop_grace_s = stop_grace_s
        self._client: httpx.AsyncClient | None = None
        self._version: AgentVersion | None = None
        self._url = config.url
        self._version_url = config.version_url
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr: deque[str] = deque(maxlen=STDERR_LINES)
        self._stderr_task: asyncio.Task[None] | None = None
        self.pid: int | None = None

    @property
    def limits(self) -> httpx.Limits:
        return self._limits

    # --- lifecycle --------------------------------------------------------------------------

    async def __aenter__(self) -> Self:
        if self._client is not None:
            raise RuntimeError("adapter is already open")
        cfg = self._config
        headers = self._headers()
        code_hash = await asyncio.to_thread(hash_code_paths, self._root, cfg.code_paths)
        port = None
        if cfg.command is not None:
            host = httpx.URL(_with_port(cfg.url, 1)).host
            port = _free_port(host)
        self._url = _with_port(cfg.url, port)
        self._version_url = (
            _with_port(cfg.version_url, port) if cfg.version_url is not None else None
        )
        self._client = httpx.AsyncClient(
            transport=self._transport,
            limits=self._limits,
            timeout=httpx.Timeout(cfg.timeout_s),
            headers=headers,
            follow_redirects=False,
            trust_env=False,
        )
        try:
            if cfg.command is not None and port is not None:
                await self._start(cfg.command, port)
            self._version = await self._load(code_hash)
        except BaseException:
            await self._close()
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._close()

    async def _close(self) -> None:
        client, self._client = self._client, None
        try:
            await self._stop()
        finally:
            if client is not None:
                await client.aclose()

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        for header, env in self._config.headers_from_env.items():
            value = os.environ.get(env)
            if not value:
                raise ConfigError(
                    f"agent.http.headers_from_env.{header}: environment variable {env} is not set"
                )
            headers[header] = value
        return headers

    # --- the agent process ------------------------------------------------------------------

    async def _start(self, command: list[str], port: int) -> None:
        argv = [_with_port(arg, port) for arg in command]
        env = {**os.environ, "PORT": str(port)}
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=self._root,
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,  # its own process group: stopped as a whole
            )
        except OSError as exc:
            reason = exc.strerror or type(exc).__name__
            raise AgentStartupError(
                f"cannot start agent command {clean(argv[0], 80)!r}: {reason}"
            ) from None
        self._proc, self.pid = proc, proc.pid
        self._stderr_task = asyncio.create_task(self._drain_stderr(proc))
        logger.info("http_agent.started", extra={"pid": proc.pid, "port": port})
        await self._wait_ready(proc, port)

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        if proc.stderr is None:
            return
        while line := await proc.stderr.readline():
            self._stderr.append(clean(line.decode("utf-8", "replace"), STDERR_LINE_CHARS))

    def _stderr_tail(self) -> str:
        return "\n".join(self._stderr) or "(no stderr output)"

    async def _wait_ready(self, proc: asyncio.subprocess.Process, port: int) -> None:
        deadline = time.monotonic() + self._config.ready_timeout_s
        host = httpx.URL(self._url).host
        while True:
            if proc.returncode is not None:
                if self._stderr_task is not None:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(asyncio.shield(self._stderr_task), 2.0)
                raise AgentStartupError(
                    f"agent command exited with code {proc.returncode} before it was ready; "
                    f"last stderr lines:\n{self._stderr_tail()}"
                )
            if await self._probe(host, port):
                return
            if time.monotonic() >= deadline:
                raise AgentStartupError(
                    f"agent command was not ready within {self._config.ready_timeout_s:g} s; "
                    f"last stderr lines:\n{self._stderr_tail()}"
                )
            await asyncio.sleep(READY_POLL_S)

    async def _probe(self, host: str, port: int) -> bool:
        if self._version_url is not None and self._client is not None:
            try:
                resp = await self._client.get(self._version_url, timeout=1.0)
            except httpx.HTTPError:
                return False
            return resp.status_code == 200
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 1.0)
        except (OSError, TimeoutError):
            return False
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
        return True

    async def _stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            self._signal(proc.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(proc.wait(), self._stop_grace_s)
            except TimeoutError:
                self._signal(proc.pid, signal.SIGKILL)
                await proc.wait()
            # Children left behind by the agent (same group) go too.
            self._signal(proc.pid, signal.SIGKILL)
        finally:
            task, self._stderr_task = self._stderr_task, None
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            logger.info("http_agent.stopped", extra={"pid": proc.pid, "code": proc.returncode})

    @staticmethod
    def _signal(pgid: int, sig: signal.Signals) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, sig)

    # --- HTTP -------------------------------------------------------------------------------

    async def _request(self, method: str, url: str, payload: Any = None) -> bytes:
        """The body of a 200 response, at most max_response_bytes. Raises _Failure."""
        client = self._client
        if client is None:
            raise RuntimeError("use the adapter inside `async with`")
        cap = self._config.max_response_bytes
        too_big = _Failure("internal_error", f"agent response is larger than {cap} bytes")
        try:
            async with asyncio.timeout(self._config.timeout_s):
                async with client.stream(method, url, json=payload) as resp:
                    if resp.status_code != 200:
                        raise _Failure(
                            "internal_error",
                            f"agent returned HTTP {resp.status_code}",
                            resp.status_code,
                        )
                    declared = resp.headers.get("content-length", "")
                    if declared.isdigit() and int(declared) > cap:
                        raise too_big
                    body = bytearray()
                    async for chunk in resp.aiter_bytes():
                        body += chunk
                        if len(body) > cap:
                            raise too_big
                    return bytes(body)
        except (TimeoutError, httpx.TimeoutException):
            raise _Failure(
                "timeout", f"agent did not answer within {self._config.timeout_s:g} s"
            ) from None
        except httpx.ConnectError:
            raise _Failure("timeout", "cannot connect to the agent") from None
        except httpx.HTTPError as exc:
            raise _Failure(
                "internal_error", f"HTTP error talking to the agent ({type(exc).__name__})"
            ) from None

    # --- version ----------------------------------------------------------------------------

    async def _load(self, code_hash: str) -> AgentVersion:
        cfg = self._config
        raw: dict[str, Any] | None = None
        info = _VersionInfo()
        if self._version_url is not None:
            try:
                data = json.loads(await self._request("GET", self._version_url))
            except _Failure as exc:
                raise AgentStartupError(
                    f"cannot read the agent's version endpoint: {exc.message}"
                ) from None
            except ValueError:
                raise AgentStartupError(
                    "the agent's version endpoint did not return JSON"
                ) from None
            if not isinstance(data, dict):
                raise AgentStartupError("the agent's version endpoint must return a JSON object")
            try:
                info = _VersionInfo.model_validate(data)
            except ValidationError as exc:
                raise AgentStartupError(f"invalid version response: {_describe(exc)}") from None
            raw = data
        payload: dict[str, Any] = {"agent": raw, "label": cfg.version, "code_hash": code_hash}
        if cfg.model is not None:
            # Only when set, so ids of configs without a model don't change.
            payload["model"] = cfg.model
        config = dict(info.config or {})
        retrieval = (
            config.pop("retrieval", None) if isinstance(config.get("retrieval"), dict) else None
        )
        return AgentVersion(
            version_id=canonical_hash(payload)[:VERSION_ID_CHARS],
            model=info.model or cfg.model or "unknown",
            temperature=TEMPERATURE,
            prompt_hashes={},
            tool_config=config,
            retrieval_config=retrieval or {},
            code_hash=code_hash,
        )

    def load_version(self, ref: str) -> AgentVersion:
        if self._version is None:
            raise RuntimeError("use the adapter inside `async with`")
        if ref not in CURRENT_REFS:
            raise ValueError(
                f"cannot load {ref!r}: the HTTP adapter scores the agent it was started for; "
                "use `agentgate run --baseline <ref> --candidate <ref>` to gate git refs"
            )
        return self._version

    # --- run --------------------------------------------------------------------------------

    async def run(self, case: Case, version: AgentVersion, ctx: RunContext) -> Trajectory:
        current = self.load_version("HEAD")
        if version.version_id != current.version_id:
            raise ValueError("this adapter was built for a different agent version")
        session = f"eval-{ctx.eval_run_id}-{case.id}-r{ctx.repeat_idx}-a{ctx.attempt}"
        payload = {
            "input": case.input,
            "case_id": case.id,
            "session_id": session,
            "run_id": ctx.eval_run_id,
            "repeat_idx": ctx.repeat_idx,
            "attempt": ctx.attempt,
        }
        start = time.perf_counter()
        try:
            content = await self._request("POST", self._url, payload)
            try:
                data = json.loads(content)
            except ValueError:
                raise _Failure("internal_error", "agent response is not valid JSON") from None
            if not isinstance(data, dict):
                raise _Failure("internal_error", "agent response must be a JSON object")
            try:
                body = _Response.model_validate(data)
            except ValidationError as exc:
                raise _Failure(
                    "internal_error", f"invalid agent response: {_describe(exc)}"
                ) from None
        except _Failure as exc:
            latency = (time.perf_counter() - start) * 1000
            logger.warning(
                "http_agent.request_failed",
                extra={"case_id": case.id, "kind": exc.kind, "status": exc.status},
            )
            return Trajectory(
                version_id=current.version_id,
                session_id=session,
                latency_ms=latency,
                error=AgentError(kind=exc.kind, message=clean(exc.message, 300)),
            )
        latency = (time.perf_counter() - start) * 1000
        return _trajectory(body, current.version_id, session, latency)


def build_http_adapter(
    config: HttpAgentConfig | None, *, root: Path, pool_max_size: int
) -> HttpAdapter:
    """What cli.adapter_factory calls for `agent.adapter: agentgate.adapters.http:HttpAdapter`."""
    if config is None:
        raise ConfigError(
            "agent.http is required when agent.adapter is agentgate.adapters.http:HttpAdapter"
        )
    return HttpAdapter(config, root=root, pool_max_size=pool_max_size)
