"""The HTTP adapter (docs/http-adapter.md): every test uses httpx.MockTransport, no network."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from agentgate.adapters.base import OUTPUT_PREVIEW_CHARS, AgentAdapter, Case, RunContext
from agentgate.adapters.http import AgentStartupError, HttpAdapter, build_http_adapter
from agentgate.adapters.http_config import HttpAgentConfig
from agentgate.config import ConfigError
from agentgate.runner import INFRA_ERROR_KINDS

Handler = Callable[[httpx.Request], httpx.Response]

CASE = Case(id="c1", category="factual", input="What is Northwind?", expected_answer="A cloud.")
CTX = RunContext(eval_run_id="run-1", repeat_idx=2, attempt=1)
VERSION_BODY = {"name": "acme-agent", "model": "acme/model-1", "version": "7", "config": {"k": 3}}


def _cfg(**overrides: Any) -> HttpAgentConfig:
    raw: dict[str, Any] = {
        "url": "http://agent.test/run",
        "version_url": "http://agent.test/version",
    }
    raw.update(overrides)
    return HttpAgentConfig.model_validate(raw)


def _handler(
    run: Callable[[httpx.Request], httpx.Response] | None = None,
    version: dict[str, Any] | None = None,
    seen: list[httpx.Request] | None = None,
) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path == "/version":
            return httpx.Response(200, json=VERSION_BODY if version is None else version)
        if run is None:
            return httpx.Response(200, json={"final_answer": "ok"})
        return run(request)

    return handle


def _adapter(
    handler: Handler, cfg: HttpAgentConfig | None = None, root: Path | None = None
) -> HttpAdapter:
    return HttpAdapter(
        cfg or _cfg(),
        root=root or Path("."),
        pool_max_size=4,
        transport=httpx.MockTransport(handler),
    )


async def _run(handler: Handler, cfg: HttpAgentConfig | None = None) -> Any:
    async with _adapter(handler, cfg) as adapter:
        version = adapter.load_version("HEAD")
        return await adapter.run(CASE, version, CTX)


def _reply(body: Any, status: int = 200) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _req: httpx.Response(status, json=body)


# --- protocol and version -------------------------------------------------------------------


def test_satisfies_the_protocol() -> None:
    adapter = build_http_adapter(_cfg(), root=Path("."), pool_max_size=2)
    assert isinstance(adapter, AgentAdapter)


def test_factory_needs_the_http_block() -> None:
    with pytest.raises(ConfigError, match="agent.http"):
        build_http_adapter(None, root=Path("."), pool_max_size=2)


async def test_load_version_from_the_version_endpoint(tmp_path: Path) -> None:
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "main.py").write_text("print('hi')\n")
    cfg = _cfg(code_paths=["agent/"])
    async with _adapter(_handler(), cfg, tmp_path) as adapter:
        v = adapter.load_version("HEAD")
    assert len(v.version_id) == 16
    int(v.version_id, 16)
    assert v.model == "acme/model-1"
    assert v.temperature == "default"
    assert v.prompt_hashes == {}
    assert v.tool_config == {"k": 3}
    assert v.retrieval_config == {}
    assert v.code_hash is not None and len(v.code_hash) == 64


async def test_retrieval_config_is_split_out_of_config() -> None:
    body = {"config": {"tools": ["search"], "retrieval": {"k": 5}}}
    async with _adapter(_handler(version=body)) as adapter:
        v = adapter.load_version("HEAD")
    assert v.tool_config == {"tools": ["search"]}
    assert v.retrieval_config == {"k": 5}


async def _version_id(tmp_path: Path, body: dict[str, Any] | None = None, **cfg: Any) -> str:
    async with _adapter(_handler(version=body), _cfg(**cfg), tmp_path) as adapter:
        return adapter.load_version("HEAD").version_id


async def test_version_id_is_deterministic_and_tracks_every_input(tmp_path: Path) -> None:
    (tmp_path / "agent").mkdir()
    src = tmp_path / "agent" / "main.py"
    src.write_text("a = 1\n")
    base = await _version_id(tmp_path, code_paths=["agent"])
    assert base == await _version_id(tmp_path, code_paths=["agent"])
    # The /version response, the static label and the code all move the id.
    assert base != await _version_id(
        tmp_path, {**VERSION_BODY, "model": "acme/2"}, code_paths=["agent"]
    )
    assert base != await _version_id(tmp_path, code_paths=["agent"], version="label-2")
    src.write_text("a = 2\n")
    assert base != await _version_id(tmp_path, code_paths=["agent"])


async def test_static_version_label_without_endpoint(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    cfg = HttpAgentConfig(url="http://agent.test/run", version="v1", model="cfg/model")
    async with _adapter(_handler(seen=seen), cfg, tmp_path) as adapter:
        v = adapter.load_version("HEAD")
    assert seen == []
    assert v.model == "cfg/model"
    assert v.tool_config == {}
    cfg2 = HttpAgentConfig(url="http://agent.test/run", version="v2")
    async with _adapter(_handler(), cfg2, tmp_path) as adapter:
        v2 = adapter.load_version("HEAD")
    assert v2.model == "unknown"
    assert v2.version_id != v.version_id


async def test_model_falls_back_to_config_when_endpoint_has_none() -> None:
    cfg = _cfg(model="cfg/model")
    async with _adapter(_handler(version={"name": "x"}), cfg) as adapter:
        assert adapter.load_version("HEAD").model == "cfg/model"


async def test_an_id_from_the_agent_is_not_trusted() -> None:
    async with _adapter(_handler(version={"version_id": "deadbeefdeadbeef"})) as adapter:
        assert adapter.load_version("HEAD").version_id != "deadbeefdeadbeef"


def test_load_version_needs_async_with() -> None:
    with pytest.raises(RuntimeError, match="async with"):
        _adapter(_handler()).load_version("HEAD")


async def test_load_version_scores_only_the_current_tree() -> None:
    async with _adapter(_handler()) as adapter:
        with pytest.raises(ValueError, match="main"):
            adapter.load_version("main")


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={"detail": "SECRET-BODY"}),
        httpx.Response(200, content=b"not json SECRET-BODY"),
        httpx.Response(200, json=["SECRET-BODY"]),
        httpx.Response(200, json={"model": 5}),
    ],
)
async def test_bad_version_endpoint_fails_startup(response: httpx.Response) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return response

    with pytest.raises(AgentStartupError) as info:
        async with _adapter(handle):
            pass
    assert "SECRET-BODY" not in str(info.value)


async def test_unreachable_version_endpoint_fails_startup() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(AgentStartupError, match="version"):
        async with _adapter(handle):
            pass


# --- code hash ------------------------------------------------------------------------------


async def test_code_hash_skips_git_pycache_and_escaping_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    root = tmp_path / "repo"
    (root / "agent" / ".git").mkdir(parents=True)
    (root / "agent" / "__pycache__").mkdir()
    (root / "agent" / "main.py").write_text("x = 1\n")
    (root / "shared.txt").write_text("shared")
    base = await _version_id(root, code_paths=["agent"])

    (root / "agent" / ".git" / "HEAD").write_text("ref: refs/heads/main")
    (root / "agent" / "__pycache__" / "main.cpython-312.pyc").write_bytes(b"\0\1")
    (root / "agent" / "escape.txt").symlink_to(outside)
    assert base == await _version_id(root, code_paths=["agent"])

    (root / "agent" / "inside.txt").symlink_to(root / "shared.txt")
    assert base != await _version_id(root, code_paths=["agent"])


async def test_code_hash_is_order_independent(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b.py").write_text("b")
    (tmp_path / "a" / "x.py").write_text("x")
    assert await _version_id(tmp_path, code_paths=["a", "b.py"]) == await _version_id(
        tmp_path, code_paths=["b.py", "a/"]
    )


async def test_missing_code_path_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="nope"):
        await _version_id(tmp_path, code_paths=["nope"])


async def test_code_path_symlink_out_of_the_tree_is_a_config_error(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "agent").symlink_to(tmp_path)
    with pytest.raises(ConfigError, match="outside"):
        await _version_id(root, code_paths=["agent"])


# --- run: success ---------------------------------------------------------------------------


async def test_run_sends_the_contract_request() -> None:
    seen: list[httpx.Request] = []
    await _run(_handler(seen=seen))
    post = next(r for r in seen if r.method == "POST")
    assert post.url == httpx.URL("http://agent.test/run")
    assert json.loads(post.content) == {
        "input": CASE.input,
        "case_id": "c1",
        "session_id": "eval-run-1-c1-r2-a1",
        "run_id": "run-1",
        "repeat_idx": 2,
        "attempt": 1,
    }


async def test_full_response_maps_onto_the_trajectory() -> None:
    body = {
        "final_answer": "Northwind is a cloud.",
        "tool_calls": [
            {
                "name": "search_kb",
                "args": {"q": "northwind"},
                "status": "ok",
                "output": "x" * 2000,
                "latency_ms": 12.5,
                "doc_ids": ["d1", "d2"],
            },
            {"name": "calculator"},
        ],
        "retrieved_doc_ids": ["d2"],
        "retrieved_context": ["Northwind is a cloud."],
        "steps": 3,
        "tokens_in": 100,
        "tokens_out": 20,
        "cost_usd": 0.0012,
        "latency_ms": 999999,
        "surprise": {"ignored": True},
    }
    t = await _run(_handler(_reply(body)))
    assert t.final_answer == "Northwind is a cloud."
    assert t.session_id == "eval-run-1-c1-r2-a1"
    assert t.error is None
    search, calc = t.tool_calls
    assert search.args == {"q": "northwind"}
    assert search.doc_ids == ["d1", "d2"]
    assert search.latency_ms == 12.5
    assert len(search.output_preview) == OUTPUT_PREVIEW_CHARS
    assert (calc.args, calc.status, calc.output_preview, calc.latency_ms, calc.doc_ids) == (
        {},
        "ok",
        "",
        0.0,
        [],
    )
    assert t.retrieved_doc_ids == ["d2"]
    assert t.retrieved_context == ["Northwind is a cloud."]
    assert (t.steps, t.tokens_in, t.tokens_out, t.cost_usd) == (3, 100, 20, 0.0012)
    # Latency is AgentGate's own wall time, never the agent's claim.
    assert 0 < t.latency_ms < 999999


async def test_minimal_response() -> None:
    t = await _run(_handler(_reply({"final_answer": None})))
    assert t.final_answer is None
    assert t.error is None
    assert t.tool_calls == []
    assert t.cost_usd == 0.0


async def test_null_cost_means_zero() -> None:
    t = await _run(_handler(_reply({"final_answer": "a", "cost_usd": None})))
    assert t.cost_usd == 0.0


async def test_retrieved_doc_ids_default_to_the_tool_calls() -> None:
    body = {
        "final_answer": "a",
        "tool_calls": [
            {"name": "search", "doc_ids": ["d1", "d2"]},
            {"name": "search", "doc_ids": ["d2", "d3"]},
        ],
    }
    t = await _run(_handler(_reply(body)))
    assert t.retrieved_doc_ids == ["d1", "d2", "d3"]


async def test_run_rejects_a_different_version() -> None:
    async with _adapter(_handler()) as adapter:
        v = adapter.load_version("HEAD")
        other = v.model_copy(update={"version_id": "0" * 16})
        with pytest.raises(ValueError, match="different agent version"):
            await adapter.run(CASE, other, CTX)


# --- run: errors ----------------------------------------------------------------------------


@pytest.mark.parametrize("status", [400, 404, 429, 500, 502, 503, 201])
async def test_non_200_is_an_infra_error(status: int) -> None:
    t = await _run(_handler(_reply({"detail": "SECRET-BODY"}, status)))
    assert t.error is not None
    assert t.error.kind == "internal_error"
    assert str(status) in t.error.message
    assert "SECRET-BODY" not in t.error.message
    assert t.latency_ms > 0


@pytest.mark.parametrize(
    "exc",
    [httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.PoolTimeout],
)
async def test_connect_errors_and_timeouts_are_timeout(exc: type[httpx.TransportError]) -> None:
    def run(request: httpx.Request) -> httpx.Response:
        raise exc("boom", request=request)

    t = await _run(_handler(run))
    assert t.error is not None and t.error.kind == "timeout"
    assert t.error.kind in INFRA_ERROR_KINDS


async def test_other_transport_errors_are_internal() -> None:
    def run(request: httpx.Request) -> httpx.Response:
        raise httpx.RemoteProtocolError("bad framing", request=request)

    t = await _run(_handler(run))
    assert t.error is not None and t.error.kind == "internal_error"


@pytest.mark.parametrize(
    "content",
    [
        b"not json SECRET-BODY",
        b'["SECRET-BODY"]',
        b'{"tool_calls": []}',
        b'{"final_answer": "a", "tool_calls": [{"args": {}}]}',
        b'{"final_answer": "a", "tool_calls": [{"name": "x", "status": "SECRET-BODY"}]}',
        b'{"final_answer": "a", "tokens_in": -1}',
        b'{"final_answer": "a", "error": "SECRET-BODY"}',
        b"\xff\xfe",
    ],
)
async def test_invalid_body_is_an_infra_error(content: bytes) -> None:
    t = await _run(_handler(lambda _r: httpx.Response(200, content=content)))
    assert t.error is not None
    assert t.error.kind == "internal_error"
    assert "SECRET-BODY" not in t.error.message


async def test_oversized_body_by_content_length() -> None:
    cfg = _cfg(max_response_bytes=1024)
    body = {"final_answer": "x" * 5000}
    t = await _run(_handler(_reply(body)), cfg)
    assert t.error is not None and t.error.kind == "internal_error"
    assert "1024" in t.error.message


async def test_oversized_streamed_body_stops_reading() -> None:
    chunks_read = 0

    async def stream() -> AsyncIterator[bytes]:
        nonlocal chunks_read
        yield b'{"final_answer": "'
        for _ in range(1000):
            chunks_read += 1
            yield b"x" * 512

    cfg = _cfg(max_response_bytes=2048)
    t = await _run(_handler(lambda _r: httpx.Response(200, content=stream())), cfg)
    assert t.error is not None and t.error.kind == "internal_error"
    assert chunks_read < 10


@pytest.mark.parametrize(
    "kind", ["step_limit", "token_budget", "tool_error", "llm_error", "timeout", "internal_error"]
)
async def test_agent_error_kinds_pass_through(kind: str) -> None:
    body = {"final_answer": None, "tokens_in": 5, "error": {"kind": kind, "message": "it broke"}}
    t = await _run(_handler(_reply(body)))
    assert t.error is not None
    assert t.error.kind == kind
    assert t.error.message == "it broke"
    assert t.tokens_in == 5


async def test_unknown_error_kind_is_internal() -> None:
    body = {"final_answer": None, "error": {"kind": "meltdown", "message": "m"}}
    t = await _run(_handler(_reply(body)))
    assert t.error is not None and t.error.kind == "internal_error"
    assert "meltdown" in t.error.message


async def test_agent_error_message_is_bounded_and_sanitized() -> None:
    body = {
        "final_answer": None,
        "error": {"kind": "tool_error", "message": "a\x00\x1b[31m" + "b" * 5000},
    }
    t = await _run(_handler(_reply(body)))
    assert t.error is not None
    assert len(t.error.message) <= 300
    assert "\x00" not in t.error.message and "\x1b" not in t.error.message


async def test_error_without_message() -> None:
    t = await _run(_handler(_reply({"final_answer": None, "error": {"kind": "step_limit"}})))
    assert t.error is not None and t.error.kind == "step_limit"


# --- auth headers ---------------------------------------------------------------------------


async def test_headers_come_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("AGENT_AUTH_HEADER", "Bearer s3cr3t-token")
    seen: list[httpx.Request] = []
    cfg = _cfg(headers_from_env={"Authorization": "AGENT_AUTH_HEADER"})
    caplog.set_level(logging.DEBUG)
    t = await _run(_handler(_reply({"detail": "x"}, 500), seen=seen), cfg)
    assert t.error is not None
    assert all(r.headers["Authorization"] == "Bearer s3cr3t-token" for r in seen)
    assert "s3cr3t-token" not in caplog.text
    assert "s3cr3t-token" not in t.error.message


async def test_missing_header_env_var_is_a_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_AUTH_HEADER", raising=False)
    cfg = _cfg(headers_from_env={"Authorization": "AGENT_AUTH_HEADER"})
    with pytest.raises(ConfigError, match="AGENT_AUTH_HEADER"):
        async with _adapter(_handler(), cfg):
            pass


async def test_adapter_cannot_be_opened_twice() -> None:
    adapter = _adapter(_handler())
    async with adapter:
        with pytest.raises(RuntimeError, match="already open"):
            await adapter.__aenter__()


async def test_client_pool_is_sized_from_pool_max_size() -> None:
    adapter = HttpAdapter(
        _cfg(), root=Path("."), pool_max_size=7, transport=httpx.MockTransport(_handler())
    )
    assert adapter.limits.max_connections == 7
