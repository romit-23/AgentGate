"""Single-run case-bootstrap intervals (dashboard run page)."""

from __future__ import annotations

import numpy as np
import pytest

from agentgate.config import StatsSection
from agentgate.gate.data import CaseRow, RunData, StoredRun
from agentgate.stats.bootstrap import mean_interval, pooled_p95, resample_indices, stat_interval
from agentgate.stats.run_intervals import run_intervals

STATS = StatsSection(resamples=2000, seed=7)


def _data(rows: list[CaseRow]) -> RunData:
    run = StoredRun(
        run_id="r",
        version_id="v",
        model="m",
        dataset_id="d",
        judge_fingerprint="f",
        git_sha="c",
        repeats=2,
        status="completed",
    )
    return RunData(run=run, rows=rows)


def _row(case: str, rep: int, **metrics: float | None) -> CaseRow:
    return CaseRow(
        case_id=case,
        repeat_idx=rep,
        metrics=metrics,
        infra_error=False,
        latency_s=1.0 + rep,
        cost_usd=0.01,
    )


def test_mean_interval_contains_the_estimate_and_is_reproducible() -> None:
    values = np.array([1.0, 0.0, 0.5, 1.0, 0.75])
    idx = resample_indices(5, resamples=2000, seed=1)
    a = mean_interval(values, idx, confidence=0.95)
    b = mean_interval(values, idx, confidence=0.95)
    assert a == b
    assert a.estimate == pytest.approx(0.65)
    assert a.low <= a.estimate <= a.high
    flat = mean_interval(
        np.array([0.9, 0.9]), resample_indices(2, resamples=50, seed=1), confidence=0.95
    )
    assert (flat.low, flat.high) == (0.9, 0.9)
    with pytest.raises(ValueError):
        mean_interval(
            np.array([np.nan, 1.0]), resample_indices(2, resamples=5, seed=1), confidence=0.95
        )


def test_stat_interval_for_a_pooled_p95() -> None:
    groups = [np.array([1.0, 2.0]), np.array([3.0]), np.array([10.0, 4.0])]
    idx = resample_indices(3, resamples=500, seed=3)
    iv = stat_interval(pooled_p95(groups), 3, idx, confidence=0.95)
    assert iv is not None
    assert iv.estimate == 10.0
    assert iv.low <= iv.estimate <= iv.high


def test_run_intervals_per_case_means_and_pooled_stats() -> None:
    rows = [
        _row("a", 0, answer_correctness=1.0),
        _row("a", 1, answer_correctness=0.0),  # case mean 0.5
        _row("b", 0, answer_correctness=1.0),
        _row("b", 1, answer_correctness=None),  # judge error: left out, case mean 1.0
        _row("c", 0, answer_correctness=0.8),
        _row("c", 1, answer_correctness=0.8),
    ]
    out = {m.metric: m for m in run_intervals(_data(rows), success_threshold=0.7, stats=STATS)}
    assert set(out) == {"answer_correctness", "latency_p95_s", "cost_per_success"}
    ac = out["answer_correctness"]
    assert ac.value == pytest.approx((0.5 + 1.0 + 0.8) / 3)
    assert ac.n_cases == 3 and ac.low is not None and ac.high is not None
    assert out["latency_p95_s"].value == 2.0
    # 6 rows x $0.01 / 4 successes (b's None counts as a failure)
    assert out["cost_per_success"].value == pytest.approx(0.06 / 4)


def test_run_intervals_single_case_has_no_interval() -> None:
    rows = [_row("sec-001", 0, security_pass=1.0)]
    out = {m.metric: m for m in run_intervals(_data(rows), success_threshold=0.7, stats=STATS)}
    assert out["security_pass"].value == 1.0 and out["security_pass"].low is None
    assert out["latency_p95_s"].low is None
    assert "cost_per_success" not in out  # a security run has no correctness
