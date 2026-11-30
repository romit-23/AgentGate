"""Agreement and Cohen's kappa, against hand-computed tables."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from agentgate.validation.agreement import (
    Pair,
    Table,
    kappa_interval,
    render_markdown,
    tabulate,
    validate,
    weighted,
)
from agentgate.validation.labels import Label
from agentgate.validation.sample import Sample
from tests.unit.judge_samples import SAMPLE_ID, make_item, make_sample


def _table(bp: int, jphf: int, jfhp: int, bf: int) -> Table:
    return Table(both_pass=bp, judge_pass_human_fail=jphf, judge_fail_human_pass=jfhp, both_fail=bf)


def test_kappa_matches_a_hand_computed_table() -> None:
    # Classic example: po = 35/50 = 0.7, pe = 0.5*0.6 + 0.5*0.4 = 0.5, kappa = 0.4.
    t = _table(20, 5, 10, 15)
    assert t.agreement == pytest.approx(0.7)
    assert t.kappa == pytest.approx(0.4)


def test_kappa_extremes() -> None:
    assert _table(10, 0, 0, 10).kappa == pytest.approx(1.0)
    assert _table(0, 10, 10, 0).kappa == pytest.approx(-1.0)
    # High agreement with skewed classes can still be a low kappa.
    skewed = _table(90, 5, 5, 0)
    assert skewed.agreement == pytest.approx(0.9)
    assert skewed.kappa is not None and skewed.kappa < 0


def test_kappa_is_undefined_when_both_raters_use_one_class() -> None:
    assert _table(35, 0, 0, 0).kappa is None
    assert _table(0, 0, 0, 35).kappa is None
    assert Table().kappa is None
    assert Table().agreement is None


def test_the_threshold_is_inclusive() -> None:
    pairs = [Pair("a", 0.7, True), Pair("b", 0.699, True), Pair("c", 0.7, False)]
    t = tabulate(pairs, 0.7)
    assert (t.both_pass, t.judge_fail_human_pass, t.judge_pass_human_fail) == (1, 1, 1)


def test_weighting_restores_the_population_fail_rate() -> None:
    t = weighted(_table(18, 2, 5, 10), 0.1)
    assert t is not None
    assert t.n == pytest.approx(1.0)
    assert t.judge_fail_human_pass + t.both_fail == pytest.approx(0.1)
    assert t.agreement == pytest.approx(0.9 * 18 / 20 + 0.1 * 10 / 15)


def test_weighting_needs_both_judge_classes() -> None:
    assert weighted(_table(20, 1, 0, 0), 0.1) is None
    assert weighted(_table(0, 0, 3, 4), 0.1) is None
    assert weighted(_table(20, 1, 0, 0), 0.0) is not None


def _pairs(table: Table) -> list[Pair]:
    cells = [
        (0.9, True, table.both_pass),
        (0.9, False, table.judge_pass_human_fail),
        (0.1, True, table.judge_fail_human_pass),
        (0.1, False, table.both_fail),
    ]
    return [Pair("x", j, h) for j, h, n in cells for _ in range(int(n))]


def test_kappa_interval_is_seeded_and_contains_the_estimate() -> None:
    t = _table(20, 2, 3, 10)
    first = kappa_interval(_pairs(t), 0.7, seed=3)
    assert first == kappa_interval(_pairs(t), 0.7, seed=3)
    assert first is not None and t.kappa is not None
    assert first[0] < t.kappa < first[1] <= 1.0


def test_no_interval_when_kappa_is_mostly_undefined() -> None:
    assert kappa_interval(_pairs(_table(35, 0, 0, 0)), 0.7, seed=3) is None
    assert kappa_interval([Pair("a", 0.9, True)], 0.7, seed=3) is None


def _label(item_id: str, c: str, g: str | None) -> Label:
    return Label.model_validate(
        {
            "sample_id": SAMPLE_ID,
            "item_id": item_id,
            "answer_correctness": c,
            "groundedness": g,
            "labeled_at": datetime.now(UTC),
        }
    )


def _sample(n: int = 35, fails: int = 12) -> Sample:
    return make_sample([make_item(i, *((0.2, 0.2) if i <= fails else ())) for i in range(1, n + 1)])


def _agreeing(sample: Sample) -> dict[str, Label]:
    out = {}
    for item in sample.items:
        good = (item.judge_scores["answer_correctness"] or 0) >= 0.7
        out[item.item_id] = _label(item.item_id, "yes" if good else "no", "yes" if good else "no")
    return out


def test_full_agreement_passes() -> None:
    sample = _sample()
    report = validate(SAMPLE_ID, sample, _agreeing(sample))
    assert report.verdict == "pass"
    assert [m.kappa for m in report.metrics] == [pytest.approx(1.0)] * 2
    assert all(m.weighted_agreement == pytest.approx(1.0) for m in report.metrics)


def test_one_metric_under_the_target_fails_the_validation() -> None:
    sample = _sample()
    labels = _agreeing(sample)
    for i in range(1, 13):  # the human accepts everything the judge called ungrounded
        labels[f"a{i:02d}"] = _label(f"a{i:02d}", "no", "yes" if i > 2 else "no")
    report = validate(SAMPLE_ID, sample, labels)
    assert [m.verdict for m in report.metrics] == ["pass", "fail"]
    assert report.verdict == "fail"
    assert report.metrics[1].disagreements == [f"a{i:02d}" for i in range(3, 13)]


def test_unsure_and_missing_labels_are_left_out_and_counted() -> None:
    sample = _sample()
    labels = _agreeing(sample)
    labels["a13"] = _label("a13", "unsure", "yes")
    del labels["a14"]
    correctness = validate(SAMPLE_ID, sample, labels).metrics[0]
    assert (correctness.labeled, correctness.unsure, correctness.missing) == (33, 1, 1)


def test_fewer_than_30_labels_is_incomplete_never_a_pass() -> None:
    sample = _sample()
    labels = {k: v for k, v in _agreeing(sample).items() if k <= "a29"}
    assert validate(SAMPLE_ID, sample, labels).verdict == "incomplete"


def test_an_undefined_kappa_is_incomplete() -> None:
    sample = _sample(fails=0)
    report = validate(SAMPLE_ID, sample, _agreeing(sample))
    assert report.verdict == "incomplete"
    assert report.metrics[0].agreement == pytest.approx(1.0)


def test_answers_without_a_judge_groundedness_do_not_count_for_it() -> None:
    sample = make_sample([make_item(i, grounded=None if i <= 5 else 1.0) for i in range(1, 36)])
    labels = {
        i.item_id: _label(i.item_id, "yes", "yes" if i.labels_groundedness else None)
        for i in sample.items
    }
    assert validate(SAMPLE_ID, sample, labels).metrics[1].labeled == 30


def test_markdown_names_the_numbers_and_the_provenance() -> None:
    sample = _sample()
    labels = _agreeing(sample)
    labels["a01"] = _label("a01", "yes", "no")
    md = render_markdown(validate(SAMPLE_ID, sample, labels), sample)
    assert "Judge validation: PASS" in md
    assert "a01 (gold-001, judge 0.20)" in md
    assert "fingerprint `fp`" in md
    assert "0.7" in md
