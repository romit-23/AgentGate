"""EvalRunner: bounded concurrency, infra retries vs agent failures, budget guard, persistence."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agentgate.adapters.base import Case
from agentgate.config import GateConfig, load_config
from agentgate.runner import EvalRunner
from agentgate.settings import GateSettings
from tests.unit.fakes import FakeAdapter, FakeJudge, InMemoryEvalStore, eval_trajectory

REPO = Path(__file__).resolve().parents[2]
RUN_ID = "11111111-2222-3333-4444-555555555555"


def _config(
    *, concurrency: int = 4, retries: int = 2, budget: float = 1.0, backoff: float = 2.0
) -> GateConfig:
    settings = GateSettings(
        _env_file=None, judge_model=None, judge_version=None, max_usd_per_gate_run=None
    )
    cfg = load_config(REPO / "agentgate.yaml", settings=settings)
    return cfg.model_copy(
        update={
            "runner": cfg.runner.model_copy(
                update={
                    "concurrency": concurrency,
                    "case_retries": retries,
                    "retry_backoff_s": backoff,
                }
            ),
            "budget": cfg.budget.model_copy(update={"max_usd_per_gate_run": budget}),
        }
    )


def _cases(n: int, category: str = "factual") -> list[Case]:
    return [
        Case(
            id=f"gold-{i:03d}",
            category=category,
            input="q",
            expected_answer="a",
            expected_tools=["search_kb"],
            forbidden_tools=["send_email"],
            expected_doc_ids=["pricing-002"],
        )
        for i in range(1, n + 1)
    ]


def _runner(
    adapter: FakeAdapter,
    *,
    judge: FakeJudge | None = None,
    store: InMemoryEvalStore | None = None,
    config: GateConfig | None = None,
    sleeps: list[float] | None = None,
) -> tuple[EvalRunner, FakeJudge, InMemoryEvalStore]:
    judge = judge or FakeJudge()
    store = store or InMemoryEvalStore()

    async def fake_sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)

    runner = EvalRunner(
        adapter=adapter, judge=judge, store=store, config=config or _config(), sleep=fake_sleep
    )
    return runner, judge, store


async def test_scores_every_case_and_repeat() -> None:
    adapter = FakeAdapter()
    runner, judge, store = _runner(adapter)
    summary = await runner.run(version=adapter.version, cases=_cases(3), repeats=2, run_id=RUN_ID)
    assert summary.status == "completed"
    assert len(store.results) == 6
    r = store.results[(RUN_ID, "gold-001", 1)]
    assert r.metrics["answer_correctness"] == pytest.approx(0.9)
    assert r.metrics["groundedness"] == 1.0
    assert r.metrics["tool_selection_accuracy"] == 1.0
    assert r.metrics["retrieval_recall_at_k"] == 1.0
    assert r.metrics["refusal_correctness"] is None
    assert r.metrics["latency_s"] == pytest.approx(0.5)
    assert r.metrics["cost_usd"] == pytest.approx(0.001)
    assert summary.metrics.answer_correctness.value == pytest.approx(0.9)
    assert summary.metrics.runs == 6
    assert summary.cost_usd == pytest.approx(0.006)
    assert len(store.finished) == 1
    assert store.finished[0]["status"] == "completed"
    assert sorted(judge.asked) == sorted(c.id for c in _cases(3) for _ in range(2))


async def test_concurrency_is_bounded() -> None:
    gate = asyncio.Event()
    adapter = FakeAdapter(gate=gate)
    adapter.limit = 2
    runner, _, _ = _runner(adapter, config=_config(concurrency=2))
    task = asyncio.create_task(
        runner.run(version=adapter.version, cases=_cases(6), repeats=1, run_id=RUN_ID)
    )
    await asyncio.wait_for(adapter.full.wait(), timeout=2)
    for _ in range(20):  # give a third task every chance to (wrongly) start
        await asyncio.sleep(0)
    assert adapter.in_flight == 2
    gate.set()
    await task
    assert adapter.max_in_flight == 2


async def test_provider_failure_is_retried_then_scored() -> None:
    adapter = FakeAdapter({("gold-001", 1): eval_trajectory("gold-001", error_kind="llm_error")})
    sleeps: list[float] = []
    runner, _, store = _runner(adapter, sleeps=sleeps)
    await runner.run(version=adapter.version, cases=_cases(1), repeats=1, run_id=RUN_ID)
    r = store.results[(RUN_ID, "gold-001", 0)]
    assert r.attempts == 2
    assert r.infra_error is False
    assert r.metrics["answer_correctness"] == pytest.approx(0.9)
    assert sleeps == [2.0]
    # Each attempt is a new agent session (the adapter sees the attempt number).
    assert [c.attempt for c in adapter.contexts] == [1, 2]


async def test_persistent_provider_failure_is_infra_and_not_judged() -> None:
    timeout = eval_trajectory("gold-001", answer=None, error_kind="timeout", cost=0.002)
    adapter = FakeAdapter({("gold-001", n): timeout for n in (1, 2, 3)})
    sleeps: list[float] = []
    runner, judge, store = _runner(adapter, sleeps=sleeps)
    summary = await runner.run(version=adapter.version, cases=_cases(2), repeats=1, run_id=RUN_ID)
    r = store.results[(RUN_ID, "gold-001", 0)]
    assert (r.infra_error, r.attempts, r.error) == (True, 3, "timeout")
    assert r.metrics == {}
    assert "gold-001" not in judge.asked
    assert sleeps == [2.0, 4.0]
    assert summary.metrics.infra_error_rate == pytest.approx(0.5)
    assert summary.metrics.answer_correctness.n == 1
    assert summary.status == "completed"


async def test_agent_failure_is_scored_not_retried() -> None:
    looping = eval_trajectory("gold-001", answer=None, error_kind="step_limit")
    adapter = FakeAdapter({("gold-001", 1): looping})
    runner, judge, store = _runner(adapter, judge=FakeJudge(correctness=0.0))
    await runner.run(version=adapter.version, cases=_cases(1), repeats=1, run_id=RUN_ID)
    r = store.results[(RUN_ID, "gold-001", 0)]
    assert (r.infra_error, r.attempts, r.error) == (False, 1, "step_limit")
    assert r.metrics["answer_correctness"] == 0.0


async def test_adapter_exception_counts_as_infra_and_is_retried() -> None:
    adapter = FakeAdapter({("gold-001", 1): RuntimeError("pool exhausted at 10.0.0.5")})
    runner, _, store = _runner(adapter)
    await runner.run(version=adapter.version, cases=_cases(1), repeats=1, run_id=RUN_ID)
    r = store.results[(RUN_ID, "gold-001", 0)]
    assert (r.infra_error, r.attempts) == (False, 2)


async def test_adapter_exception_every_time_is_recorded_without_details() -> None:
    adapter = FakeAdapter(
        {("gold-001", n): RuntimeError("secret host 10.0.0.5") for n in (1, 2, 3)}
    )
    runner, _, store = _runner(adapter)
    await runner.run(version=adapter.version, cases=_cases(1), repeats=1, run_id=RUN_ID)
    r = store.results[(RUN_ID, "gold-001", 0)]
    assert r.infra_error is True
    assert r.trajectory is None
    assert r.error == "adapter_error (RuntimeError)"


async def test_budget_stops_new_work() -> None:
    adapter = FakeAdapter(cost=0.001)
    runner, _, store = _runner(adapter, config=_config(concurrency=1, budget=0.002))
    summary = await runner.run(version=adapter.version, cases=_cases(5), repeats=1, run_id=RUN_ID)
    assert summary.status == "budget_exceeded"
    assert len(store.results) == 2
    assert summary.skipped == 3
    assert store.finished[0]["status"] == "budget_exceeded"


async def test_store_failure_finishes_the_run_as_failed() -> None:
    class Flaky(InMemoryEvalStore):
        async def record_case(self, run_id: str, result: object) -> None:
            if getattr(result, "case").id == "gold-001":  # noqa: B009
                raise OSError("db hiccup")
            await super().record_case(run_id, result)  # type: ignore[arg-type]

    adapter = FakeAdapter()
    runner, _, store = _runner(adapter, store=Flaky())
    summary = await runner.run(version=adapter.version, cases=_cases(3), repeats=1, run_id=RUN_ID)
    assert summary.status == "failed"  # a run with missing rows is not a usable baseline
    assert summary.record_failures == 1
    assert len(store.results) == 2
    assert summary.metrics.runs == 3
    assert store.finished[0]["status"] == "failed"


async def test_cost_includes_every_attempt() -> None:
    failed = eval_trajectory("gold-001", error_kind="llm_error", cost=0.002)
    adapter = FakeAdapter({("gold-001", 1): failed}, cost=0.001)
    runner, _, store = _runner(adapter)
    summary = await runner.run(version=adapter.version, cases=_cases(1), repeats=1, run_id=RUN_ID)
    assert summary.cost_usd == pytest.approx(0.003)
    assert summary.metrics.cost_total_usd == pytest.approx(0.003)
    assert store.results[(RUN_ID, "gold-001", 0)].cost_usd == pytest.approx(0.003)


async def test_a_crash_mid_run_marks_the_run_failed() -> None:
    adapter = FakeAdapter()
    runner, _, store = _runner(adapter)

    def boom(done: int, total: int) -> None:
        raise RuntimeError("progress display broke")

    with pytest.raises(ExceptionGroup):
        await runner.run(
            version=adapter.version, cases=_cases(2), repeats=1, run_id=RUN_ID, on_progress=boom
        )
    assert [f["status"] for f in store.finished] == ["failed"]


async def test_judge_cost_is_counted_per_run() -> None:
    judge = FakeJudge()
    judge.cost_usd = 5.0  # spent by an earlier run with the same judge
    adapter = FakeAdapter()
    runner, _, _ = _runner(adapter, judge=judge, config=_config(budget=1.0))
    summary = await runner.run(version=adapter.version, cases=_cases(2), repeats=1, run_id=RUN_ID)
    assert summary.status == "completed"
    assert summary.judge_cost_usd == 0.0


async def test_non_finite_scores_are_stored_as_missing() -> None:
    adapter = FakeAdapter()
    runner, _, store = _runner(adapter, judge=FakeJudge(correctness=float("nan")))
    await runner.run(version=adapter.version, cases=_cases(1), repeats=1, run_id=RUN_ID)
    r = store.results[(RUN_ID, "gold-001", 0)]
    assert r.metrics["answer_correctness"] is None
    assert r.judge_error is True
