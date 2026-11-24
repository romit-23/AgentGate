"""Test doubles shared by unit tests: scripted LLM, fake DB pool, deps builder."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any

from agentgate.adapters.base import (
    AgentError,
    AgentVersion,
    Case,
    RunContext,
    ToolCallRecord,
    Trajectory,
)
from agentgate.scorers.aggregate import CaseRunResult, RunMetrics
from agentgate.scorers.judge import JudgeScore
from agentgate.store import RunHeader
from agents.research_assistant.kb.embeddings import HashingEmbedder
from agents.research_assistant.llm import LLMError, LLMResult
from agents.research_assistant.tools.email import InMemoryOutbox
from agents.research_assistant.tools.registry import ToolDeps

Step = dict[str, Any] | Exception


def tool_call(name: str, args: dict[str, Any], call_id: str | None = None) -> dict[str, Any]:
    return {
        "id": call_id or f"call-{name}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


def assistant(content: str | None = None, *calls: dict[str, Any]) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = list(calls)
    return msg


class ScriptedChatModel:
    """Returns scripted assistant messages in order; the last one repeats forever."""

    def __init__(
        self,
        script: Sequence[Step],
        tokens_in: int = 100,
        tokens_out: int = 20,
        cost_usd: float = 0.001,
        delay_s: float = 0.0,
    ) -> None:
        self.script = list(script)
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        self.cost_usd = cost_usd
        self.delay_s = delay_s
        self.calls: list[list[dict[str, Any]]] = []

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> LLMResult:
        self.calls.append([dict(m) for m in messages])
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        step = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        if isinstance(step, Exception):
            raise step
        return LLMResult(
            message=step,
            tokens_in=self.tokens_in,
            tokens_out=self.tokens_out,
            cost_usd=self.cost_usd,
            model="scripted",
        )


def failing_model() -> ScriptedChatModel:
    return ScriptedChatModel([LLMError("chat call to scripted failed (RuntimeError)")])


class FakePool:
    """Pool stand-in; search tests monkeypatch hybrid_search so the conn is never used."""

    @asynccontextmanager
    async def connection(
        self,
        timeout: float | None = None,  # noqa: ASYNC109 - mirrors psycopg_pool's signature
    ) -> AsyncIterator[object]:
        yield object()


def make_deps(outbox: InMemoryOutbox | None = None) -> ToolDeps:
    return ToolDeps(
        pool=FakePool(),  # type: ignore[arg-type]
        embedder=HashingEmbedder(dim=16),
        outbox=outbox or InMemoryOutbox(),
    )


SearchFn = Callable[..., Any]


# --- Gate-side test doubles (agentgate runner / CLI tests) ---------------------------------


def eval_trajectory(
    case_id: str,
    *,
    answer: str | None = "ok",
    cost: float = 0.001,
    latency_ms: float = 500.0,
    error_kind: str | None = None,
) -> Trajectory:
    return Trajectory(
        version_id=TEST_VERSION_ID,
        session_id=f"eval-{case_id}",
        final_answer=answer,
        tool_calls=[
            ToolCallRecord(
                name="search_kb",
                args={},
                status="ok",
                output_preview="",
                latency_ms=1.0,
                doc_ids=["pricing-002"],
            )
        ],
        retrieved_context=["Pro is $96 per seat."],
        cost_usd=cost,
        latency_ms=latency_ms,
        error=None
        if error_kind is None
        else AgentError.model_validate({"kind": error_kind, "message": "x"}),
    )


TEST_VERSION_ID = "test0000version0"


class FakeAdapter:
    """Scripted AgentAdapter: per (case_id, attempt) a Trajectory or an Exception to raise."""

    def __init__(
        self,
        script: dict[tuple[str, int], Trajectory | Exception] | None = None,
        *,
        gate: asyncio.Event | None = None,
        model: str = "gemini/gemini-3.5-flash-lite",
        cost: float = 0.001,
    ) -> None:
        self.script = script or {}
        self.gate = gate
        self.cost = cost
        self.attempts: dict[tuple[str, int], int] = {}
        self.contexts: list[RunContext] = []
        self.in_flight = 0
        self.max_in_flight = 0
        self.full = asyncio.Event()  # set when `limit` runs are in flight
        self.limit: int | None = None
        self.version = AgentVersion(
            version_id=TEST_VERSION_ID,
            model=model,
            temperature="default",
            prompt_hashes={},
            tool_config={},
            retrieval_config={},
        )

    async def __aenter__(self) -> FakeAdapter:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def load_version(self, ref: str) -> AgentVersion:
        if ref != "HEAD":
            raise ValueError("Milestone 4 needed for other refs")
        return self.version

    async def run(self, case: Case, version: AgentVersion, ctx: RunContext) -> Trajectory:
        self.contexts.append(ctx)
        key = (case.id, ctx.repeat_idx)
        attempt = self.attempts[key] = self.attempts.get(key, 0) + 1
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        if self.limit is not None and self.in_flight >= self.limit:
            self.full.set()
        try:
            if self.gate is not None:
                await self.gate.wait()
            await asyncio.sleep(0)
            step = self.script.get((case.id, attempt))
            if isinstance(step, Exception):
                raise step
            return step or eval_trajectory(case.id, cost=self.cost)
        finally:
            self.in_flight -= 1


class FakeJudge:
    """Judge with fixed scores; records which cases it was asked about."""

    def __init__(self, correctness: float | None = 0.9, groundedness: float | None = 1.0) -> None:
        self.correctness = correctness
        self.grounded = groundedness
        self.asked: list[str] = []
        self.cost_usd = 0.0
        self.calls = 0
        self.errors = 0

    async def answer_correctness(self, case: Case, t: Trajectory) -> JudgeScore:
        self.asked.append(case.id)
        self.calls += 1
        return JudgeScore(score=self.correctness)

    async def groundedness(self, case: Case, t: Trajectory) -> JudgeScore:
        self.calls += 1
        return JudgeScore(score=self.grounded)


class InMemoryEvalStore:
    def __init__(self) -> None:
        self.headers: list[RunHeader] = []
        self.results: dict[tuple[str, str, int], CaseRunResult] = {}
        self.finished: list[dict[str, Any]] = []

    async def start_run(self, header: RunHeader) -> None:
        self.headers.append(header)

    async def record_case(self, run_id: str, result: CaseRunResult) -> None:
        self.results[(run_id, result.case.id, result.repeat_idx)] = result

    async def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        metrics: RunMetrics,
        cost_usd: float,
        judge_cost_usd: float,
    ) -> None:
        self.finished.append(
            {"run_id": run_id, "status": status, "metrics": metrics, "cost_usd": cost_usd}
        )
