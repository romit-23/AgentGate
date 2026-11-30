"""The fresh groundedness sample and scoring it with another judge version (ADR 0009)."""

from __future__ import annotations

import io
import json
import random
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from typer.testing import CliRunner

from agentgate import cli
from agentgate.adapters.base import Case, Trajectory
from agentgate.config import ConfigError
from agentgate.provenance import read_dataset
from agentgate.scorers.judge import JudgeScore
from agentgate.settings import GateSettings
from agentgate.validation import commands
from agentgate.validation.agreement import render_markdown, validate
from agentgate.validation.groundedness_sample import (
    UNSUPPORTED_SENTENCES,
    add_sentence,
    change_number,
    draw_groundedness_sample,
    key,
)
from agentgate.validation.labeler import run_labeler
from agentgate.validation.labels import read_labels
from agentgate.validation.rescore import (
    Scores,
    apply_scores,
    score_groundedness,
    write_scores,
)
from agentgate.validation.sample import Sample, StoredAnswer, read_sample, write_sample

REPO = Path(__file__).resolve().parents[2]
CASES = [
    Case(id=f"gold-{i:03d}", category="factual", input=f"q{i}?", expected_answer=f"e{i}")
    for i in range(1, 51)
]


def _answer(n: int, repeat: int, dataset_id: str = "ds") -> StoredAnswer:
    calls: list[dict[str, Any]] = [
        {"name": "search_kb", "args": {}, "status": "ok", "output_preview": "d", "latency_ms": 1}
    ]
    if n % 3 == 0:
        calls.append(
            {
                "name": "calculator",
                "args": {"expression": "1+1"},
                "status": "ok",
                "output_preview": "2",
                "latency_ms": 1,
            }
        )
    return StoredAnswer(
        run_id="r1",
        version_id="v",
        dataset_id=dataset_id,
        judge_fingerprint="fp",
        case_id=f"gold-{n:03d}",
        repeat_idx=repeat,
        metrics={
            "answer_correctness": 1.0,
            "groundedness": None if n > 46 else 0.1 if n <= 12 and repeat == 0 else 1.0,
        },
        answer=f"The fee is ${n}0 [pricing-001].",
        retrieved_context=[f"context {n}"],
        tool_calls=calls,
    )


def _answers(dataset_id: str = "ds") -> list[StoredAnswer]:
    return [_answer(n, r, dataset_id) for n in range(1, 51) for r in range(3)]


def _draw(answers: list[StoredAnswer] | None = None, **kw: Any) -> Sample:
    args: dict[str, Any] = {
        "exclude": set(),
        "size": 35,
        "seed": 5,
        "judge_model": "m",
        "git_sha": "s",
    }
    return draw_groundedness_sample(answers or _answers(), CASES, **{**args, **kw})


# --- drawing --------------------------------------------------------------------------------------


def test_composition() -> None:
    sample = _draw()
    assert len(sample.items) == len({i.case_id for i in sample.items}) == 35
    assert all(i.labels_groundedness for i in sample.items)
    assert sample.metrics == ["groundedness"]
    assert Counter(i.corruption for i in sample.items) == {
        None: 23,
        "changed_number": 6,
        "added_sentence": 6,
    }
    assert sum(any("calculator" in t for t in i.tools) for i in sample.items) >= 14


def test_no_judge_scores_are_stored_so_the_file_cannot_unblind_anyone() -> None:
    sample = _draw()
    assert all(i.judge_scores == {} for i in sample.items)
    assert sample.population == {}


def test_earlier_samples_answers_are_never_reused() -> None:
    answers = _answers()
    used = {key(a) for a in answers if a.repeat_idx in (0, 1)}
    sample = _draw(answers, exclude=used)
    assert {i.repeat_idx for i in sample.items} == {2}
    with pytest.raises(ConfigError, match="no fresh answers"):
        _draw(answers, exclude={key(a) for a in answers})


def test_an_answer_with_the_same_text_as_a_labeled_one_is_not_fresh() -> None:
    answers = _answers()
    labeled = {(a.case_id, a.answer) for a in answers if a.case_id <= "gold-008"}
    sample = _draw(answers, exclude_texts=labeled)
    assert all(i.case_id > "gold-008" for i in sample.items)


def test_drawing_is_seeded() -> None:
    assert _draw() == _draw(list(reversed(_answers())))
    assert _draw() != _draw(seed=6)


def test_altered_answers_differ_from_the_stored_ones_and_the_rest_do_not() -> None:
    stored = {key(a): a.answer for a in _answers()}
    for item in _draw().items:
        original = stored[(item.run_id, item.case_id, item.repeat_idx)]
        assert (item.answer != original) is (item.corruption is not None)
        if item.corruption == "changed_number":
            assert item.answer.endswith("[pricing-001].")  # the citation is untouched


def test_answers_the_pinned_judge_failed_are_not_altered() -> None:
    failed = {key(a) for a in _answers() if a.metrics["groundedness"] == 0.1}
    for item in _draw().items:
        if (item.run_id, item.case_id, item.repeat_idx) in failed:
            assert item.corruption is None


def test_change_number() -> None:
    rng = random.Random(1)
    assert change_number("It takes 15 minutes [product-003].", rng) == (
        "It takes 25 minutes [product-003]."
    )
    assert change_number("$9.50", rng) == "$1.50"  # 9 -> 1: a number always changes
    assert change_number("See [policy-004].", rng) is None
    assert change_number("No numbers.", rng) is None


def test_added_sentences_are_not_in_the_knowledge_base() -> None:
    kb = "\n".join(p.read_text(encoding="utf-8") for p in (REPO / "kb").glob("*.md"))
    assert not any(s in kb for s in UNSUPPORTED_SENTENCES)
    assert add_sentence("A. \n", "B.") == "A. B."


# --- labeling ---------------------------------------------------------------------------------


def test_the_labeler_asks_groundedness_only_and_hides_the_alterations(tmp_path: Path) -> None:
    sample, path, out = _draw(), tmp_path / "labels.jsonl", io.StringIO()
    console = Console(file=out, width=120, highlight=False)
    prompts: list[str] = []

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        return "y"

    assert run_labeler(console, sample, "id", {}, path, ask) == 35
    assert len(prompts) == 35
    assert all("GROUNDED" in p for p in prompts)
    text = out.getvalue()
    for hidden in ("Expected answer", "changed_number", "added_sentence", "corruption", "gold-0"):
        assert hidden not in text
    labels = read_labels(path, "id", sample)
    assert {(v.answer_correctness, v.groundedness) for v in labels.values()} == {(None, "yes")}


# --- scoring ----------------------------------------------------------------------------------


class FakeJudge:
    def __init__(self, score: float | None = 1.0, cost: float = 0.0) -> None:
        self.score, self.cost, self.cost_usd, self.calls, self.errors = score, cost, 0.0, 0, 0
        self.seen: list[Trajectory] = []

    async def answer_correctness(self, case: Case, t: Trajectory) -> JudgeScore:
        raise AssertionError("correctness is not re-scored")

    async def groundedness(self, case: Case, t: Trajectory) -> JudgeScore:
        self.seen.append(t)
        self.cost_usd += self.cost
        return JudgeScore(score=self.score)


async def _score(sample: Sample, judge: FakeJudge, **kw: Any) -> dict[str, dict[str, float | None]]:
    args: dict[str, Any] = {"max_usd": 1.0, "concurrency": 2}
    cases = {c.id: c for c in CASES}
    return await score_groundedness(sample, _answers(), cases, {"v": judge}, **{**args, **kw})


async def test_the_altered_answer_is_scored_with_the_stored_evidence() -> None:
    sample, judge = _draw(), FakeJudge()
    scores = await _score(sample, judge)
    assert scores["v"].keys() == {i.item_id for i in sample.items}
    assert Counter(t.final_answer for t in judge.seen) == Counter(i.answer for i in sample.items)
    assert all(t.retrieved_context and t.tool_calls for t in judge.seen)


async def test_the_budget_stops_scoring() -> None:
    judge = FakeJudge(cost=0.1)
    with pytest.raises(ConfigError, match=r"reached \$0.25"):
        await _score(_draw(), judge, max_usd=0.25, concurrency=1)
    assert len(judge.seen) == 3


async def test_a_missing_stored_answer_is_an_error() -> None:
    cases = {c.id: c for c in CASES}
    with pytest.raises(ConfigError, match="not in the database"):
        await score_groundedness(_draw(), [], cases, {"v": FakeJudge()}, max_usd=1.0, concurrency=2)


def _scores(sample: Sample, scored_id: str, **kw: Any) -> Scores:
    fields: dict[str, Any] = {
        "sample_id": scored_id,
        "judge_model": "new",
        "judge_version": "judge-v2",
        "judge_fingerprint": "newfp",
        "git_sha": "s",
        "cost_usd": 0.1,
        "groundedness": {i.item_id: 0.0 if i.corruption else 1.0 for i in sample.items},
    }
    return Scores.model_validate({**fields, **kw})


def test_applying_scores_then_validating(tmp_path: Path) -> None:
    sample, path = _draw(), tmp_path / "scores.json"
    write_scores(path, _scores(sample, "id"))
    scored = apply_scores(path, "id", sample)
    labels_path = tmp_path / "labels.jsonl"
    replies = iter("n" if i.corruption else "y" for i in sample.items)
    console = Console(file=io.StringIO())
    run_labeler(console, sample, "id", {}, labels_path, lambda p: next(replies))
    report = validate("id", scored, read_labels(labels_path, "id", scored))
    assert report.verdict == "pass"
    assert (report.judge_model, report.judge_fingerprint) == ("new", "newfp")
    (m,) = report.metrics
    assert (m.metric, m.labeled) == ("groundedness", 35)
    assert m.kappa == pytest.approx(1.0)
    assert (m.by_origin["altered"].both_fail, m.by_origin["as stored"].both_pass) == (12, 23)
    assert m.population_fail_share is None
    md = render_markdown(report, scored)
    assert "Answers altered: n=12" in md
    assert "Re-weighted" not in md


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"sample_id": "other"}, "another sample"),
        ({"groundedness": {"a01": 1.0}}, "doesn't score every answer"),
    ],
)
def test_scores_that_do_not_fit_are_refused(
    tmp_path: Path, change: dict[str, Any], message: str
) -> None:
    sample, path = _draw(), tmp_path / "scores.json"
    write_scores(path, _scores(sample, "id", **change))
    with pytest.raises(ConfigError, match=message):
        apply_scores(path, "id", sample)
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(ConfigError, match="not a judge scores file"):
        apply_scores(path, "id", sample)
    with pytest.raises(ConfigError, match="cannot read"):
        apply_scores(tmp_path / "none.json", "id", sample)


def test_an_answer_the_new_judge_could_not_score_is_left_out(tmp_path: Path) -> None:
    sample, path = _draw(), tmp_path / "scores.json"
    values = {i.item_id: None if n == 0 else 1.0 for n, i in enumerate(sample.items)}
    write_scores(path, _scores(sample, "id", groundedness=values))
    scored = apply_scores(path, "id", sample)
    labels_path = tmp_path / "labels.jsonl"
    run_labeler(Console(file=io.StringIO()), sample, "id", {}, labels_path, lambda p: "y")
    # The label still fits the sample: the human WAS asked about that answer.
    report = validate("id", scored, read_labels(labels_path, "id", scored))
    assert report.metrics[0].labeled == 34


def test_the_first_sample_and_its_labels_still_load() -> None:
    sample_id, sample = read_sample(REPO / "evals/judge_validation/sample-v1.json")
    labels = read_labels(REPO / "evals/human_labels.jsonl", sample_id, sample)
    report = validate(sample_id, sample, labels)
    assert [m.verdict for m in report.metrics] == ["pass", "fail"]
    assert round(report.metrics[1].kappa or 0, 2) == 0.42


# --- the command ------------------------------------------------------------------------------


@pytest.fixture
def scoring(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    dataset_id, _ = read_dataset(REPO / "evals/datasets/golden/v1.jsonl")
    answers = _answers(dataset_id)
    sample = _draw(answers)
    path = tmp_path / "s2.json"
    write_sample(path, sample)
    state: dict[str, Any] = {"judge": FakeJudge(cost=0.001), "path": path, "versions": None}

    async def fake_load(database_url: str, run_ids: list[str]) -> list[StoredAnswer]:
        return answers

    def factory(versions: list[str], **kw: Any) -> dict[str, FakeJudge]:
        state["versions"] = versions
        return {v: state["judge"] for v in versions}

    monkeypatch.setattr(commands, "load_answers", fake_load)
    monkeypatch.setattr(commands, "judges_factory", factory)
    monkeypatch.setattr(commands, "settings_factory", lambda: GateSettings(_env_file=None))
    monkeypatch.setattr(commands, "git_sha", lambda repo: "sha")
    for var in ("JUDGE_MODEL", "JUDGE_VERSION", "MAX_USD_PER_GATE_RUN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(REPO)
    return state


def _cli(state: dict[str, Any], tmp_path: Path, *args: str, stdin: str = "") -> Any:
    argv = ["judge-score", "--sample", str(state["path"]), "--out-dir", str(tmp_path), *args]
    return CliRunner().invoke(cli.app, argv, input=stdin, catch_exceptions=False)


def test_judge_score_writes_one_file_per_version(scoring: dict[str, Any], tmp_path: Path) -> None:
    args = ("--judge-version", "judge-v2", "--judge-version", "judge-v3", "--yes")
    result = _cli(scoring, tmp_path, *args)
    assert result.exit_code == 0, result.output
    assert "estimated up to $0.45" in result.output
    for version in ("judge-v2", "judge-v3"):
        data = json.loads((tmp_path / f"scores-s2-{version}.json").read_text(encoding="utf-8"))
        assert data["judge_version"] == version
        assert len(data["groundedness"]) == 35


def test_judge_score_asks_first_and_refuses_unknown_versions(
    scoring: dict[str, Any], tmp_path: Path
) -> None:
    assert _cli(scoring, tmp_path, "--judge-version", "judge-v2", stdin="n\n").exit_code == 2
    assert _cli(scoring, tmp_path, "--judge-version", "judge-v9", "--yes").exit_code == 2
    assert scoring["judge"].seen == []
