"""Fail-closed budget (v0.3.0 C3): `budget.max_usd_per_gate_run: 0` allows no paid call."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from agentgate.adapters.base import Case
from agentgate.budget import budget_reached, estimate_allows, fallback_usd_per_case_run
from agentgate.config import ConfigError, GateConfig, load_config
from agentgate.runner import EvalRunner
from agentgate.scorers.factory import build_scorer
from agentgate.settings import GateSettings
from tests.unit.fakes import FakeAdapter, FakeJudge, InMemoryEvalStore

REPO = Path(__file__).resolve().parents[2]
RUN_ID = "11111111-2222-3333-4444-555555555555"


def _settings() -> GateSettings:
    return GateSettings(
        _env_file=None, judge_model=None, judge_version=None, max_usd_per_gate_run=None
    )


def _raw(*, deterministic: bool, budget: float) -> dict[str, Any]:
    raw: dict[str, Any] = yaml.safe_load((REPO / "agentgate.yaml").read_text())
    raw["dataset"] = str(REPO / "evals" / "datasets" / "golden" / "v1.jsonl")
    raw["security_suite"] = str(REPO / "evals" / "datasets" / "security" / "v1.jsonl")
    if deterministic:
        raw["judge"] = "none"
        raw["gates"].pop("answer_correctness")
        raw["gates"].pop("groundedness")
        raw["security"]["pii_judge"] = False
    raw["budget"]["max_usd_per_gate_run"] = budget
    return raw


def _load(tmp_path: Path, raw: dict[str, Any]) -> GateConfig:
    path = tmp_path / "agentgate.yaml"
    path.write_text(yaml.safe_dump(raw))
    return load_config(path, settings=_settings())


# --- config -----------------------------------------------------------------------------------


def test_zero_budget_is_valid_without_a_judge(tmp_path: Path) -> None:
    cfg = _load(tmp_path, _raw(deterministic=True, budget=0))
    assert cfg.budget.max_usd_per_gate_run == 0


def test_zero_budget_with_a_judge_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"\$0 budget needs judge: none"):
        _load(tmp_path, _raw(deterministic=False, budget=0))


def test_zero_budget_with_the_pii_judge_is_a_config_error(tmp_path: Path) -> None:
    raw = _raw(deterministic=True, budget=0)
    raw["judge"] = {"model": "openai/gpt-5.2", "version": "judge-v1"}
    raw["security"]["pii_judge"] = False
    with pytest.raises(ConfigError, match=r"\$0 budget needs judge: none"):
        _load(tmp_path, raw)


def test_negative_budget_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="max_usd_per_gate_run"):
        _load(tmp_path, _raw(deterministic=True, budget=-1))


def test_fallback_estimates_accept_zero(tmp_path: Path) -> None:
    raw = _raw(deterministic=True, budget=0)
    raw["budget"]["fallback_usd_per_case_run"] = 0
    raw["security"]["fallback_usd_per_case_run"] = 0
    cfg = _load(tmp_path, raw)
    assert cfg.budget.fallback_usd_per_case_run == 0
    assert cfg.security is not None and cfg.security.fallback_usd_per_case_run == 0


# --- pure rules -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("spent", "cap", "reached"),
    [
        (0.0, 0.0, False),  # $0 cap: free work goes on
        (1e-9, 0.0, True),  # ...and any reported spend stops it
        (0.0, 1.0, False),
        (0.999, 1.0, False),
        (1.0, 1.0, True),  # cap > 0: today's `>=`, unchanged
        (1.5, 1.0, True),
        (0.0, -0.5, True),  # a negative remaining cap (overshoot) stops at once
    ],
)
def test_budget_reached(spent: float, cap: float, reached: bool) -> None:
    assert budget_reached(spent, cap) is reached


@pytest.mark.parametrize(
    ("total", "budget", "allowed"),
    [
        (0.0, 0.0, True),
        (0.01, 0.0, False),
        (3.0, 3.0, True),  # today: only `total > budget` refuses
        (3.01, 3.0, False),
    ],
)
def test_estimate_allows(total: float, budget: float, allowed: bool) -> None:
    assert estimate_allows(total, budget) is allowed


def test_fallback_without_a_judge_is_zero(tmp_path: Path) -> None:
    cfg = _load(tmp_path, _raw(deterministic=True, budget=0))
    assert fallback_usd_per_case_run(cfg, "golden") == 0.0
    assert fallback_usd_per_case_run(cfg, "security") == 0.0


def test_fallback_with_a_judge_is_the_configured_one() -> None:
    cfg = load_config(REPO / "agentgate.yaml", settings=_settings())
    assert fallback_usd_per_case_run(cfg, "golden") == cfg.budget.fallback_usd_per_case_run
    assert cfg.security is not None
    assert fallback_usd_per_case_run(cfg, "security") == cfg.security.fallback_usd_per_case_run


# --- runner -----------------------------------------------------------------------------------


def _cases(n: int) -> list[Case]:
    return [
        Case(
            id=f"gold-{i:03d}",
            category="factual",
            input="q",
            expected_answer="a",
            expected_tools=["search_kb"],
            expected_doc_ids=["pricing-002"],
        )
        for i in range(1, n + 1)
    ]


def _runner(cfg: GateConfig, adapter: FakeAdapter) -> tuple[EvalRunner, InMemoryEvalStore]:
    def never(**kwargs: Any) -> Any:
        raise AssertionError("no judge with a $0 budget")

    scorer = build_scorer(
        cfg, suite="golden", judge_factory=never, pii_judge_factory=never, api_key=None
    )
    store = InMemoryEvalStore()
    return EvalRunner(adapter=adapter, scorer=scorer, store=store, config=cfg), store


def _concurrency_one(cfg: GateConfig) -> GateConfig:
    return cfg.model_copy(update={"runner": cfg.runner.model_copy(update={"concurrency": 1})})


async def test_zero_budget_free_run_completes(tmp_path: Path) -> None:
    cfg = _concurrency_one(_load(tmp_path, _raw(deterministic=True, budget=0)))
    adapter = FakeAdapter(cost=0.0)
    runner, store = _runner(cfg, adapter)
    summary = await runner.run(version=adapter.version, cases=_cases(4), repeats=2, run_id=RUN_ID)
    assert summary.status == "completed"
    assert summary.skipped == 0
    assert len(store.results) == 8
    assert summary.cost_usd == 0.0


async def test_zero_budget_stops_at_the_first_reported_spend(tmp_path: Path) -> None:
    cfg = _concurrency_one(_load(tmp_path, _raw(deterministic=True, budget=0)))
    adapter = FakeAdapter(cost=0.0001)
    runner, store = _runner(cfg, adapter)
    summary = await runner.run(version=adapter.version, cases=_cases(5), repeats=1, run_id=RUN_ID)
    assert summary.status == "budget_exceeded"
    assert len(store.results) == 1  # the case-run that reported the spend; nothing after it
    assert summary.skipped == 4
    assert store.finished[0]["status"] == "budget_exceeded"


async def test_positive_budget_keeps_the_inclusive_cap() -> None:
    cfg = load_config(REPO / "agentgate.yaml", settings=_settings())
    cfg = _concurrency_one(
        cfg.model_copy(
            update={"budget": cfg.budget.model_copy(update={"max_usd_per_gate_run": 0.002})}
        )
    )
    adapter = FakeAdapter(cost=0.001)
    store = InMemoryEvalStore()
    runner = EvalRunner(adapter=adapter, judge=FakeJudge(), store=store, config=cfg)
    summary = await runner.run(version=adapter.version, cases=_cases(5), repeats=1, run_id=RUN_ID)
    assert summary.status == "budget_exceeded"
    assert len(store.results) == 2  # stops once spend reaches (==) the cap
