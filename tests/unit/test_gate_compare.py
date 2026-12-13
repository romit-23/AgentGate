"""compare_runs: per-case pairing, metric names, relative metrics, flipped cases, rates."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentgate.config import GateConfig, load_config
from agentgate.gate.compare import Comparison, MetricComparison, compare_runs
from agentgate.gate.data import RunData
from agentgate.settings import GateSettings
from agentgate.stats.power import mde_from_interval
from tests.unit.fakes import case_row, make_run_data, stored_run

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def cfg() -> GateConfig:
    settings = GateSettings(
        _env_file=None, judge_model=None, judge_version=None, max_usd_per_gate_run=None
    )
    return load_config(REPO / "agentgate.yaml", settings=settings)


def _metric(cmp: Comparison, name: str) -> MetricComparison:
    return next(m for m in cmp.metrics if m.metric == name)


def test_identical_runs_have_zero_deltas(cfg: GateConfig) -> None:
    cmp = compare_runs(make_run_data("a"), make_run_data("b"), cfg)
    names = [m.metric for m in cmp.metrics]
    assert names == list(cfg.gates)
    sec = _metric(cmp, "security_pass_rate")
    assert (sec.delta, sec.note) == (None, "security suite not run")  # no security runs given
    assert cmp.security_rates is None
    for m in cmp.metrics:
        if m.metric == "security_pass_rate":
            continue
        assert m.delta == pytest.approx(0.0), m.metric
        assert m.ci_low is not None and m.ci_high is not None
        assert m.ci_low <= 0 <= m.ci_high
        assert m.n_cases == 50
    for name in ("answer_correctness", "groundedness"):
        m = _metric(cmp, name)
        assert (m.ci_low, m.ci_high) == (0.0, 0.0)
    assert cmp.flipped == []
    assert (cmp.seed, cmp.resamples, cmp.confidence) == (20261127, 10_000, 0.95)


def test_groundedness_drop_is_measured(cfg: GateConfig) -> None:
    base = make_run_data("a")
    cand = make_run_data("b", shift={"groundedness": -0.15})
    m = _metric(compare_runs(base, cand, cfg), "groundedness")
    assert m.kind == "absolute"
    assert m.delta is not None and m.baseline is not None and m.candidate is not None
    assert m.delta == pytest.approx(m.candidate - m.baseline)
    assert m.delta < -0.10
    assert m.ci_high is not None and m.ci_high < 0


def test_retrieval_gate_reads_the_at_k_metric(cfg: GateConfig) -> None:
    base = make_run_data("a")
    cand = make_run_data("b", shift={"retrieval_recall_at_k": -0.2})
    m = _metric(compare_runs(base, cand, cfg), "retrieval_recall_at_5")
    assert m.delta == pytest.approx(-0.2, abs=0.03)


def test_latency_and_cost_are_relative(cfg: GateConfig) -> None:
    base = make_run_data("a")
    cand = make_run_data("b", latency_scale=2.0, cost_scale=1.5)
    cmp = compare_runs(base, cand, cfg)
    lat, cost = _metric(cmp, "latency_p95"), _metric(cmp, "cost_per_success")
    assert lat.kind == cost.kind == "relative"
    assert lat.delta == pytest.approx(1.0)
    assert lat.ci_low is not None and lat.ci_low > 0
    assert cost.delta == pytest.approx(0.5)
    assert lat.baseline is not None and lat.candidate == pytest.approx(lat.baseline * 2)


def test_missing_case_is_excluded_and_counted(cfg: GateConfig) -> None:
    base = make_run_data("a")
    cand = make_run_data("b")
    cand = RunData(run=cand.run, rows=[r for r in cand.rows if r.case_id != "gold-001"])
    cmp = compare_runs(base, cand, cfg)
    assert _metric(cmp, "answer_correctness").n_cases == 49
    assert _metric(cmp, "latency_p95").n_cases == 49


def test_too_few_paired_cases_have_no_ci(cfg: GateConfig) -> None:
    cmp = compare_runs(make_run_data("a", cases=5), make_run_data("b", cases=5), cfg)
    m = _metric(cmp, "groundedness")
    assert m.n_cases == 5
    assert m.ci_low is None and m.ci_high is None
    assert m.delta == pytest.approx(0.0)
    assert m.note is not None and "5 paired cases" in m.note


def test_flipped_cases_list_candidate_traces(cfg: GateConfig) -> None:
    base = make_run_data("a")
    cand = make_run_data("b")
    rows = [
        r.model_copy(update={"metrics": {**r.metrics, "answer_correctness": 0.1}})
        if r.case_id in {"gold-007", "gold-003"}
        else r
        for r in cand.rows
    ]
    cmp = compare_runs(base, RunData(run=cand.run, rows=rows), cfg)
    assert [f.case_id for f in cmp.flipped] == ["gold-003", "gold-007"]
    flip = cmp.flipped[0]
    assert flip.candidate_mean == pytest.approx(0.1)
    assert flip.baseline_mean >= 0.7
    assert flip.trace_ids == [f"trace-b-gold-003-{r}" for r in range(3)]


def test_undefined_cost_per_success_has_a_note(cfg: GateConfig) -> None:
    base = make_run_data("a", shift={"answer_correctness": -1.0})  # no successes at all
    m = _metric(compare_runs(base, make_run_data("b"), cfg), "cost_per_success")
    assert m.baseline is None
    assert m.delta is None and m.ci_low is None
    assert m.note is not None and "undefined" in m.note


def test_zero_baseline_cost_is_named_as_such(cfg: GateConfig) -> None:
    # An agent that reports no cost (e.g. a rule-based HTTP agent): the change is undefined.
    base = make_run_data("a", cost_scale=0.0)
    m = _metric(compare_runs(base, make_run_data("b", cost_scale=0.0), cfg), "cost_per_success")
    assert m.note == "undefined: zero in the baseline"


def test_rates(cfg: GateConfig) -> None:
    base = make_run_data("a", judge_error_rate=0.02)
    cand = make_run_data("b", infra_rows=15, failure_rows=6)
    cmp = compare_runs(base, cand, cfg)
    assert cmp.baseline_rates.judge_error_rate == 0.02
    assert cmp.candidate_rates.infra_error_rate == pytest.approx(0.1)
    assert cmp.candidate_rates.agent_failure_rate == pytest.approx(0.04)
    assert cmp.candidate_rates.runs == 150


def test_same_inputs_same_output(cfg: GateConfig) -> None:
    base = make_run_data("a", noise=0.1, seed=1)
    cand = make_run_data("b", noise=0.1, seed=2)
    assert compare_runs(base, cand, cfg) == compare_runs(base, cand, cfg)


def test_noise_only_contains_zero(cfg: GateConfig) -> None:
    base = make_run_data("a", noise=0.1, seed=1)
    cand = make_run_data("b", noise=0.1, seed=2)
    m = _metric(compare_runs(base, cand, cfg), "answer_correctness")
    assert m.ci_low is not None and m.ci_high is not None
    assert m.ci_low < 0 < m.ci_high


def test_no_scored_rows(cfg: GateConfig) -> None:
    empty = RunData(run=stored_run("e"), rows=[case_row("gold-001", infra=True, error="timeout")])
    cmp = compare_runs(empty, make_run_data("b"), cfg)
    m = _metric(cmp, "answer_correctness")
    assert m.n_cases == 0 and m.delta is None and m.baseline is None


def test_hours_apart_comes_from_the_finish_times(cfg: GateConfig) -> None:
    base = make_run_data("a", finished_at="2026-12-01T00:50:00+00:00")
    cand = make_run_data("b", finished_at="2026-12-02T23:02:00+00:00")
    assert compare_runs(base, cand, cfg).hours_apart == pytest.approx(46.2)
    assert compare_runs(cand, base, cfg).hours_apart == pytest.approx(46.2)  # either order
    assert compare_runs(base, base, cfg).hours_apart == 0.0


@pytest.mark.parametrize(
    "other",
    [None, "not a time", "2026-12-02T23:02:00"],  # missing, unparseable, naive vs aware
)
def test_an_unknown_finish_time_gives_no_hours(cfg: GateConfig, other: str | None) -> None:
    base = make_run_data("a", finished_at="2026-12-01T00:50:00+00:00")
    cand = make_run_data("b", finished_at=other)
    assert compare_runs(base, cand, cfg).hours_apart is None


# --- minimum detectable regression (A3) --------------------------------------------------------


def test_zero_one_metrics_carry_their_mde(cfg: GateConfig) -> None:
    base = make_run_data("a")
    cand = make_run_data("b", shift={"tool_selection_accuracy": -0.1})
    cmp = compare_runs(base, cand, cfg)
    for name in (
        "answer_correctness",
        "groundedness",
        "tool_selection_accuracy",
        "retrieval_recall_at_5",
    ):
        m = _metric(cmp, name)
        rule = cfg.gates[name]
        assert m.ci_low is not None and m.ci_high is not None and rule.max_regression is not None
        expected = mde_from_interval(
            m.ci_low, m.ci_high, threshold=rule.max_regression, confidence=cfg.stats.confidence
        )
        assert m.mde == pytest.approx(expected), name
        assert m.mde is not None and m.mde >= rule.max_regression
        assert m.warn_only is rule.warn_only
    assert _metric(cmp, "groundedness").warn_only is True
    assert _metric(cmp, "answer_correctness").warn_only is False


def test_no_mde_for_relative_security_or_skipped_metrics(cfg: GateConfig) -> None:
    cmp = compare_runs(make_run_data("a"), make_run_data("b"), cfg)
    for name in ("latency_p95", "cost_per_success", "security_pass_rate"):
        assert _metric(cmp, name).mde is None, name
    few = compare_runs(make_run_data("a", cases=5), make_run_data("b", cases=5), cfg)
    assert _metric(few, "answer_correctness").mde is None  # no CI, nothing to approximate
