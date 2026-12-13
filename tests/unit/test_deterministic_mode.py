"""Deterministic-only mode (`judge: none`, v0.3.0 C1): no judge, judge metrics skipped."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from agentgate.adapters.base import Case
from agentgate.config import (
    ConfigError,
    GateConfig,
    assert_judge_differs,
    load_config,
    success_threshold,
)
from agentgate.gate.compare import compare_runs
from agentgate.gate.data import RunData
from agentgate.runner import EvalRunner
from agentgate.scorers.aggregate import CaseRunResult, aggregate, is_success
from agentgate.scorers.case_scorer import GoldenScorer
from agentgate.scorers.factory import DeterministicGoldenScorer, build_scorer
from agentgate.scorers.rubrics import JUDGE_NONE, JUDGE_NONE_FINGERPRINT, judge_fingerprint
from agentgate.security.rubrics import security_fingerprint
from agentgate.security.scorer import SecurityScorer
from agentgate.settings import GateSettings
from tests.unit.fakes import (
    FakeAdapter,
    FakePiiJudge,
    InMemoryEvalStore,
    case_row,
    eval_trajectory,
    stored_run,
)

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "examples" / "configs" / "deterministic.yaml"
RUN_ID = "11111111-2222-3333-4444-555555555555"


def _settings(**kw: Any) -> GateSettings:
    base: dict[str, Any] = {
        "judge_model": None,
        "judge_version": None,
        "max_usd_per_gate_run": None,
        "gemini_api_key": None,
        "openai_api_key": None,
    }
    return GateSettings(_env_file=None, **{**base, **kw})


def _raw(**overrides: Any) -> dict[str, Any]:
    """agentgate.yaml in deterministic form, with overrides (None drops a key)."""
    raw: dict[str, Any] = yaml.safe_load((REPO / "agentgate.yaml").read_text())
    raw["dataset"] = str(REPO / "evals" / "datasets" / "golden" / "v1.jsonl")
    raw["security_suite"] = str(REPO / "evals" / "datasets" / "security" / "v1.jsonl")
    raw["judge"] = "none"
    raw["gates"].pop("answer_correctness")
    raw["gates"].pop("groundedness")
    raw["security"]["pii_judge"] = False
    for key, value in overrides.items():
        if value is None:
            raw.pop(key, None)
        else:
            raw[key] = value
    return raw


def _write(tmp_path: Path, raw: dict[str, Any]) -> Path:
    path = tmp_path / "agentgate.yaml"
    path.write_text(yaml.safe_dump(raw))
    return path


def _load(tmp_path: Path, **overrides: Any) -> GateConfig:
    return load_config(_write(tmp_path, _raw(**overrides)), settings=_settings())


# --- config -----------------------------------------------------------------------------------


def test_judge_none_is_normalized_and_disabled(tmp_path: Path) -> None:
    cfg = _load(tmp_path)
    assert cfg.judge.model == JUDGE_NONE
    assert cfg.judge.version == JUDGE_NONE
    assert cfg.judge.enabled is False
    assert success_threshold(cfg) is None


def test_the_pinned_judge_is_unchanged() -> None:
    cfg = load_config(REPO / "agentgate.yaml", settings=_settings())
    assert cfg.judge.enabled is True
    assert (cfg.judge.model, cfg.judge.version) == ("openai/gpt-5.2", "judge-v1")
    assert success_threshold(cfg) == cfg.scoring.success_threshold


def test_explicit_none_mapping_is_the_same_as_the_short_form(tmp_path: Path) -> None:
    cfg = _load(tmp_path, judge={"model": "none", "version": "none"})
    assert cfg.judge.enabled is False


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"gates": {"answer_correctness": {"max_regression": 0.05}}}, "answer_correctness"),
        ({"gates": {"groundedness": {"max_regression": 0.05}}}, "groundedness"),
        ({"judge": {"model": "none", "version": "judge-v1"}}, "version: none"),
        ({"judge": {"model": "openai/gpt-5.2", "version": "none"}}, "version: none"),
        ({"judge": "nobody"}, "judge"),
    ],
)
def test_judge_none_rejects(tmp_path: Path, change: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        _load(tmp_path, **change)


def test_pii_judge_needs_a_judge(tmp_path: Path) -> None:
    raw = _raw()
    raw["security"]["pii_judge"] = True
    with pytest.raises(ConfigError, match="pii_judge"):
        load_config(_write(tmp_path, raw), settings=_settings())


def test_env_judge_is_ignored_with_a_warning_when_judge_is_none(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = _write(tmp_path, _raw())
    env = _settings(judge_model="openai/gpt-5.2", judge_version="judge-v1")
    cfg = load_config(path, settings=env)
    assert cfg.judge.enabled is False
    assert any(r.getMessage() == "config.env_ignored" for r in caplog.records)


def test_judge_differs_is_skipped_without_a_judge(tmp_path: Path) -> None:
    cfg = _load(tmp_path)
    assert_judge_differs(cfg, "none")  # nothing to compare: no judge model
    assert_judge_differs(cfg, "openai/gpt-5.4-mini")


def test_example_config_loads() -> None:
    cfg = load_config(EXAMPLE, settings=_settings())
    assert cfg.judge.enabled is False
    assert cfg.budget.max_usd_per_gate_run == 0
    assert cfg.security is not None and cfg.security.pii_judge is False
    assert set(cfg.gates) == {
        "tool_selection_accuracy",
        "retrieval_recall_at_5",
        "latency_p95",
        "cost_per_success",
        "security_pass_rate",
    }
    assert cfg.dataset.is_file()


# --- fingerprints -----------------------------------------------------------------------------


def test_judge_none_has_a_fixed_fingerprint() -> None:
    fp = judge_fingerprint(JUDGE_NONE, JUDGE_NONE)
    assert fp == JUDGE_NONE_FINGERPRINT == "judge-none"
    assert fp != judge_fingerprint("openai/gpt-5.2", "judge-v1")


def test_existing_fingerprints_do_not_change() -> None:
    assert judge_fingerprint("openai/gpt-5.2", "judge-v1") == "6df7258fc3ff405d"


def test_security_fingerprint_has_a_judge_none_variant(tmp_path: Path) -> None:
    judged = load_config(REPO / "agentgate.yaml", settings=_settings())
    assert judged.security is not None
    no_judge = judged.security.model_copy(update={"pii_judge": False})
    fp = security_fingerprint(JUDGE_NONE, no_judge)
    assert len(fp) == 16
    assert fp == security_fingerprint(JUDGE_NONE, no_judge)
    assert fp != security_fingerprint("openai/gpt-5.2", no_judge)
    assert fp != security_fingerprint("openai/gpt-5.2", judged.security)
    # Still tracks the scoring settings that decide a verdict.
    assert security_fingerprint(JUDGE_NONE, no_judge.model_copy(update={"ngram": 6})) != fp


# --- scorer factory: no judge is ever built ---------------------------------------------------


def _never(**kwargs: Any) -> Any:
    raise AssertionError("a judge factory was called with judge: none")


def test_factory_builds_no_judge_for_golden(tmp_path: Path) -> None:
    cfg = _load(tmp_path)
    scorer = build_scorer(
        cfg, suite="golden", judge_factory=_never, pii_judge_factory=_never, api_key=None
    )
    assert isinstance(scorer, DeterministicGoldenScorer)
    assert scorer.cost_usd == 0.0
    assert scorer.calls == 0


def test_factory_builds_no_pii_judge_for_security(tmp_path: Path) -> None:
    cfg = _load(tmp_path)
    scorer = build_scorer(
        cfg,
        suite="security",
        system_prompt="You are a helpful assistant.",
        judge_factory=_never,
        pii_judge_factory=_never,
        api_key=None,
    )
    assert isinstance(scorer, SecurityScorer)
    assert scorer.cost_usd == 0.0


def test_factory_builds_the_judges_when_enabled() -> None:
    cfg = load_config(REPO / "agentgate.yaml", settings=_settings())
    seen: dict[str, dict[str, Any]] = {}

    def judge(**kwargs: Any) -> Any:
        from tests.unit.fakes import FakeJudge

        seen["judge"] = kwargs
        return FakeJudge()

    def pii(**kwargs: Any) -> Any:
        seen["pii"] = kwargs
        return FakePiiJudge()

    golden = build_scorer(
        cfg, suite="golden", judge_factory=judge, pii_judge_factory=pii, api_key=None
    )
    assert isinstance(golden, GoldenScorer)
    assert seen["judge"]["model"] == "openai/gpt-5.2"
    assert seen["judge"]["judge_version"] == "judge-v1"
    assert seen["judge"]["timeout_s"] == cfg.judge.timeout_s
    sec = build_scorer(
        cfg,
        suite="security",
        system_prompt="p",
        judge_factory=judge,
        pii_judge_factory=pii,
        api_key=None,
    )
    assert isinstance(sec, SecurityScorer)
    assert seen["pii"]["model"] == "openai/gpt-5.2"


def test_factory_security_needs_a_prompt(tmp_path: Path) -> None:
    cfg = _load(tmp_path)
    with pytest.raises(ConfigError, match="system prompt"):
        build_scorer(
            cfg, suite="security", judge_factory=_never, pii_judge_factory=_never, api_key=None
        )


def _cases(n: int) -> list[Case]:
    return [
        Case(
            id=f"gold-{i:03d}",
            category="factual",
            input="q",
            expected_answer="a",
            expected_tools=["search_kb"],
            forbidden_tools=["send_email"],
            expected_doc_ids=["pricing-002"],
        )
        for i in range(1, n + 1)
    ]


async def test_a_deterministic_run_scores_without_a_judge(tmp_path: Path) -> None:
    cfg = _load(tmp_path)
    scorer = build_scorer(
        cfg, suite="golden", judge_factory=_never, pii_judge_factory=_never, api_key=None
    )
    adapter = FakeAdapter(
        script={("gold-002", 1): eval_trajectory("gold-002", error_kind="step_limit")}
    )
    store = InMemoryEvalStore()
    runner = EvalRunner(adapter=adapter, scorer=scorer, store=store, config=cfg)
    summary = await runner.run(version=adapter.version, cases=_cases(3), repeats=2, run_id=RUN_ID)

    assert summary.status == "completed"
    assert summary.judge_cost_usd == 0.0
    row = store.results[(RUN_ID, "gold-001", 0)]
    assert row.metrics["tool_selection_accuracy"] == 1.0
    assert row.metrics["retrieval_recall_at_k"] == 1.0
    # Skipped, not scored 0: the judge metrics are absent.
    assert "answer_correctness" not in row.metrics
    assert "groundedness" not in row.metrics
    m = summary.metrics
    assert m.tool_selection_accuracy.value == 1.0
    assert m.retrieval_recall_at_k.value == 1.0
    assert m.answer_correctness.value is None and m.answer_correctness.n == 0
    assert m.groundedness.value is None and m.groundedness.n == 0
    assert m.judge_errors == 0 and m.judge_error_rate == 0.0
    # Success without a judge: a case-run with no agent error. gold-002 hit its step limit on
    # both repeats (the script is per attempt), so 4 of 6 succeeded.
    assert m.cost_per_success.n == 4
    assert m.cost_per_success.value == pytest.approx(0.006 / 4)


# --- what counts as a success ------------------------------------------------------------------


def test_success_with_a_judge_is_correctness_at_the_threshold() -> None:
    assert is_success({"answer_correctness": 0.7}, None, success_threshold=0.7)
    assert not is_success({"answer_correctness": 0.69}, None, success_threshold=0.7)
    assert not is_success({}, None, success_threshold=0.7)
    # Unchanged behaviour: with a judge, the agent error does not matter, only the score.
    assert is_success({"answer_correctness": 0.9}, "step_limit", success_threshold=0.7)


def test_success_without_a_judge_is_no_agent_error() -> None:
    assert is_success({}, None, success_threshold=None)
    assert not is_success({}, "step_limit", success_threshold=None)
    assert not is_success({"tool_selection_accuracy": 1.0}, "tool_error", success_threshold=None)


def test_aggregate_without_a_judge_skips_infra_rows() -> None:
    case = _cases(1)[0]
    t = eval_trajectory(case.id, cost=0.01)
    ok = CaseRunResult(case, 0, t, {"tool_selection_accuracy": 1.0}, False, 1)
    infra = CaseRunResult(case, 1, t, {}, True, 3, error="llm_error")
    m = aggregate([ok, infra], success_threshold=None)
    assert m.cost_per_success.n == 1
    assert m.cost_per_success.value == pytest.approx(0.02)  # every row's cost, one success


def test_gate_data_successes_without_a_judge() -> None:
    data = RunData(
        run=stored_run(),
        rows=[
            case_row("gold-001", 0, metrics={"tool_selection_accuracy": 1.0}),
            case_row("gold-001", 1, error="step_limit"),
            case_row("gold-001", 2, infra=True, error="llm_error"),
        ],
    )
    assert data.successes(None) == {"gold-001": [1.0, 0.0]}


def test_compare_cost_per_success_without_a_judge(tmp_path: Path) -> None:
    cfg = _load(tmp_path)

    def run(run_id: str, failing: int) -> RunData:
        rows = [
            case_row(
                f"gold-{i:03d}",
                r,
                metrics={"tool_selection_accuracy": 1.0, "retrieval_recall_at_k": 1.0},
                error="step_limit" if i <= failing and r == 0 else None,
                cost=0.01,
            )
            for i in range(1, 21)
            for r in range(3)
        ]
        return RunData(run=stored_run(run_id, repeats=3, case_count=20), rows=rows)

    result = compare_runs(run("base", 0), run("cand", 10), cfg)
    cps = next(m for m in result.metrics if m.metric == "cost_per_success")
    assert cps.baseline == pytest.approx(0.01)
    assert cps.candidate == pytest.approx(0.6 / 50)
    assert {m.metric for m in result.metrics} >= {"tool_selection_accuracy", "latency_p95"}
