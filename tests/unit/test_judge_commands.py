"""judge-sample / judge-label / judge-validate: wiring and exit codes, no database."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agentgate import cli
from agentgate.provenance import read_dataset
from agentgate.settings import GateSettings
from agentgate.validation import commands
from agentgate.validation.sample import StoredAnswer, read_sample

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> list[StoredAnswer]:
    dataset_id, cases = read_dataset(REPO / "evals/datasets/golden/v1.jsonl")
    stored = [
        StoredAnswer(
            run_id="r1",
            version_id="v",
            dataset_id=dataset_id,
            judge_fingerprint="fp",
            case_id=c.id,
            repeat_idx=0,
            metrics={
                "answer_correctness": 0.1 if n % 4 == 0 else 1.0,
                "groundedness": None if c.category == "out_of_kb" else 0.1 if n % 5 == 0 else 1.0,
            },
            answer="an answer",
        )
        for n, c in enumerate(cases)
    ]

    async def fake_load(database_url: str, run_ids: list[str]) -> list[StoredAnswer]:
        return stored

    monkeypatch.setattr(commands, "load_answers", fake_load)
    monkeypatch.setattr(commands, "settings_factory", lambda: GateSettings(_env_file=None))
    monkeypatch.setattr(commands, "git_sha", lambda repo: "sha")
    for var in ("JUDGE_MODEL", "JUDGE_VERSION", "MAX_USD_PER_GATE_RUN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(REPO)
    return stored


def _invoke(*args: str) -> Any:
    return CliRunner().invoke(cli.app, list(args), catch_exceptions=False)


def _make_sample(tmp_path: Path) -> Path:
    path = tmp_path / "sample.json"
    result = _invoke("judge-sample", "--run", "r1", "--out", str(path))
    assert result.exit_code == 0, result.output
    return path


def test_sample_label_validate_end_to_end(
    answers: list[StoredAnswer], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample_path, labels = _make_sample(tmp_path), tmp_path / "labels.jsonl"
    _, sample = read_sample(sample_path)
    # A human who agrees with the judge everywhere.
    replies = iter(
        "y" if score >= 0.7 else "n"
        for item in sample.items
        for score in item.judge_scores.values()
        if score is not None
    )
    monkeypatch.setattr(commands, "ask", lambda prompt: next(replies))
    paths = ["--sample", str(sample_path), "--labels", str(labels)]
    result = _invoke("judge-label", *paths)
    assert result.exit_code == 0, result.output
    assert "35 of 35 labeled" in result.output

    report = tmp_path / "report.json"
    result = _invoke("judge-validate", *paths, "--report-json", str(report))
    assert result.exit_code == 0, result.output
    assert "Judge validation: PASS" in result.output
    assert json.loads(report.read_text(encoding="utf-8"))["metrics"][0]["kappa"] == 1.0


def test_disagreement_exits_1(
    answers: list[StoredAnswer], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample_path, labels = _make_sample(tmp_path), tmp_path / "labels.jsonl"
    keys = iter("yn" * 100)
    monkeypatch.setattr(commands, "ask", lambda prompt: next(keys))
    paths = ["--sample", str(sample_path), "--labels", str(labels)]
    _invoke("judge-label", *paths)
    assert _invoke("judge-validate", *paths).exit_code == 1


def test_no_labels_is_incomplete_exit_2(answers: list[StoredAnswer], tmp_path: Path) -> None:
    sample_path = _make_sample(tmp_path)
    result = _invoke(
        "judge-validate", "--sample", str(sample_path), "--labels", str(tmp_path / "none.jsonl")
    )
    assert result.exit_code == 2
    assert "INCOMPLETE" in result.output


def test_sample_output_does_not_reveal_the_judges_verdicts(
    answers: list[StoredAnswer], tmp_path: Path
) -> None:
    path = tmp_path / "s.json"
    out = _invoke("judge-sample", "--run", "r1", "--out", str(path)).output
    assert "fail" not in out.lower()


def test_an_existing_sample_is_never_overwritten(
    answers: list[StoredAnswer], tmp_path: Path
) -> None:
    path = _make_sample(tmp_path)
    before = path.read_bytes()
    result = _invoke("judge-sample", "--run", "r1", "--out", str(path))
    assert result.exit_code == 2
    assert path.read_bytes() == before


def test_runs_on_another_dataset_are_refused(answers: list[StoredAnswer], tmp_path: Path) -> None:
    answers[:] = [a.model_copy(update={"dataset_id": "other"}) for a in answers]
    result = _invoke("judge-sample", "--run", "r1", "--out", str(tmp_path / "s.json"))
    assert result.exit_code == 2
    assert not (tmp_path / "s.json").exists()


def test_a_missing_sample_is_a_config_error(tmp_path: Path) -> None:
    result = _invoke("judge-validate", "--sample", str(tmp_path / "none.json"))
    assert result.exit_code == 2
