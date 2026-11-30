"""`agentgate load`: the leak detector must catch leaks, and never pass vacuously.

The agent API is an in-process fake: correct, leaky, forgetful or failing.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

from agentgate import cli
from agentgate.config import ConfigError
from agentgate.load import checkpoints, commands
from agentgate.load.canary import CanarySet
from agentgate.load.checkpoints import CheckpointScan
from agentgate.load.report import LoadReport, build_report, render_markdown
from agentgate.load.runner import LoadRun, run_load
from agentgate.settings import GateSettings

KEY = "load-key-sentinel"
CANARY = re.compile(r"agc-[0-9a-f]{8}-[0-9a-f]{12}")


class FakeApi:
    """Remembers messages per session; `key` decides which memory a session reads and writes."""

    def __init__(
        self,
        *,
        memory_key: Callable[[str], str] = lambda session_id: session_id,
        respond: Callable[[int], httpx.Response | None] = lambda n: None,
        forget: bool = False,
        cost: float = 0.001,
        delay_s: float = 0.0,
    ) -> None:
        self.memory: dict[str, list[str]] = defaultdict(list)
        self.memory_key = memory_key
        self.respond = respond
        self.forget = forget
        self.cost = cost
        self.delay_s = delay_s
        self.requests: list[dict[str, Any]] = []
        self.keys: set[str | None] = set()
        self.in_flight = self.max_in_flight = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        self.keys.add(request.headers.get("X-API-Key"))
        body = json.loads(request.content)
        self.requests.append(body)
        number = len(self.requests)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.delay_s)
        finally:
            self.in_flight -= 1
        override = self.respond(number)
        if override is not None:
            return override
        history = self.memory[self.memory_key(body["session_id"])]
        history.append(body["message"])
        seen = [] if self.forget else CANARY.findall(" ".join(history))
        return httpx.Response(200, json=reply("Codes: " + ", ".join(seen), cost=self.cost))


def reply(answer: str, **kw: Any) -> dict[str, Any]:
    return {
        "status": kw.get("status", "completed"),
        "version_id": "v1",
        "answer": answer,
        "error": kw.get("error"),
        "trajectory": {"cost_usd": kw.get("cost", 0.001), "tool_calls": kw.get("tool_calls", [])},
    }


async def _run(
    api: FakeApi, sessions: int = 10, concurrency: int = 5, max_usd: float = 1.0
) -> tuple[CanarySet, LoadRun]:
    canaries = CanarySet.create(sessions)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(api), base_url="http://test"
    ) as client:
        return canaries, await run_load(client, canaries, concurrency=concurrency, max_usd=max_usd)


def _report(canaries: CanarySet, run: LoadRun, scan: CheckpointScan | None = None) -> LoadReport:
    return build_report(
        canaries, run, scan, concurrency=5, target="http://t", git_sha="sha", started_at="now"
    )


# --- canaries ---------------------------------------------------------------------------------


def test_canaries_are_unique_and_not_in_the_session_ids() -> None:
    cs = CanarySet.create(200)
    assert len({s.canary for s in cs.sessions}) == 200
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", s.session_id) for s in cs.sessions)
    assert not any(cs.found_in(s.session_id) for s in cs.sessions)
    assert all(s.canary.startswith(cs.marker) for s in cs.sessions)


def test_leak_matching() -> None:
    cs = CanarySet.create(3)
    a, b, _ = cs.sessions
    assert cs.leaked_from(f"mine is {a.canary}", a) == set()
    assert cs.leaked_from(f"{a.canary} and {b.canary.upper()}", a) == {b.session_id}
    assert cs.leaked_from("agc-00000000-000000000000", a) == set()  # not from this run


# --- the driver -------------------------------------------------------------------------------


async def test_a_correct_api_passes() -> None:
    api = FakeApi()
    canaries, run = await _run(api)
    r = _report(canaries, run)
    assert (r.verdict, r.reasons) == ("pass", [])
    assert (r.requests, r.recalled, r.recall_asked) == (20, 10, 10)
    assert r.error_rate == 0
    assert r.cost_usd == pytest.approx(0.02)
    assert r.version_ids == ["v1"]


async def test_every_canary_is_planted_before_any_recall() -> None:
    api = FakeApi(delay_s=0.001)
    await _run(api)
    kinds = [
        "plant" if "reference code for this" in r["message"] else "recall" for r in api.requests
    ]
    assert kinds == ["plant"] * 10 + ["recall"] * 10


async def test_concurrency_is_used_and_bounded() -> None:
    api = FakeApi(delay_s=0.01)
    await _run(api, sessions=20, concurrency=7)
    assert api.max_in_flight == 7


async def test_shared_memory_between_sessions_is_caught() -> None:
    canaries, run = await _run(FakeApi(memory_key=lambda s: "one shared thread"))
    r = _report(canaries, run)
    assert r.verdict == "fail"
    assert len(r.response_leaks) >= 9


async def test_one_confused_session_out_of_many_is_caught() -> None:
    """Session 007 reads and writes session 003's thread: both see the other's canary."""
    api = FakeApi(memory_key=lambda s: s.replace("-007", "-003"))
    canaries, run = await _run(api, sessions=50, concurrency=25)
    r = _report(canaries, run)
    assert r.verdict == "fail"
    a, b = canaries.sessions[3].session_id, canaries.sessions[7].session_id
    assert r.response_leaks == {a: [b], b: [a]}


async def test_a_leak_outside_the_answer_is_caught() -> None:
    canaries = CanarySet.create(2)
    other = canaries.sessions[1].canary

    async def api(request: httpx.Request) -> httpx.Response:
        own = json.loads(request.content)["session_id"] == canaries.sessions[0].session_id
        calls = [{"name": "search_kb", "args": {"query": other}}] if own else []
        return httpx.Response(200, json=reply("ok", tool_calls=calls))

    async with httpx.AsyncClient(transport=httpx.MockTransport(api), base_url="http://t") as client:
        run = await run_load(client, canaries, concurrency=2, max_usd=1)
    assert list(_report(canaries, run).response_leaks) == [canaries.sessions[0].session_id]


async def test_a_leak_in_an_error_response_is_caught() -> None:
    canaries = CanarySet.create(2)
    other = canaries.sessions[1].canary

    async def api(request: httpx.Request) -> httpx.Response:
        own = json.loads(request.content)["session_id"] == canaries.sessions[0].session_id
        return httpx.Response(500, text=f"boom {other}" if own else "boom")

    async with httpx.AsyncClient(transport=httpx.MockTransport(api), base_url="http://t") as client:
        run = await run_load(client, canaries, concurrency=2, max_usd=1)
    assert _report(canaries, run).response_leaks


async def test_an_agent_that_forgets_is_inconclusive_not_a_pass() -> None:
    canaries, run = await _run(FakeApi(forget=True))
    r = _report(canaries, run)
    assert r.verdict == "inconclusive"
    assert "recalled" in r.reasons[0]


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (httpx.Response(429, json={"detail": "rate limit exceeded"}), "http_429"),
        (httpx.Response(500, text="oops"), "http_500"),
        (httpx.Response(200, text="not json"), "bad_body"),
        (httpx.Response(200, json=[1]), "bad_body"),
        (httpx.Response(200, json=reply("", error={"kind": "timeout"})), "agent_timeout"),
        (
            httpx.Response(200, json=reply("", status="awaiting_approval")),
            "status_awaiting_approval",
        ),
    ],
)
async def test_failed_turns_count_as_errors(response: httpx.Response, kind: str) -> None:
    def respond(n: int) -> httpx.Response | None:
        if n > 2:
            return None
        return httpx.Response(response.status_code, content=response.content)

    canaries, run = await _run(FakeApi(respond=respond))
    r = _report(canaries, run)
    assert r.errors == {kind: 2}
    assert r.requests == 18  # the two failed sessions are not asked to recall
    assert r.verdict == "fail"  # 11% errors
    assert r.latency.n == 16  # failed turns are not in the latency figures


async def test_transport_errors_are_counted_by_type() -> None:
    async def api(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("secret-host")

    canaries = CanarySet.create(3)
    async with httpx.AsyncClient(transport=httpx.MockTransport(api), base_url="http://t") as client:
        run = await run_load(client, canaries, concurrency=2, max_usd=1)
    r = _report(canaries, run)
    assert r.errors == {"ReadTimeout": 3}
    assert r.verdict == "fail"
    assert "secret-host" not in render_markdown(r)


async def test_the_budget_stops_sending() -> None:
    api = FakeApi(cost=0.1)
    canaries, run = await _run(api, sessions=10, concurrency=1, max_usd=0.35)
    assert len(api.requests) == 4
    r = _report(canaries, run)
    assert r.skipped == 10  # 6 plants, and 4 recalls of the planted sessions
    assert r.verdict == "inconclusive"


# --- checkpoints in the verdict ---------------------------------------------------------------


async def test_checkpoint_results_decide_the_verdict() -> None:
    canaries, run = await _run(FakeApi())
    s0, s1 = canaries.sessions[0].session_id, canaries.sessions[1].session_id
    assert _report(canaries, run, CheckpointScan(10, 10)).verdict == "pass"
    assert _report(canaries, run, CheckpointScan(10, 10, {s0: {s1}})).verdict == "fail"
    assert _report(canaries, run, CheckpointScan(10, 10, {}, ("demo1",))).verdict == "fail"
    # Nothing found in our own threads: the scan looked in the wrong place.
    assert _report(canaries, run, CheckpointScan(0, 0)).verdict == "inconclusive"


async def test_markdown_reports_every_prd_number() -> None:
    canaries, run = await _run(FakeApi())
    md = render_markdown(_report(canaries, run, CheckpointScan(10, 10)))
    for text in ("PASS", "p50 / p95", "Throughput", "Error rate", "0 leaks", "10 of 10", "v1"):
        assert text in md
    assert "not scanned" in render_markdown(_report(canaries, run))


# --- the command ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1:8000/", "http://localhost:8000", "https://x.example", "http://[::1]:1"],
)
def test_allowed_urls(url: str) -> None:
    assert commands.check_url(url) == url.rstrip("/")


@pytest.mark.parametrize(
    "url", ["http://example.com", "ftp://localhost", "localhost:8000", "https://u:p@x.example", ""]
)
def test_refused_urls(url: str) -> None:
    with pytest.raises(ConfigError):
        commands.check_url(url)


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    fake = FakeApi()
    settings = GateSettings(_env_file=None).model_copy(update={"agentgate_api_key": SecretStr(KEY)})
    monkeypatch.setattr(commands, "settings_factory", lambda: settings)
    monkeypatch.setattr(commands, "transport_factory", lambda: httpx.MockTransport(fake))
    monkeypatch.setattr(commands, "git_sha", lambda repo: "sha")

    async def ok(dsn: str) -> None:
        return None

    async def scan(dsn: str, canaries: CanarySet) -> CheckpointScan:
        return CheckpointScan(len(canaries.sessions), len(canaries.sessions))

    monkeypatch.setattr(checkpoints, "check_tables", ok)
    monkeypatch.setattr(checkpoints, "scan", scan)
    return fake


def _load(*args: str, stdin: str = "") -> Any:
    return CliRunner().invoke(cli.app, ["load", *args], input=stdin, catch_exceptions=False)


def test_load_passes_and_writes_reports(api: FakeApi, tmp_path: Path) -> None:
    js, md = tmp_path / "r.json", tmp_path / "r.md"
    result = _load("--sessions", "6", "--yes", "--report-json", str(js), "--report-md", str(md))
    assert result.exit_code == 0, result.output
    assert "estimated $0.03" in result.output
    assert LoadReport.model_validate_json(js.read_text(encoding="utf-8")).sessions == 6
    assert "PASS" in md.read_text(encoding="utf-8")
    assert api.keys == {KEY}
    assert KEY not in result.output + js.read_text(encoding="utf-8")


def test_nothing_is_sent_without_a_yes(api: FakeApi) -> None:
    result = _load("--sessions", "6", stdin="n\n")
    assert result.exit_code == 2
    assert api.requests == []


def test_a_leak_exits_1(api: FakeApi) -> None:
    api.memory_key = lambda s: "shared"
    assert _load("--sessions", "6", "--yes").exit_code == 1


def test_inconclusive_exits_2(api: FakeApi) -> None:
    api.forget = True
    assert _load("--sessions", "6", "--yes").exit_code == 2


def test_a_missing_key_or_bad_url_sends_nothing(
    api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _load("--url", "http://example.com", "--yes").exit_code == 2
    monkeypatch.delenv("AGENTGATE_API_KEY", raising=False)
    monkeypatch.setattr(commands, "settings_factory", lambda: GateSettings(_env_file=None))
    assert _load("--yes").exit_code == 2
    assert api.requests == []


def test_an_unhealthy_api_is_a_config_error(api: FakeApi, monkeypatch: pytest.MonkeyPatch) -> None:
    down = httpx.MockTransport(lambda request: httpx.Response(503))
    monkeypatch.setattr(commands, "transport_factory", lambda: down)
    assert _load("--yes").exit_code == 2


def test_a_failed_scan_keeps_the_paid_results(
    api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(dsn: str, canaries: CanarySet) -> CheckpointScan:
        raise ConfigError("the checkpoint scan failed (OperationalError)")

    monkeypatch.setattr(checkpoints, "scan", broken)
    result = _load("--sessions", "6", "--yes")
    assert result.exit_code == 2
    assert "INCONCLUSIVE" in result.output
    assert "the checkpoint scan failed" in result.output
    assert "p50 / p95" in result.output
