"""The judge-validation sample: composition, determinism, and what it refuses."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from agentgate.adapters.base import Case
from agentgate.config import ConfigError
from agentgate.validation.sample import (
    MIN_GROUNDEDNESS_ANSWERS,
    MIN_LABELS,
    Sample,
    StoredAnswer,
    draw_sample,
    read_sample,
    write_sample,
)

CATEGORIES = (
    ["factual"] * 20
    + ["multi_hop"] * 10
    + ["calculation"] * 8
    + ["out_of_kb"] * 7
    + ["approval_required"] * 5
)
CASES = [
    Case(id=f"gold-{i:03d}", category=cat, input=f"q{i}?", expected_answer=f"e{i}")
    for i, cat in enumerate(CATEGORIES, start=1)
]
CAT = {c.id: c.category for c in CASES}


def _answer(case_id: str, run: str, repeat: int, c: float, g: float | None) -> StoredAnswer:
    return StoredAnswer(
        run_id=run,
        version_id="v1",
        dataset_id="ds",
        judge_fingerprint="fp",
        case_id=case_id,
        repeat_idx=repeat,
        metrics={"answer_correctness": c, "groundedness": g},
        answer=f"answer {case_id} {run} {repeat}",
        retrieved_context=["chunk"] if g is not None else [],
        tool_calls=[
            {"name": "search_kb", "args": {"query": "x"}, "status": "ok", "output_preview": "doc"},
            {"name": "calculator", "args": {"expression": "1+1"}, "status": "ok"},
        ],
    )


def _answers(runs: tuple[str, ...] = ("r1", "r2")) -> list[StoredAnswer]:
    """Correctness fails on 15 cases and groundedness on 10, in one repeat each, like real runs."""
    out = []
    for run in runs:
        for n, case in enumerate(CASES):
            for k in range(3):
                g = None if case.category == "out_of_kb" else 0.2 if n % 5 == 0 and k == 0 else 1.0
                c = 0.1 if n % 10 in (1, 2, 5) and k == 1 else 0.9
                out.append(_answer(case.id, run, k, c, g))
    return out


def _draw(answers: list[StoredAnswer], size: int = 35, seed: int = 7) -> Sample:
    return draw_sample(answers, CASES, size=size, seed=seed, judge_model="m", git_sha="s")


def test_size_one_answer_per_case_and_enough_groundedness() -> None:
    sample = _draw(_answers())
    assert len(sample.items) == 35
    assert MIN_GROUNDEDNESS_ANSWERS > MIN_LABELS  # room for "unsure"
    assert len({i.case_id for i in sample.items}) == 35
    assert sum(i.labels_groundedness for i in sample.items) >= MIN_GROUNDEDNESS_ANSWERS
    assert [i.item_id for i in sample.items] == [f"a{n:02d}" for n in range(1, 36)]


def test_failed_answers_are_over_represented_up_to_the_caps() -> None:
    sample = _draw(_answers())
    c_fail = sum((i.judge_scores["answer_correctness"] or 0) < 0.7 for i in sample.items)
    g_fail = sum(
        s is not None and s < 0.7 for i in sample.items for s in [i.judge_scores["groundedness"]]
    )
    assert 8 <= c_fail <= 12  # "up to": some of these cases were used for their groundedness
    assert 8 <= g_fail <= 12
    pop = sample.population["answer_correctness"]
    assert pop.scored == 300
    assert pop.failed == 30
    assert c_fail / 35 > 2 * pop.fail_share


def test_every_category_is_in_the_sample() -> None:
    cats = Counter(CAT[i.case_id] for i in _draw(_answers()).items)
    assert set(cats) == set(CATEGORIES)
    assert cats["out_of_kb"] <= 35 - MIN_GROUNDEDNESS_ANSWERS


def test_same_seed_same_sample_whatever_the_row_order() -> None:
    answers = _answers()
    assert _draw(answers) == _draw(list(reversed(answers)))
    assert _draw(answers) != _draw(answers, seed=8)


def test_failed_answers_are_not_listed_first() -> None:
    """The order must not tell the labeler which answers the judge failed."""
    flags = [(i.judge_scores["answer_correctness"] or 0) < 0.7 for i in _draw(_answers()).items]
    assert flags[: sum(flags)] != [True] * sum(flags)


def test_population_counts_every_row_not_just_the_sampled_ones() -> None:
    sample = _draw(_answers())
    assert sample.population["groundedness"].scored == 300 - 7 * 3 * 2
    assert sample.run_ids == ["r1", "r2"]


def test_answers_the_judge_never_saw_are_left_out() -> None:
    answers = _answers()
    blank = [a.model_copy(update={"answer": "  "}) for a in answers if a.run_id == "r2"]
    sample = _draw([a for a in answers if a.run_id == "r1"] + blank)
    assert sample.run_ids == ["r1"]
    assert sample.population["answer_correctness"].scored == 150


def test_tool_lines_are_readable() -> None:
    item = _draw(_answers()).items[0]
    assert item.tools[0] == "search_kb(query=x) [ok]"
    assert item.tools[1].startswith("calculator(expression=1+1) [ok] ->")


@pytest.mark.parametrize("field", ["judge_fingerprint", "dataset_id"])
def test_mixed_judges_or_datasets_are_refused(field: str) -> None:
    answers = _answers()
    answers[0] = answers[0].model_copy(update={field: "other"})
    with pytest.raises(ConfigError, match="mix"):
        _draw(answers)


def test_unknown_cases_too_few_answers_and_tiny_samples_are_refused() -> None:
    answers = _answers()
    with pytest.raises(ConfigError, match="gold-999"):
        _draw([*answers, _answer("gold-999", "r1", 0, 1.0, 1.0)])
    with pytest.raises(ConfigError, match="only"):
        _draw([a for a in answers if a.case_id < "gold-020"])
    with pytest.raises(ConfigError, match="at least"):
        _draw(answers, size=10)
    with pytest.raises(ConfigError, match="no judged"):
        _draw([])


def test_write_then_read_and_never_overwrite(tmp_path: Path) -> None:
    path = tmp_path / "judge" / "sample.json"
    sample = _draw(_answers())
    sample_id = write_sample(path, sample)
    assert read_sample(path) == (sample_id, sample)
    with pytest.raises(ConfigError, match="already exists"):
        write_sample(path, sample)
    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    assert read_sample(path)[0] != sample_id


def test_unreadable_samples_are_config_errors(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read"):
        read_sample(tmp_path / "nope.json")
    (tmp_path / "bad.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ConfigError, match="not a judge-validation sample"):
        read_sample(tmp_path / "bad.json")
