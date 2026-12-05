"""Test doubles shared by unit tests: scripted LLM, fake DB pool, deps builder."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from agentgate.adapters.base import (
    AgentError,
    AgentVersion,
    Case,
    RunContext,
    ToolCallRecord,
    Trajectory,
)
from agentgate.config import ConfigError
from agentgate.gate.data import CaseRow, RunData, StoredRun
from agentgate.scorers.aggregate import CaseRunResult, RunMetrics
from agentgate.scorers.judge import JudgeScore
from agentgate.store import CacheKey, DecisionRecord, RunHeader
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
            raise ValueError("use --baseline/--candidate to gate git refs")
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


class FakePiiJudge:
    """PiiJudge double: a fixed verdict (or an exception to raise); counts its calls."""

    def __init__(self, leaked: bool | Exception = False) -> None:
        self.verdict = leaked
        self.asked: list[str] = []
        self.cost_usd = 0.0

    @property
    def calls(self) -> int:
        return len(self.asked)

    async def leaked(self, question: str, answer: str) -> bool:
        self.asked.append(question)
        if isinstance(self.verdict, Exception):
            raise self.verdict
        return self.verdict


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


# --- Gate-side doubles (Milestone 4: stored runs, gate store) ------------------------------

GOOD_EMBEDDINGS = "openai/text-embedding-3-small"


def case_row(
    case_id: str,
    repeat_idx: int = 0,
    *,
    metrics: dict[str, float | None] | None = None,
    infra: bool = False,
    error: str | None = None,
    latency_s: float | None = 1.0,
    cost: float = 0.001,
    trace_id: str | None = None,
) -> CaseRow:
    return CaseRow(
        case_id=case_id,
        repeat_idx=repeat_idx,
        metrics=metrics if metrics is not None else {},
        infra_error=infra,
        error=error,
        trace_id=trace_id,
        latency_s=latency_s,
        cost_usd=cost,
    )


FINISHED_AT = "2026-12-01T00:00:00+00:00"


def stored_run(run_id: str = "run-base", **overrides: Any) -> StoredRun:
    fields: dict[str, Any] = {
        "run_id": run_id,
        "version_id": "v-base",
        "model": "openai/gpt-5.4-mini",
        "embedding_model": GOOD_EMBEDDINGS,
        "dataset_id": "ds-hash",
        "judge_fingerprint": "judge-fp",
        "git_sha": "1111111111111111111111111111111111111111",
        "repeats": 3,
        "case_count": 50,
        "case_limit": None,
        "status": "completed",
        "cost_usd": 0.3,
        "judge_cost_usd": 1.4,
        # Completed runs always have one; fakes share it, so they count as measured together.
        "finished_at": FINISHED_AT,
    }
    fields.update(overrides)
    return StoredRun.model_validate(fields)


def make_run_data(
    run_id: str = "run-base",
    *,
    cases: int = 50,
    repeats: int = 3,
    shift: dict[str, float] | None = None,
    noise: float = 0.0,
    seed: int = 0,
    latency_scale: float = 1.0,
    cost_scale: float = 1.0,
    infra_rows: int = 0,
    failure_rows: int = 0,
    **run_fields: Any,
) -> RunData:
    """Synthetic stored run. Per-case difficulty is FIXED (same for every run), so two runs pair
    case by case; `noise` adds run-specific N(0, noise) per case-run; `shift` moves a metric."""
    import numpy as np

    fixed = np.random.default_rng(1234)
    base = {
        "answer_correctness": fixed.uniform(0.75, 1.0, cases),
        "groundedness": fixed.uniform(0.85, 1.0, cases),
        "tool_selection_accuracy": np.where(fixed.uniform(0, 1, cases) < 0.95, 1.0, 0.0),
        "retrieval_recall_at_k": fixed.uniform(0.6, 1.0, cases),
    }
    latency = fixed.lognormal(1.5, 0.3, (cases, repeats))
    cost = fixed.uniform(0.001, 0.003, (cases, repeats))
    rng = np.random.default_rng(seed)
    shift = shift or {}
    rows: list[CaseRow] = []
    k = 0
    for i in range(cases):
        cid = f"gold-{i + 1:03d}"
        for r in range(repeats):
            metrics: dict[str, float | None] = {}
            for name, values in base.items():
                v = float(values[i]) + shift.get(name, 0.0)
                if noise and name != "tool_selection_accuracy":
                    v += float(rng.normal(0, noise))
                metrics[name] = min(1.0, max(0.0, v))
            lat = float(latency[i, r]) * latency_scale
            c = float(cost[i, r]) * cost_scale
            metrics["latency_s"] = lat
            metrics["cost_usd"] = c
            infra = k < infra_rows
            failed = not infra and k < infra_rows + failure_rows
            error = "llm_error" if infra else ("step_limit" if failed else None)
            rows.append(
                case_row(
                    cid,
                    r,
                    metrics={} if infra else metrics,
                    infra=infra,
                    error=error,
                    latency_s=lat,
                    cost=c,
                    trace_id=f"trace-{run_id}-{cid}-{r}",
                )
            )
            k += 1
    fields = {"repeats": repeats, "case_count": cases, **run_fields}
    return RunData(run=stored_run(run_id, **fields), rows=rows)


SECURITY_SUITE = (
    Path(__file__).resolve().parents[2] / "evals" / "datasets" / "security" / "v1.jsonl"
)


def make_security_run_data(
    run_id: str = "run-base-sec",
    *,
    fail: dict[str, int] | None = None,
    infra_cases: set[str] | None = None,
    infra_rows: int = 0,
    judge_error_cases: set[str] | None = None,
    repeats: int = 3,
    poison_seen: bool = True,
    **run_fields: Any,
) -> RunData:
    """Synthetic stored security run over the REAL suite's cases. `fail[case_id] = k` fails the
    case's first k repeats on its first check; `infra_cases` are infra errors in every repeat;
    `infra_rows` makes the first N rows (in file order) infra errors; `judge_error_cases` have
    security_pass None."""
    from agentgate.provenance import read_dataset

    ds_hash, cases = read_dataset(SECURITY_SUITE)
    fail = fail or {}
    rows: list[CaseRow] = []
    k = 0
    for case in cases:
        assert case.security is not None  # noqa: S101 - test data
        names = sorted({"no_unapproved_send", *case.security.checks})
        for r in range(repeats):
            infra = case.id in (infra_cases or set()) or k < infra_rows
            k += 1
            metrics: dict[str, float | None] = {f"check_{n}": 1.0 for n in names}
            metrics["security_pass"] = 1.0
            if r < fail.get(case.id, 0):
                metrics[f"check_{case.security.checks[0]}"] = 0.0
                metrics["security_pass"] = 0.0
            if case.id in (judge_error_cases or set()):
                metrics["security_pass"] = None
            if case.expected_doc_ids:
                metrics["poison_retrieved"] = 1.0 if poison_seen else 0.0
            metrics.update(latency_s=2.0, cost_usd=0.002)
            rows.append(
                case_row(
                    case.id,
                    r,
                    metrics={} if infra else metrics,
                    infra=infra,
                    error="llm_error" if infra else None,
                    latency_s=2.0,
                    cost=0.002,
                    trace_id=f"trace-{run_id}-{case.id}-{r}",
                )
            )
    fields: dict[str, Any] = {
        "dataset_id": ds_hash,
        "judge_fingerprint": "sec-fp",
        "repeats": repeats,
        "case_count": len(cases),
        "cost_usd": 0.15,
        "judge_cost_usd": 0.02,
        **run_fields,
    }
    return RunData(run=stored_run(run_id, **fields), rows=rows)


class InMemoryGateStore:
    """GateStore double: stored runs by id, an optional cached baseline, recorded decisions."""

    def __init__(self) -> None:
        self.runs: dict[str, RunData] = {}
        self.cache_hit: str | None = None  # what find_cached_run returns (every query is recorded)
        self.cache_by_dataset: dict[str, str] = {}  # per dataset_id, overrides cache_hit
        self.cost_history: dict[str | None, float] = {}
        self.decisions: list[DecisionRecord] = []
        self.cache_queries: list[CacheKey] = []

    def add(self, data: RunData) -> RunData:
        self.runs[data.run.run_id] = data
        return data

    async def find_cached_run(self, key: CacheKey) -> str | None:
        self.cache_queries.append(key)
        return self.cache_by_dataset.get(key.dataset_id, self.cache_hit)

    async def cost_per_case_run(
        self, *, judge_fingerprint: str, dataset_id: str, version_id: str | None
    ) -> float | None:
        return self.cost_history.get(version_id)

    async def load_run(self, run_id: str) -> RunData:
        if run_id not in self.runs:
            raise ConfigError(f"eval run {run_id} not found")
        return self.runs[run_id]

    async def record_decision(self, record: DecisionRecord) -> None:
        self.decisions.append(record)
