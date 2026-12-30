"""`agentgate inspect-compare`: options, exit codes and what goes to stdout or stderr. The reader
and the comparison are fakes."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from agentgate.cli import app
from agentgate.inspect_logs import commands
from agentgate.inspect_logs.model import (
    InspectComparison,
    InspectLogError,
    InspectRun,
    InspectSample,
    InspectVerdict,
    IntervalResult,
    LogRef,
    NotComparableError,
    SideCounts,
)

RUNNER = CliRunner()


def _run(name: str, ids: tuple[str, ...] = ("1", "2")) -> InspectRun:
    return InspectRun(
        path=f"{name}.eval",
        eval_id=name,
        task="arc",
        task_version="0",
        model="mockllm/model",
        dataset=None,
        created="2026-12-30T10:00:00+00:00",
        scorer="choice",
        scorer_key=None,
        scorer_fingerprint="{}",
        samples=tuple(InspectSample(sample_id=i, content_hash="h", epochs=()) for i in ids),
    )


def _comparison(verdict: InspectVerdict) -> InspectComparison:
    ref = LogRef(
        path="a.eval",
        eval_id="a",
        model="m",
        created="now",
        git_commit=None,
        inspect_version=None,
    )
    counts = SideCounts(total=2, matched=2, unmatched=0, errored=0, unscored=0, partial=0)
    return InspectComparison(
        task="arc",
        dataset=None,
        scorer="choice",
        scorer_key=None,
        baseline_log=ref,
        candidate_log=ref,
        baseline_counts=counts,
        candidate_counts=counts,
        result=IntervalResult(baseline=1, candidate=1, delta=0, ci_low=0, ci_high=0, n=2),
        missing_as_zero=None,
        regressed=[],
        improved=[],
        mde=None,
        max_drop=0.05,
        max_missing_rate=0.05,
        min_samples=10,
        confidence=0.95,
        resamples=10000,
        seed=1,
        verdict=verdict,
        reason="why",
        notes=[],
    )


class Fakes:
    """Records the calls; `outcome` is the verdict to return or the error to raise."""

    def __init__(self) -> None:
        self.reads: list[tuple[Path, dict[str, Any]]] = []
        self.options: dict[str, Any] = {}
        self.outcome: InspectVerdict | Exception = "pass"
        self.read_error: Exception | None = None
        self.runs = {"a.eval": _run("a"), "b.eval": _run("b")}

    def read(self, path: Path, **kw: Any) -> InspectRun:
        self.reads.append((path, kw))
        if self.read_error is not None:
            raise self.read_error
        return self.runs[str(path)]

    def compare(self, base: InspectRun, cand: InspectRun, **kw: Any) -> InspectComparison:
        assert (base.eval_id, cand.eval_id) == ("a", "b")
        self.options = kw
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return _comparison(self.outcome)


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> Fakes:
    f = Fakes()
    monkeypatch.setattr(commands, "run_reader", f.read)
    monkeypatch.setattr(commands, "log_comparer", f.compare)
    return f


def _invoke(*args: str) -> Result:
    return RUNNER.invoke(app, ["inspect-compare", "a.eval", "b.eval", *args])


@pytest.mark.parametrize(
    ("verdict", "code"), [("pass", 0), ("warn", 0), ("block", 1), ("no_verdict", 2)]
)
def test_exit_codes(fakes: Fakes, verdict: InspectVerdict, code: int) -> None:
    fakes.outcome = verdict
    result = _invoke()
    assert result.exit_code == code
    assert "AgentGate: " in result.stdout
    assert result.stderr == ""


def test_default_options(fakes: Fakes) -> None:
    _invoke()
    no_choice = {"scorer": None, "key": None}
    assert fakes.reads == [(Path("a.eval"), no_choice), (Path("b.eval"), no_choice)]
    assert fakes.options == {
        "max_drop": 0.05,
        "max_missing_rate": 0.05,
        "min_samples": 10,
        "allow_partial": False,
    }


def test_options_are_passed_on(fakes: Fakes) -> None:
    _invoke(
        *("--scorer", "match", "--key", "acc", "--max-drop", "0.1", "--max-missing-rate", "0.2"),
        *("--min-samples", "5", "--allow-partial"),
    )
    assert [kw for _, kw in fakes.reads] == [{"scorer": "match", "key": "acc"}] * 2
    assert fakes.options == {
        "max_drop": 0.1,
        "max_missing_rate": 0.2,
        "min_samples": 5,
        "allow_partial": True,
    }


def test_json_format(fakes: Fakes) -> None:
    fakes.outcome = "block"
    result = _invoke("--format", "json")
    assert result.exit_code == 1
    assert InspectComparison.model_validate_json(result.stdout) == _comparison("block")


def test_unknown_format_reads_nothing(fakes: Fakes) -> None:
    result = _invoke("--format", "html")
    assert result.exit_code == 2
    assert result.stdout == ""
    assert "--format must be md or json" in result.stderr
    assert fakes.reads == []


def test_unreadable_log(fakes: Fakes) -> None:
    fakes.read_error = InspectLogError("a.eval: not a log\x1b[31m")
    result = _invoke()
    assert result.exit_code == 2
    assert result.stdout == ""
    assert result.stderr == "error: a.eval: not a log?[31m\n"


def test_bad_option_value(fakes: Fakes) -> None:
    fakes.outcome = ValueError("max_drop must be from 0 to 1")
    result = _invoke("--max-drop", "7")
    assert result.exit_code == 2
    assert result.stdout == ""
    assert result.stderr == "config error: max_drop must be from 0 to 1\n"


def test_not_comparable_prints_every_reason(fakes: Fakes) -> None:
    fakes.outcome = NotComparableError(["different tasks: x vs y\n", "different scorers"])
    result = _invoke()
    assert result.exit_code == 2
    assert result.stdout == ""
    assert result.stderr.splitlines() == [
        "error: these logs can't be compared:",
        "  different tasks: x vs y?",
        "  different scorers",
    ]


@pytest.mark.parametrize(
    ("candidate_ids", "args", "hint"),
    [
        (("1", "2"), [], False),
        (("1", "3"), [], True),
        (("1", "3"), ["--allow-partial"], False),  # already given: something else is wrong
        (("8", "9"), [], False),  # nothing in common: it would not help
    ],
)
def test_allow_partial_hint(
    fakes: Fakes, candidate_ids: tuple[str, ...], args: list[str], hint: bool
) -> None:
    fakes.runs["b.eval"] = _run("b", candidate_ids)
    fakes.outcome = NotComparableError(["a reason"])
    assert ("--allow-partial" in _invoke(*args).stderr) is hint


def test_cli_works_without_inspect_ai() -> None:
    code = (
        "import sys\n"
        "sys.modules['inspect_ai'] = None\n"  # any import of it now fails
        "from agentgate.cli import app\n"
        "app(sys.argv[1:])\n"
    )
    for args in (["--help"], ["inspect-compare", "--help"]):
        done = subprocess.run(  # noqa: S603
            [sys.executable, "-c", code, *args], capture_output=True, text=True, timeout=120
        )
        assert done.returncode == 0, done.stderr
        assert "inspect-compare" in done.stdout


def test_cli_does_not_import_inspect_ai() -> None:
    code = (
        "import sys\nimport agentgate.cli\n"
        "print([m for m in sys.modules if m.split('.')[0] == 'inspect_ai'])\n"
    )
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120
    )
    assert done.stdout.strip() == "[]", done.stderr


@pytest.mark.parametrize("seam", ["run_reader", "log_comparer", "render_markdown"])
def test_a_crash_never_exits_like_a_block(monkeypatch: pytest.MonkeyPatch, seam: str) -> None:
    def crash(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(commands, "run_reader", lambda path, **kw: _run(str(path)))
    monkeypatch.setattr(commands, "log_comparer", lambda *a, **kw: _comparison("pass"))
    monkeypatch.setattr(commands, seam, crash)
    result = RUNNER.invoke(app, ["inspect-compare", "a.eval", "b.eval"])
    assert result.exit_code == 2
    assert "internal error" in result.stderr and "boom" in result.stderr
    assert result.stdout == ""
