"""compare_logs: pairing, stop rules, verdicts, and missing scores that must not hide."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from agentgate.config import GateRule, load_config
from agentgate.gate.compare import MetricComparison, compare_runs
from agentgate.gate.data import RunData
from agentgate.gate.policy import decide_metric
from agentgate.inspect_logs import compare
from agentgate.inspect_logs.compare import compare_logs
from agentgate.inspect_logs.model import (
    EpochScore,
    InspectRun,
    InspectSample,
    IntervalResult,
    NotComparableError,
    SideCounts,
)
from agentgate.settings import GateSettings
from tests.unit.fakes import case_row, stored_run

REPO = Path(__file__).resolve().parents[2]

# One epoch: a score, "E" (errored) or "U" (unscored).
Epoch = float | str
Samples = Mapping[str, Sequence[Epoch]]


def _sample(sample_id: str, epochs: Sequence[Epoch], content: str | None = None) -> InspectSample:
    scores = []
    for i, e in enumerate(epochs, start=1):
        if e == "E":
            scores.append(EpochScore(epoch=i, state="errored"))
        elif e == "U":
            scores.append(EpochScore(epoch=i, state="unscored"))
        else:
            scores.append(EpochScore(epoch=i, state="scored", value=float(e)))
    return InspectSample(sample_id, content or f"hash-{sample_id}", tuple(scores))


def _run(eval_id: str, samples: Samples, **fields: Any) -> InspectRun:
    defaults: dict[str, Any] = {
        "path": f"logs/{eval_id}.eval",
        "eval_id": eval_id,
        "task": "qa",
        "task_version": "1",
        "model": "mockllm/model",
        "dataset": "qa-set",
        "created": "2026-12-30T00:00:00+00:00",
        "scorer": "match",
        "scorer_key": None,
        "scorer_fingerprint": '{"name":"match"}',
        "samples": tuple(_sample(i, samples[i]) for i in sorted(samples)),
    }
    return InspectRun(**{**defaults, **fields})


def _each(values: Sequence[Epoch]) -> dict[str, list[Epoch]]:
    """One epoch per sample: s000, s001, ..."""
    return {f"s{i:03d}": [v] for i, v in enumerate(values)}


def _pair(base: Sequence[Epoch], cand: Sequence[Epoch]) -> tuple[InspectRun, InspectRun]:
    return _run("base", _each(base)), _run("cand", _each(cand))


# --- numbers ----------------------------------------------------------------------------------


def test_hand_checked_numbers() -> None:
    # 20 samples: the baseline passes 16, the candidate fails 6 of those and fixes 1 other.
    base: Sequence[Epoch] = [1] * 16 + [0] * 4
    cand: Sequence[Epoch] = [0] * 6 + [1] * 10 + [1] + [0] * 3
    c = compare_logs(*_pair(base, cand))
    assert (c.result.baseline, c.result.candidate) == (0.8, 0.55)
    assert c.result.delta == pytest.approx(-0.25)
    assert c.result.n == 20
    assert c.regressed == [f"s{i:03d}" for i in range(6)]
    assert c.improved == ["s016"]
    assert c.missing_as_zero is None
    # The normal approximation: sd(d) = sqrt(7/20 - 0.25^2) = 0.536, se = 0.120, so ±0.235.
    assert c.result.ci_low == pytest.approx(-0.485, abs=0.04)
    assert c.result.ci_high == pytest.approx(-0.015, abs=0.04)
    # MDE = (1.96 + 0.84) * se = 0.336
    assert c.mde == pytest.approx(0.336, abs=0.04)


def test_nothing_changed_is_a_pass_with_a_zero_width_interval_and_no_mde() -> None:
    values: Sequence[Epoch] = [1, 0] * 10
    c = compare_logs(*_pair(values, values))
    assert (c.result.delta, c.result.ci_low, c.result.ci_high) == (0.0, 0.0, 0.0)
    assert c.verdict == "pass"
    assert (c.regressed, c.improved) == ([], [])
    # The formula would say "a drop of 0.05 is caught 80% of the time" from no spread at all.
    assert c.mde is None
    assert c.notes == [
        "no sample's score changed, so the CI has zero width: this shows no change in these 20 "
        "samples, not that the two are equal"
    ]


def test_a_constant_shift_has_no_mde_and_no_such_note() -> None:
    c = compare_logs(*_pair([0.5] * 20, [0.75] * 20))
    assert (c.result.ci_low, c.result.ci_high) == (0.25, 0.25)
    assert (c.mde, c.notes) == (None, [])


def test_the_same_numbers_as_the_gate() -> None:
    settings = GateSettings(
        _env_file=None, judge_model=None, judge_version=None, max_usd_per_gate_run=None
    )
    cfg = load_config(REPO / "agentgate.yaml", settings=settings)
    rng = np.random.default_rng(3)
    sides: list[dict[str, list[Epoch]]] = [
        {f"s{i:03d}": [float(v) for v in rng.uniform(0, 1, 3)] for i in range(37)} for _ in range(2)
    ]
    runs = [
        RunData(
            run=stored_run(f"run-{k}"),
            rows=[
                case_row(i, r, metrics={"answer_correctness": float(v)})
                for i, values in side.items()
                for r, v in enumerate(values)
            ],
        )
        for k, side in enumerate(sides)
    ]
    gate = next(
        m for m in compare_runs(runs[0], runs[1], cfg).metrics if m.metric == "answer_correctness"
    )
    c = compare_logs(
        _run("base", sides[0]),
        _run("cand", sides[1]),
        max_drop=cfg.gates["answer_correctness"].max_regression or 0,
        confidence=cfg.stats.confidence,
        resamples=cfg.stats.resamples,
        seed=cfg.stats.seed,
    )
    r = c.result
    assert (r.baseline, r.candidate, r.delta) == (gate.baseline, gate.candidate, gate.delta)
    assert (r.ci_low, r.ci_high, r.n) == (gate.ci_low, gate.ci_high, gate.n_cases)
    assert c.mde == gate.mde


def test_the_seed_makes_it_reproducible() -> None:
    rng = np.random.default_rng(0)
    base, cand = _pair(list(rng.uniform(0, 1, 40)), list(rng.uniform(0, 1, 40)))
    first = compare_logs(base, cand, seed=1)
    assert compare_logs(base, cand, seed=1) == first
    other = compare_logs(base, cand, seed=2)
    assert other.result.delta == first.result.delta
    assert other.result.ci_low != first.result.ci_low


# --- the sample is the unit -------------------------------------------------------------------


def test_duplicated_epochs_add_no_evidence() -> None:
    base, cand = _each([1] * 12 + [0] * 8), _each([0] * 5 + [1] * 10 + [0] * 5)
    once = compare_logs(_run("base", base), _run("cand", cand))
    four = compare_logs(
        _run("base", {i: v * 4 for i, v in base.items()}, epochs=4),
        _run("cand", {i: v * 4 for i, v in cand.items()}, epochs=4),
    )
    assert four.result == once.result
    assert four.result.n == 20
    assert (four.verdict, four.mde) == (once.verdict, once.mde)


def test_partial_epochs_average_the_scored_ones() -> None:
    base = {f"s{i}": [1.0, 1.0] for i in range(10)}
    cand: Samples = {**base, "s0": [1.0, "E"], "s1": [0.0, 1.0], "s2": [1.0, "U"]}
    c = compare_logs(_run("base", base), _run("cand", cand))
    assert c.result.n == 10
    assert c.result.delta == pytest.approx(-0.05)  # s1 only: 0.5 / 10
    assert c.regressed == ["s1"]  # s0's scored epoch did not fall
    assert c.candidate_counts.partial == 2
    assert (c.candidate_counts.errored, c.candidate_counts.unscored) == (0, 0)
    assert c.missing_as_zero is not None
    assert c.missing_as_zero.n == 10
    assert c.missing_as_zero.delta == pytest.approx(-0.15)  # s0, s1 and s2


# --- sample ids and counts --------------------------------------------------------------------


def test_int_and_str_ids_are_different_samples() -> None:
    shared = _each([1.0] * 10)
    base = _run("base", {**shared, "1": [1.0]})
    cand = _run("cand", {**shared, '"1"': [0.0]})
    with pytest.raises(NotComparableError) as e:
        compare_logs(base, cand)
    assert e.value.reasons == [
        "1 sample only in the baseline: 1",
        '1 sample only in the candidate: "1"',
    ]
    c = compare_logs(base, cand, allow_partial=True)
    assert (c.result.n, c.result.delta) == (10, 0.0)


def test_count_identities() -> None:
    base = _run("base", {**_each(["E", "U", 1, 1, 1, 1]), "only-base": ["E"]})
    cand = _run(
        "cand",
        {
            **_each([1, 1, "E", "U", 1, 1]),
            "s004": [1, "E"],
            "s005": ["U", "E"],
            "only-cand-1": [1],
            "only-cand-2": ["U"],
        },
    )
    c = compare_logs(base, cand, allow_partial=True)
    assert c.baseline_counts == SideCounts(
        total=7, matched=6, unmatched=1, errored=1, unscored=1, partial=0
    )
    # s005 has no score and one error: errored, not unscored and not partial.
    assert c.candidate_counts == SideCounts(
        total=8, matched=6, unmatched=2, errored=2, unscored=1, partial=1
    )
    for side in (c.baseline_counts, c.candidate_counts):
        assert side.matched + side.unmatched == side.total
        assert side.errored + side.unscored <= side.matched
    assert c.result.n == 1  # only s004 has a score on both sides
    assert c.missing_as_zero is not None
    assert c.missing_as_zero.n == 6  # every matched sample


def test_errors_of_unmatched_samples_are_not_counted() -> None:
    base = _run("base", {**_each([1.0] * 10), "extra": ["E"]})
    c = compare_logs(base, _run("cand", _each([1.0] * 10)), allow_partial=True)
    assert c.baseline_counts.errored == 0
    assert c.missing_as_zero is None
    assert c.verdict == "pass"


# --- stop rules and notes ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"eval_id": "base"}, "both logs are the same run (eval_id base)"),
        ({"task": "math"}, "different tasks: qa vs math"),
        ({"task_version": "2"}, "different task versions: 1 vs 2"),
        ({"scorer": "f1", "scorer_fingerprint": "{}"}, "different scorers: match vs f1"),
        ({"scorer_key": "acc"}, "different score keys: None vs acc"),
        (
            {"scorer_fingerprint": "{}"},
            'scorer match has different settings: {"name":"match"} vs {}',
        ),
    ],
)
def test_each_stop_rule(change: dict[str, Any], reason: str) -> None:
    base, cand = _pair([1.0] * 10, [1.0] * 10)
    with pytest.raises(NotComparableError) as e:
        compare_logs(base, replace(cand, **change), allow_partial=True)
    assert e.value.reasons == [reason]


def test_the_same_id_with_other_content_stops_even_when_partial() -> None:
    base, cand = _pair([1.0] * 12, [1.0] * 12)
    changed = tuple(replace(s, content_hash="other") for s in cand.samples[:7]) + cand.samples[7:]
    with pytest.raises(NotComparableError) as e:
        compare_logs(base, replace(cand, samples=changed), allow_partial=True)
    assert e.value.reasons == [
        "7 samples with the same id but different content: s000, s001, s002, s003, s004 and 2 more"
    ]


def test_every_reason_is_reported_at_once() -> None:
    base = _run("same", _each([1.0] * 10))
    cand = _run(
        "same",
        {**_each([1.0] * 9), "new": [1.0]},
        task="math",
        task_version="2",
        scorer_key="acc",
        scorer_fingerprint="{}",
    )
    changed = tuple(
        replace(s, content_hash="other") if s.sample_id == "s000" else s for s in cand.samples
    )
    cand = replace(cand, samples=changed)
    with pytest.raises(NotComparableError) as e:
        compare_logs(base, cand)
    starts = [
        "both logs are the same run",
        "different tasks",
        "different task versions",
        "scorer match has different settings",
        "different score keys",
        "1 sample with the same id but different content",
        "1 sample only in the baseline",
        "1 sample only in the candidate",
    ]
    assert len(e.value.reasons) == len(starts)
    for reason, start in zip(e.value.reasons, starts, strict=True):
        assert reason.startswith(start), reason


def test_differences_that_only_deserve_a_note() -> None:
    base = _run("base", _each([1.0] * 10), task_args={"a": "1", "b": "2"}, inspect_version="0.3.1")
    cand = _run(
        "cand",
        {**_each([1.0] * 9 + [0.5]), "new": [0.0]},
        dataset="other",
        task_args={"a": "1", "b": "3", "c": "4"},
        epochs=2,
        inspect_version="0.3.2",
        model="mockllm/other",
    )
    c = compare_logs(base, cand, allow_partial=True)
    assert c.notes == [
        "different dataset names: qa-set vs other",
        "different task args: b 2 vs 3, c not set vs 4",
        "different epochs per sample: 1 vs 2",
        "different Inspect versions: 0.3.1 vs 0.3.2",
        "partial comparison: 0 samples only in the baseline and 1 only in the candidate "
        "are left out",
    ]
    assert c.verdict == "pass"
    same = compare_logs(*_pair([1.0] * 10, [1.0] * 9 + [0.5]))
    assert same.notes == []


# --- verdicts ---------------------------------------------------------------------------------


def test_a_clear_drop_blocks() -> None:
    c = compare_logs(*_pair([1.0] * 20, [0.0] * 10 + [1.0] * 10))
    assert c.verdict == "block"
    assert c.result.ci_high is not None and c.result.ci_high < 0
    assert c.reason.startswith(
        "the score fell by 0.500, more than the allowed 0.05, and the 95% CI"
    )
    assert c.reason.endswith("excludes 0")


def test_a_noisy_drop_warns() -> None:
    # 5 fell, 3 rose: delta -0.1, far from significant.
    base: Sequence[Epoch] = [1] * 5 + [0] * 3 + [1] * 12
    cand: Sequence[Epoch] = [0] * 5 + [1] * 3 + [1] * 12
    c = compare_logs(*_pair(base, cand))
    assert c.result.delta == pytest.approx(-0.1)
    assert c.result.ci_high is not None and c.result.ci_high > 0
    assert c.verdict == "warn"
    assert "includes 0" in c.reason


def test_an_improvement_passes() -> None:
    c = compare_logs(*_pair([0.0] * 10 + [1.0] * 10, [1.0] * 20))
    assert c.verdict == "pass"
    assert c.reason == "the change of +0.500 is within the allowed drop of 0.05"


def test_exactly_at_the_threshold_passes() -> None:
    # 0.9 - 0.8 is -0.09999999999999998 or so: float dust must not decide either way.
    base, cand = _pair([0.9] * 20, [0.8] * 20)
    at = compare_logs(base, cand, max_drop=0.1)
    assert at.result.ci_high is not None and at.result.ci_high < 0
    assert at.verdict == "pass"
    assert compare_logs(base, cand, max_drop=0.0999).verdict == "block"


@pytest.mark.parametrize("delta", [-0.2, -0.05 - 1e-9, -0.05, -0.05 + 1e-9, 0.0, 0.1])
@pytest.mark.parametrize("high", [-0.01, 0.0, 0.01])
def test_the_rule_is_the_gates_rule(delta: float, high: float) -> None:
    gate = decide_metric(
        MetricComparison(
            metric="m",
            kind="absolute",
            baseline=0.5,
            candidate=0.5 + delta,
            delta=delta,
            ci_low=-0.4,
            ci_high=high,
            n_cases=20,
        ),
        GateRule(max_regression=0.05),
    )
    ours = IntervalResult(
        baseline=0.5, candidate=0.5 + delta, delta=delta, ci_low=-0.4, ci_high=high, n=20
    )
    assert compare._verdict(ours, 0.05) == gate.verdict


# --- no verdict -------------------------------------------------------------------------------


def test_no_samples_in_common() -> None:
    base, cand = _run("base", {"a": [1.0]}), _run("cand", {"b": [1.0]})
    c = compare_logs(base, cand, allow_partial=True)
    assert (c.verdict, c.reason) == ("no_verdict", "the logs have no samples in common")
    assert c.result == IntervalResult(
        baseline=None, candidate=None, delta=None, ci_low=None, ci_high=None, n=0
    )
    assert (c.mde, c.missing_as_zero, c.notes[1:]) == (None, None, [])


def test_no_sample_scored_on_both_sides() -> None:
    c = compare_logs(*_pair([1.0] * 5 + ["U"] * 5, ["U"] * 5 + [1.0] * 5))
    assert (c.verdict, c.reason) == ("no_verdict", "no sample was scored in both logs")


def test_too_few_samples_have_a_difference_but_no_interval() -> None:
    c = compare_logs(*_pair([1.0] * 9, [0.0] * 9))
    assert c.verdict == "no_verdict"
    assert c.reason == "only 9 samples scored in both logs, below the minimum of 10"
    assert (c.result.delta, c.result.ci_low, c.result.ci_high, c.mde) == (-1.0, None, None, None)
    assert compare_logs(*_pair([1.0] * 10, [0.0] * 10)).verdict == "block"


@pytest.mark.parametrize("side", ["baseline", "candidate"])
@pytest.mark.parametrize(
    ("missing", "text"),
    [
        (["E"] * 3, "3 errored and 0 unscored"),
        (["U"] * 3, "0 errored and 3 unscored"),
        (["E", "U", "U"], "1 errored and 2 unscored"),
    ],
)
def test_too_many_missing_on_either_side(side: str, missing: list[Epoch], text: str) -> None:
    clean: Sequence[Epoch] = [1.0] * 50
    broken: Sequence[Epoch] = [1.0] * 47 + missing
    base, cand = _pair(broken, clean) if side == "baseline" else _pair(clean, broken)
    c = compare_logs(base, cand)
    assert c.verdict == "no_verdict"
    assert c.reason == (
        f"the {side} has {text} of 50 matched samples (6.0%), above the limit of 5%"
    )


def test_a_missing_share_exactly_at_the_limit_is_accepted() -> None:
    c = compare_logs(*_pair([0.0] * 20, [0.0] * 19 + ["E"]))  # 5% exactly, all scores 0
    assert c.verdict == "pass"
    assert c.missing_as_zero is not None and c.missing_as_zero.n == 20


def test_errors_on_the_samples_it_would_fail_are_never_a_pass() -> None:
    """The trap of inspect_ai #7530: the candidate crashes on exactly what it would get wrong."""
    base: Sequence[Epoch] = [1.0] * 24 + [0.0] * 6
    cand: Sequence[Epoch] = ["E"] * 12 + [1.0] * 14 + [0.0] * 4
    c = compare_logs(*_pair(base, cand))
    assert (
        c.result.delta is not None and c.result.delta > 0
    )  # the naive paired result: an improvement
    assert c.improved and not c.regressed
    assert c.verdict == "no_verdict"
    assert "12 errored and 0 unscored of 30" in c.reason
    # Even when that many missing samples are accepted.
    c = compare_logs(*_pair(base, cand), max_missing_rate=1)
    assert c.missing_as_zero is not None
    assert c.missing_as_zero.n == 30
    assert c.missing_as_zero.delta == pytest.approx(-10 / 30)
    assert c.verdict == "no_verdict"
    assert c.reason == (
        "the candidate has 12 errored, 0 unscored and 0 partly scored samples, and counting the "
        "missing scores as 0 changes the verdict from pass to block: leaving them out makes the "
        "candidate look better"
    )


def test_unscored_samples_hide_a_regression_just_like_errors() -> None:
    c = compare_logs(*_pair([1.0] * 20, ["U"] * 8 + [1.0] * 12))
    assert (c.result.n, c.result.delta) == (12, 0.0)  # looks like nothing changed
    assert c.verdict == "no_verdict"
    assert c.reason == (
        "the candidate has 0 errored and 8 unscored of 20 matched samples (40.0%), "
        "above the limit of 5%"
    )


def test_missing_samples_under_the_limit_can_still_flip_the_verdict() -> None:
    # 100 samples: 4 real failures (-0.04 passes), and 4 unscored (4%, under the 5% limit).
    base: Sequence[Epoch] = [1.0] * 100
    cand: Sequence[Epoch] = [0.0] * 4 + ["U"] * 4 + [1.0] * 92
    c = compare_logs(*_pair(base, cand))
    assert c.result.delta == pytest.approx(-4 / 96)
    assert c.missing_as_zero is not None
    assert c.missing_as_zero.n == 100
    assert c.missing_as_zero.delta == pytest.approx(-0.08)
    assert c.verdict == "no_verdict"
    assert c.reason == (
        "the candidate has 0 errored, 4 unscored and 0 partly scored samples, and counting the "
        "missing scores as 0 changes the verdict from pass to block: leaving them out makes the "
        "candidate look better"
    )


def test_samples_unscored_on_both_sides_count_against_both() -> None:
    both: Sequence[Epoch] = ["U"] * 2 + [1.0] * 18
    c = compare_logs(*_pair(both, both))
    assert c.missing_as_zero is not None
    assert (c.result.n, c.missing_as_zero.n) == (18, 20)
    assert (c.missing_as_zero.baseline, c.missing_as_zero.delta) == (0.9, 0.0)
    assert c.reason == (
        "the baseline has 0 errored and 2 unscored of 20 matched samples (10.0%) and "
        "the candidate has 0 errored and 2 unscored of 20 matched samples (10.0%), "
        "above the limit of 5%"
    )
    assert compare_logs(*_pair(both, both), max_missing_rate=0.1).verdict == "pass"


def test_a_sample_with_no_epoch_at_all_is_unscored() -> None:
    samples: Samples = {**_each([1.0] * 19), "s019": []}
    c = compare_logs(_run("base", _each([1.0] * 20)), _run("cand", samples))
    assert c.candidate_counts.unscored == 1
    assert c.missing_as_zero is not None
    assert (c.missing_as_zero.n, c.missing_as_zero.candidate) == (20, 0.95)


def test_baseline_errors_that_make_the_candidate_look_worse() -> None:
    base: Sequence[Epoch] = ["E"] * 10 + [1.0] * 20
    cand: Sequence[Epoch] = [1.0] * 10 + [0.0] * 6 + [1.0] * 14
    c = compare_logs(*_pair(base, cand), max_missing_rate=0.5)
    assert c.verdict == "no_verdict"
    assert c.reason == (
        "the baseline has 10 errored, 0 unscored and 0 partly scored samples, and counting the "
        "missing scores as 0 changes the verdict from block to pass: leaving them out makes the "
        "candidate look worse"
    )


@pytest.mark.parametrize("state", ["E", "U"])
def test_missing_epochs_can_change_the_verdict_with_no_sample_lost(state: str) -> None:
    base = {f"s{i:03d}": [1.0, 1.0] for i in range(20)}
    cand: Samples = {i: [1.0, state] if k < 8 else [1.0, 1.0] for k, i in enumerate(base)}
    c = compare_logs(_run("base", base), _run("cand", cand))
    # No sample is wholly missing, so the missing-rate rule can't see it.
    assert (c.candidate_counts.errored, c.candidate_counts.unscored) == (0, 0)
    assert c.result.delta == 0
    assert c.verdict == "no_verdict"
    assert c.reason.startswith(
        "the candidate has 0 errored, 0 unscored and 8 partly scored samples, and counting the "
        "missing scores as 0 changes the verdict from pass to block"
    )


def test_missing_scores_that_change_nothing_leave_the_verdict() -> None:
    c = compare_logs(*_pair([1.0] * 40, [0.0] * 20 + [1.0] * 19 + ["E"]))
    assert c.missing_as_zero is not None
    assert (c.result.n, c.missing_as_zero.n) == (39, 40)
    assert c.verdict == "block"


def test_the_order_of_the_no_verdict_reasons() -> None:
    # All three apply: 9 paired, most of the candidate errored, and errors flip the verdict.
    base, cand = _pair([1.0] * 30, [1.0] * 9 + ["E"] * 21)
    assert "below the minimum of 10" in compare_logs(base, cand).reason
    assert "above the limit" in compare_logs(base, cand, min_samples=9).reason
    last = compare_logs(base, cand, min_samples=9, max_missing_rate=0.7)
    assert "from pass to block" in last.reason
    assert last.verdict == "no_verdict"


# --- options ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "options",
    [
        {"max_drop": -0.01},
        {"max_drop": 1.01},
        {"max_drop": float("nan")},
        {"max_missing_rate": -0.01},
        {"max_missing_rate": 1.01},
        {"min_samples": 1},
        {"confidence": 0.0},
        {"confidence": 1.0},
        {"resamples": 0},
    ],
)
def test_options_out_of_range(options: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=next(iter(options))):
        compare_logs(*_pair([1.0] * 10, [1.0] * 10), **options)


def test_large_logs_use_fewer_resamples_and_say_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(compare, "MAX_INDEX_CELLS", 40_000)
    c = compare_logs(*_pair([1.0] * 20, [1.0] * 19 + ["E"]), resamples=5000)
    assert c.resamples == 2000  # 40_000 // 20: the missing samples count too
    assert c.notes[0] == (
        "resamples reduced from 5000 to 2000 to limit memory (20 matched samples)"
    )


def test_the_resamples_formula() -> None:
    assert compare._resamples_for(2_000, 10_000) == 10_000  # exactly 20M
    assert compare._resamples_for(5_000, 10_000) == 4_000
    assert compare._resamples_for(200_000, 10_000) == 1_000  # never below 1000 ...
    assert compare._resamples_for(200_000, 500) == 500  # ... unless fewer were asked for
    assert compare._resamples_for(0, 10_000) == 10_000


def test_a_self_graded_run_says_how_to_fix_it() -> None:
    base, cand = _pair([1.0] * 20, [1.0] * 20)
    base = replace(base, scorer_fingerprint='{"grader": {"model_under_test": "a"}}')
    cand = replace(cand, scorer_fingerprint='{"grader": {"model_under_test": "b"}}')
    with pytest.raises(NotComparableError) as caught:
        compare_logs(base, cand)
    assert len(caught.value.reasons) == 2
    assert "--model-role grader=" in caught.value.reasons[1]
