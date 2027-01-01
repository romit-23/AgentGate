"""examples/inspect: the script that writes two real Inspect logs (no model, no key, no network).

Checks the logs themselves. The comparison of two logs has its own tests.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

from inspect_ai.log import EvalLog, read_eval_log

SCRIPT = Path(__file__).resolve().parents[2] / "examples" / "inspect" / "make_logs.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("example_inspect_make_logs", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


make_logs = _load()


def _ids(log: EvalLog) -> dict[str, set[str]]:
    """Sample ids by outcome."""
    out: dict[str, set[str]] = {"correct": set(), "wrong": set(), "errored": set()}
    for sample in log.samples or []:
        if sample.error is not None:
            assert not sample.scores
            out["errored"].add(str(sample.id))
        else:
            assert sample.scores is not None
            value = sample.scores["match"].value
            out[{"C": "correct", "I": "wrong"}[str(value)]].add(str(sample.id))
    return out


def _counts(ids: dict[str, set[str]]) -> tuple[int, int, int]:
    return len(ids["correct"]), len(ids["wrong"]), len(ids["errored"])


def _questions(log: EvalLog) -> dict[str, tuple[str, str]]:
    return {str(s.id): (str(s.input), str(s.target)) for s in log.samples or []}


def _run(out: Path, *args: str) -> dict[str, EvalLog]:
    make_logs.main([str(out), *args])
    return {p.name: read_eval_log(str(p)) for p in out.iterdir()}


def _assert_same_complete_task(baseline: EvalLog, candidate: EvalLog) -> None:
    assert baseline.status == candidate.status == "success"
    assert baseline.eval.task == candidate.eval.task == "additions"
    assert baseline.eval.eval_id != candidate.eval.eval_id
    questions = _questions(baseline)
    assert len(questions) == len(set(questions.values())) == 40
    assert _questions(candidate) == questions


def test_the_candidate_is_clearly_worse(tmp_path: Path) -> None:
    logs = _run(tmp_path / "logs")
    assert set(logs) == {"baseline.eval", "candidate.eval"}
    _assert_same_complete_task(logs["baseline.eval"], logs["candidate.eval"])

    baseline, candidate = _ids(logs["baseline.eval"]), _ids(logs["candidate.eval"])
    assert _counts(baseline) == (36, 4, 0)
    assert _counts(candidate) == (26, 14, 0)
    assert len(baseline["wrong"] & candidate["wrong"]) == 3


def test_with_errors_the_candidate_crashes_where_it_would_have_failed(tmp_path: Path) -> None:
    logs = _run(tmp_path / "logs", "--errors")
    assert set(logs) == {"baseline.eval", "candidate-errors.eval"}
    _assert_same_complete_task(logs["baseline.eval"], logs["candidate-errors.eval"])

    baseline, candidate = _ids(logs["baseline.eval"]), _ids(logs["candidate-errors.eval"])
    assert _counts(baseline) == (36, 4, 0)
    assert _counts(candidate) == (26, 0, 14)
    samples = make_logs.make_samples()
    _, would_fail = make_logs.pick_failures(samples)
    assert candidate["errored"] == {str(s.id) for s in samples if s.input in would_fail}
