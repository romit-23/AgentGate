"""Reading Inspect AI logs: real log files, from mockllm runs or built by hand."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import inspect_ai.log
import pytest
from inspect_ai import Task, eval_retry, task
from inspect_ai import eval as inspect_eval
from inspect_ai import score as inspect_score
from inspect_ai.dataset import Sample
from inspect_ai.log import (
    EvalConfig,
    EvalDataset,
    EvalLog,
    EvalSample,
    EvalSpec,
    ProvenanceData,
    invalidate_samples,
    write_eval_log,
)
from inspect_ai.log._log import EvalSampleLimit, EvalScorer
from inspect_ai.model import ChatMessageUser, Model, ModelOutput, get_model
from inspect_ai.scorer import Score, Scorer, accuracy, match, model_graded_qa, scorer
from inspect_ai.solver import Generate, Solver, TaskState, generate, solver
from inspect_ai.util import LimitExceededError
from pydantic import BaseModel

from agentgate.inspect_logs.model import EpochScore, InspectLogError, InspectRun
from agentgate.inspect_logs.reader import read_run

CREATED = "2026-12-01T10:00:00+00:00"
CRASH = {"message": "boom", "traceback": "", "traceback_ansi": ""}


@pytest.fixture(autouse=True)
def _no_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`inspect_ai.eval` loads the first `.env` in the working directory or above it, and the
    repo's holds real keys: run outside the repo, and make Inspect find no `.env` at all."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("inspect_ai._util.dotenv.find_dotenv", lambda **_: "")


@pytest.fixture(autouse=True)
def _no_tokenizer_download(monkeypatch: pytest.MonkeyPatch) -> None:
    """mockllm counts the tokens of its input, and the first count downloads a tokenizer file."""
    monkeypatch.setattr("inspect_ai.model._model.count_text_tokens", len)


def sample(id: int | str = 1, value: Any = "C", epoch: int = 1, **fields: Any) -> EvalSample:
    data: dict[str, Any] = {
        "id": id,
        "epoch": epoch,
        "input": f"question {id}",
        "target": "a",
        "scores": {"match": Score(value=value)},
    }
    return EvalSample.model_validate(data | fields)


def make_log(*samples: EvalSample, **spec: Any) -> EvalLog:
    fields: dict[str, Any] = {
        "created": CREATED,
        "task": "demo",
        "model": "mockllm/sut",
        "dataset": EvalDataset(name="ds"),
        "config": EvalConfig(),
        "scorers": [EvalScorer(name="match")],
    }
    return EvalLog(status="success", eval=EvalSpec(**(fields | spec)), samples=list(samples))


def save(tmp_path: Path, log: EvalLog, name: str = "log.eval") -> Path:
    path = tmp_path / name
    write_eval_log(log, str(path))
    return path


def read(tmp_path: Path, *samples: EvalSample) -> InspectRun:
    return read_run(save(tmp_path, make_log(*samples)))


def fails(path: Path, expected: str, **options: str) -> None:
    with pytest.raises(InspectLogError) as caught:
        read_run(path, **options)
    message = str(caught.value)
    assert expected in message
    assert str(path) in message
    assert "\n" not in message


def mock_model(name: str) -> Model:
    """Always answers `GRADE: C`, so it works as the model under test and as a grader."""
    return get_model(
        name,
        custom_outputs=lambda *_: ModelOutput.from_content(name, "GRADE: C"),
        memoize=False,
    )


def run_eval(tmp_path: Path, scorers: Any, sut: str = "mockllm/sut", **options: Any) -> EvalLog:
    demo = Task(
        dataset=options.pop("dataset", [Sample("q", target="a")]),
        solver=options.pop("solver", generate()),
        scorer=scorers,
        name="demo",
    )
    log_dir = str(tmp_path / "logs")
    return inspect_eval(demo, model=mock_model(sut), display="none", log_dir=log_dir, **options)[0]


# --- a normal log ---


@pytest.mark.parametrize("name", ["log.eval", "log.json"])
def test_reads_the_header_and_the_sorted_samples(tmp_path: Path, name: str) -> None:
    log = make_log(
        sample("b", "I", epoch=2),
        sample("b", "C"),
        sample("a", "P"),
        eval_id="E1",
        task_version=3,
        task_args={"n": 2, "mode": "x"},
        config=EvalConfig(epochs=2),
        revision={"type": "git", "origin": "o", "commit": "abc123"},
        packages={"inspect_ai": "0.3.299"},
    )
    path = save(tmp_path, log, name)

    run = read_run(path)

    assert (run.path, run.eval_id, run.task, run.task_version) == (str(path), "E1", "demo", "3")
    assert (run.model, run.dataset, run.created) == ("mockllm/sut", "ds", CREATED)
    assert (run.scorer, run.scorer_key, run.epochs) == ("match", None, 2)
    assert run.task_args == {"n": "2", "mode": '"x"'}
    assert (run.git_commit, run.inspect_version) == ("abc123", "0.3.299")
    assert [s.sample_id for s in run.samples] == ["a", "b"]
    assert run.samples[0].epochs == (EpochScore(1, "scored", 0.5),)
    assert run.samples[1].epochs == (EpochScore(1, "scored", 1.0), EpochScore(2, "scored", 0.0))


def test_reads_a_real_eval_with_a_limit_and_epochs(tmp_path: Path) -> None:
    dataset = [Sample(f"q{i}", target="GRADE: C" if i % 2 else "x") for i in range(1, 6)]
    log = run_eval(tmp_path, match(location="any"), dataset=dataset, limit=2, epochs=2)

    run = read_run(log.location)

    assert (run.epochs, run.eval_id) == (2, log.eval.eval_id)
    assert run.inspect_version == log.eval.packages["inspect_ai"]
    assert [(s.sample_id, [e.value for e in s.epochs]) for s in run.samples] == [
        ("1", [1.0, 1.0]),
        ("2", [0.0, 0.0]),
    ]


def test_the_same_question_hashes_the_same_in_two_runs(tmp_path: Path) -> None:
    # Inspect gives every message a new random id.
    first, second = (
        read(tmp_path, sample(input=[ChatMessageUser(content="hi", id=id)])) for id in ("m1", "m2")
    )
    assert first.samples[0].content_hash == second.samples[0].content_hash


def test_a_change_past_the_summary_cut_changes_the_hash(tmp_path: Path) -> None:
    # Inspect's sample summaries keep only the first 5120 characters.
    first, second = (read(tmp_path, sample(input="x" * 6000 + end)) for end in "ab")
    assert first.samples[0].content_hash != second.samples[0].content_hash


@pytest.mark.parametrize("change", [{"target": "b"}, {"choices": ["a", "b"]}, {"input": "other"}])
def test_target_choices_and_input_are_in_the_hash(tmp_path: Path, change: dict[str, Any]) -> None:
    plain, changed = read(tmp_path, sample()), read(tmp_path, sample(**change))
    assert plain.samples[0].content_hash != changed.samples[0].content_hash


def test_heavy_fields_are_not_loaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[EvalLog] = []
    original = inspect_ai.log.read_eval_log

    def spy(*args: Any, **kwargs: Any) -> EvalLog:
        seen.append(original(*args, **kwargs))
        return seen[-1]

    monkeypatch.setattr(inspect_ai.log, "read_eval_log", spy)
    read(tmp_path, sample(messages=[ChatMessageUser(content="long")], store={"k": "v"}))
    assert seen[0].samples
    assert (seen[0].samples[0].messages, seen[0].samples[0].store) == ([], {})


# --- sample ids ---


def test_int_and_text_ids_stay_different(tmp_path: Path) -> None:
    # A `.eval` file names its entries by the id's text, so only `.json` can hold both at once.
    path = save(tmp_path, make_log(sample(1), sample("1"), sample("q-1")), "log.json")
    assert [s.sample_id for s in read_run(path).samples] == ['"1"', "1", "q-1"]
    assert read(tmp_path, sample("1")).samples[0].sample_id == '"1"'


def test_a_repeated_sample_is_an_error(tmp_path: Path) -> None:
    path = save(tmp_path, make_log(sample(1), sample(1, "I")), "log.json")
    fails(path, "sample 1, epoch 1: is in the log twice")


def test_epochs_of_one_sample_must_ask_the_same(tmp_path: Path) -> None:
    path = save(tmp_path, make_log(sample(1), sample(1, epoch=2, input="other")))
    fails(path, "differ between epochs")


# --- files that can't be used ---


def test_inspect_ai_is_imported_only_when_a_log_is_read() -> None:
    code = "import sys, agentgate.inspect_logs.reader; assert 'inspect_ai' not in sys.modules"
    repo = Path(__file__).resolve().parents[2]
    subprocess.run([sys.executable, "-c", code], check=True, cwd=repo)  # noqa: S603


def test_says_how_to_install_inspect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install = r'pip install --upgrade "agentgate-ci\[inspect\]"'
    monkeypatch.setitem(sys.modules, "inspect_ai.log", None)
    with pytest.raises(InspectLogError, match=f"inspect-ai is missing: {install}"):
        read_run(tmp_path / "log.eval")


def test_says_when_inspect_is_installed_but_broken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken_module = tmp_path / "inspect_ai"
    broken_module.mkdir()
    (broken_module / "__init__.py").write_text("import a_missing_dependency\n")
    for name in [name for name in sys.modules if name.split(".")[0] == "inspect_ai"]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(InspectLogError, match="can't be imported .*a_missing_dependency"):
        read_run(tmp_path / "log.eval")


def test_says_when_inspect_is_too_old(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class OldScorer(BaseModel):
        name: str

    monkeypatch.setattr("inspect_ai.log._log.EvalScorer", OldScorer)
    with pytest.raises(InspectLogError, match="older than 0.3.295"):
        read_run(tmp_path / "log.eval")


def test_missing_file_directory_and_other_file_types(tmp_path: Path) -> None:
    fails(tmp_path / "none.eval", "no such file")
    fails(tmp_path, "is a directory")
    other = tmp_path / "log.txt"
    other.write_text("x")
    fails(other, "expected a .eval or .json file")


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("a.eval", b""),
        ("a.eval", b"not a zip"),
        ("a.json", b"{"),
        ("a.json", b"[1, 2]"),
        ("a.json", b'{"some": "json"}'),
        ("a.json", b"\xff\xfe"),
    ],
)
def test_corrupt_files(tmp_path: Path, name: str, content: bytes) -> None:
    path = tmp_path / name
    path.write_bytes(content)
    fails(path, "not a readable Inspect log")


def test_truncated_and_foreign_zip_files(tmp_path: Path) -> None:
    path = save(tmp_path, make_log(sample()))
    path.write_bytes(path.read_bytes()[:-200])
    fails(path, "not a readable Inspect log")
    foreign = tmp_path / "foreign.eval"
    with zipfile.ZipFile(foreign, "w") as archive:
        archive.writestr("hello.txt", "hi")
    fails(foreign, "not a readable Inspect log")


@pytest.mark.parametrize("status", ["started", "cancelled", "error"])
def test_unfinished_logs(tmp_path: Path, status: Any) -> None:
    log = make_log(sample())
    log.status = status
    fails(save(tmp_path, log), f"status '{status}'")


def test_logs_without_samples(tmp_path: Path) -> None:
    fails(save(tmp_path, make_log()), "no samples")
    fails(Path(run_eval(tmp_path, match(), log_samples=False).location), "no samples")


def test_an_invalidated_log(tmp_path: Path) -> None:
    log = make_log(sample(uuid="u1"), sample(2, uuid="u2"))
    log = invalidate_samples(log, ["u1"], ProvenanceData(author="me", reason="bad"))
    fails(save(tmp_path, log), "invalidated samples")


def test_an_invalidated_sample_is_unscored_even_without_the_log_flag(tmp_path: Path) -> None:
    run = read(tmp_path, sample(invalidation=ProvenanceData(author="me")), sample(2))
    assert [s.epochs[0].state for s in run.samples] == ["unscored", "scored"]


# --- which score ---


def test_several_scores_need_a_choice(tmp_path: Path) -> None:
    both = sample(scores={"b": Score(value="C"), "a": Score(value="I")})
    path = save(tmp_path, make_log(both))
    fails(path, "several scores, choose a scorer: a, b")
    fails(path, "no score named 'c' (the log has: a, b)", scorer="c")
    assert read_run(path, scorer="b").samples[0].epochs[0].value == 1.0
    assert read_run(path, scorer="a").samples[0].epochs[0].value == 0.0


def test_a_dict_score_needs_a_key(tmp_path: Path) -> None:
    path = save(tmp_path, make_log(sample(value={"y": "C", "x": 0.25}), sample(2, {"x": None})))
    fails(path, "several values, choose a key: x, y")
    fails(path, "has no key 'z' (it has: x, y)", key="z")
    run = read_run(path, key="x")
    assert (run.scorer, run.scorer_key) == ("match", "x")
    assert run.samples[0].epochs[0].value == 0.25
    assert run.samples[1].epochs[0].state == "unscored"


def test_a_key_for_a_plain_score_is_an_error(tmp_path: Path) -> None:
    fails(save(tmp_path, make_log(sample())), "single value, so it has no key 'x'", key="x")
    mixed = save(tmp_path, make_log(sample(value={"x": 1}), sample(2, "I")))
    fails(mixed, "sample 2, epoch 1: the score is a single value", key="x")


def test_a_log_without_scores(tmp_path: Path) -> None:
    fails(save(tmp_path, make_log(sample(scores=None))), "the log has no scores")


def test_a_log_where_every_sample_errored_takes_the_scorer_from_the_header(tmp_path: Path) -> None:
    run = read(tmp_path, sample(scores=None, error=CRASH))
    assert run.scorer == "match"
    assert run.samples[0].epochs == (EpochScore(1, "errored"),)


# --- values and states ---


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("C", 1.0),
        ("I", 0.0),
        ("P", 0.5),
        ("N", 0.0),
        (True, 1.0),
        (False, 0.0),
        ("Yes", 1.0),
        ("no", 0.0),
        ("0.25", 0.25),
        ("0", 0.0),
        (0.75, 0.75),
        (1, 1.0),
    ],
)
def test_values_convert_as_inspect_does(tmp_path: Path, value: Any, expected: float) -> None:
    assert read(tmp_path, sample(value=value)).samples[0].epochs[0].value == expected


@pytest.mark.parametrize("value", ["A", "", "correct", "nan", "inf"])
def test_unknown_text_is_never_a_silent_zero(tmp_path: Path, value: str) -> None:
    path = save(tmp_path, make_log(sample(value=value)))
    fails(path, f"sample 1, epoch 1: score {value!r} is not a number")


@pytest.mark.parametrize("value", [7, -0.1, "85", float("inf")])
def test_values_outside_0_to_1(tmp_path: Path, value: Any) -> None:
    fails(save(tmp_path, make_log(sample(value=value))), "outside 0 to 1")


def test_a_list_score_is_an_error(tmp_path: Path) -> None:
    fails(save(tmp_path, make_log(sample(value=[1, 0]))), "a list score can't be compared")


def test_errored_and_unscored_states(tmp_path: Path) -> None:
    run = read(
        tmp_path,
        sample(1, "C", error=CRASH),  # an error wins over its score
        sample(2, float("nan")),
        sample(3, scores=None),
        sample(4, "C", limit=EvalSampleLimit(type="token", limit=10)),
    )
    assert [s.epochs[0] for s in run.samples] == [
        EpochScore(1, "errored"),
        EpochScore(1, "unscored"),
        EpochScore(1, "unscored"),
        EpochScore(1, "scored", 1.0),
    ]


BROKEN: set[str] = set()  # inputs that crash `crashes_on`, so a retry can succeed


@solver
def crashes_on(error: Callable[[], Exception] = lambda: RuntimeError("boom")) -> Solver:
    async def solve(state: TaskState, generate: Generate) -> TaskState:
        if state.input_text in BROKEN:
            raise error()
        return await generate(state)

    return solve


@pytest.fixture
def broken() -> Any:
    BROKEN.add("bad")
    yield BROKEN
    BROKEN.clear()


@task
def reader_demo() -> Task:
    dataset = [Sample("ok", target="GRADE: C", id=1), Sample("bad", target="GRADE: C", id=2)]
    return Task(dataset=dataset, solver=crashes_on(), scorer=match(location="any"))


def test_a_real_error_stays_an_error_when_it_was_scored(tmp_path: Path, broken: set[str]) -> None:
    log = inspect_eval(
        reader_demo(),
        model=mock_model("mockllm/sut"),
        display="none",
        log_dir=str(tmp_path / "logs"),
        fail_on_error=False,
        score_on_error=True,
    )[0]
    assert log.samples and log.samples[1].scores  # Inspect did score it
    assert [s.epochs[0].state for s in read_run(log.location).samples] == ["scored", "errored"]


def test_a_sample_stopped_by_a_limit_is_scored(tmp_path: Path, broken: set[str]) -> None:
    log = run_eval(
        tmp_path,
        match(),
        dataset=[Sample("bad", target="a")],
        solver=crashes_on(lambda: LimitExceededError("token", value=2, limit=1)),
    )
    assert log.samples and log.samples[0].limit
    assert read_run(log.location).samples[0].epochs[0] == EpochScore(1, "scored", 0.0)


def test_a_retried_log(tmp_path: Path, broken: set[str]) -> None:
    options: dict[str, Any] = {"display": "none", "log_dir": str(tmp_path / "logs")}
    first = inspect_eval(reader_demo(), model="mockllm/model", **options)[0]
    fails(Path(first.location), "status 'error'")

    broken.clear()
    retried = eval_retry(first, **options)[0]

    run = read_run(retried.location)
    assert run.eval_id != first.eval.eval_id
    assert [(s.sample_id, s.epochs[0].state) for s in run.samples] == [
        ("1", "scored"),
        ("2", "scored"),
    ]


# --- the scorer's fingerprint ---


@scorer(metrics=[accuracy()])
def house_judge() -> Scorer:
    return model_graded_qa()


def fingerprint(log: EvalLog, scorer: str | None = None) -> str:
    return read_run(log.location, scorer=scorer).scorer_fingerprint


def test_the_model_under_test_is_not_in_the_fingerprint(tmp_path: Path) -> None:
    first, second = (run_eval(tmp_path, match(), sut) for sut in ("mockllm/a", "mockllm/b"))
    assert fingerprint(first) == fingerprint(second) == '{"scorer": "match"}'


def test_options_are_in_the_fingerprint_of_their_own_score(tmp_path: Path) -> None:
    log = run_eval(tmp_path, [match(), match(location="any")])
    assert json.loads(fingerprint(log, "match")) == {"scorer": "match"}
    assert json.loads(fingerprint(log, "match1")) == {
        "scorer": "match",
        "options": {"location": "any"},
    }


def test_a_recorded_score_name_finds_its_scorer(tmp_path: Path) -> None:
    scorers = [EvalScorer(name="match"), EvalScorer(name="exact", score_name="match")]
    run = read_run(save(tmp_path, make_log(sample(), scorers=scorers)))
    assert json.loads(run.scorer_fingerprint) == {"scorer": "exact"}


@pytest.mark.parametrize("how", ["role", "option"])
def test_a_fixed_grader_decides_the_fingerprint(tmp_path: Path, how: str) -> None:
    def graded(sut: str, judge: str) -> str:
        grader = mock_model(judge)
        if how == "role":
            log = run_eval(tmp_path, model_graded_qa(), sut, model_roles={"grader": grader})
        else:
            log = run_eval(tmp_path, model_graded_qa(model=grader), sut)
        return fingerprint(log)

    same = graded("mockllm/a", "mockllm/judge")
    assert same == graded("mockllm/b", "mockllm/judge")
    assert same != graded("mockllm/a", "mockllm/other")


@pytest.mark.parametrize("make", [model_graded_qa, house_judge])
def test_models_that_grade_themselves_have_different_graders(
    tmp_path: Path, make: Callable[[], Scorer]
) -> None:
    # No grader is set, so Inspect grades with the model under test and its header is silent.
    first, second, again = (
        fingerprint(run_eval(tmp_path, make(), sut))
        for sut in ("mockllm/a", "mockllm/b", "mockllm/a")
    )
    assert first == again
    assert first != second


def test_scoring_again_with_another_grader_changes_the_fingerprint(tmp_path: Path) -> None:
    judge = {"grader": mock_model("mockllm/judge")}
    log = run_eval(tmp_path, model_graded_qa(), model_roles=judge)
    rescored = inspect_score(
        log,
        model_graded_qa(),
        model_roles={"grader": mock_model("mockllm/other")},
        action="overwrite",
        display="none",
    )
    assert rescored.eval.model_roles == log.eval.model_roles  # the header doesn't show it
    path = save(tmp_path, rescored, "rescored.eval")
    assert read_run(path).scorer_fingerprint != fingerprint(log)


def role(model: str = "openai/judge", **config: Any) -> dict[str, Any]:
    return {"model": model, "config": config}


def test_which_roles_and_settings_matter(tmp_path: Path) -> None:
    def of(scorer: str, **roles: Any) -> str:
        log = make_log(sample(), scorers=[EvalScorer(name=scorer, score_name="match")])
        log.eval = EvalSpec.model_validate(log.eval.model_dump() | {"model_roles": roles})
        return read_run(save(tmp_path, log)).scorer_fingerprint

    # A model-free scorer ignores roles; a model-graded one looks at its own role only.
    assert of("match", planner=role()) == of("match")
    judged = of("model_graded_qa", grader=role())
    assert judged == of("model_graded_qa", grader=role(), planner=role("openai/x"))
    # Settings that change the answers count; how the grader is called doesn't.
    assert judged == of("model_graded_qa", grader=role(max_connections=5, timeout=9))
    assert judged != of("model_graded_qa", grader=role(temperature=1.0))
    # Any role could be the grader of a custom scorer.
    assert of("custom", judge=role()) != of("custom", judge=role("openai/x"))


# --- the guard of this file ---


def test_inspect_never_loads_a_dotenv_here(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("READER_TEST_LEAK=1\n")
    run_eval(tmp_path, match())
    assert "READER_TEST_LEAK" not in os.environ
