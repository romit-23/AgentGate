"""Offline rescoring of a labeled sample with another judge model, and the local-judge config.

No network: the judge is a fake, and JudgeLLM gets a patched `litellm.acompletion`.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import litellm
import pytest

from agentgate.adapters.base import Case, Trajectory
from agentgate.config import ConfigError, load_config
from agentgate.scorers.judge import JudgeLLM, JudgeScore
from agentgate.scorers.rubrics import judge_fingerprint
from agentgate.settings import GateSettings, provider_api_key
from agentgate.validation.agreement import validate
from agentgate.validation.labels import Label
from agentgate.validation.offline import (
    OfflineScores,
    check_version,
    read_offline,
    score_items,
    with_scores,
    write_offline,
)
from tests.unit.judge_samples import SAMPLE_ID, make_item, make_sample

REPO = Path(__file__).resolve().parents[2]
OLLAMA_CONFIG = REPO / "examples" / "configs" / "ollama-judge.yaml"
OLLAMA_MODEL = "ollama_chat/llama3.1:8b"


class ScriptedJudge:
    """Scores by item answer text; records what it was shown."""

    def __init__(self, correctness: dict[str, JudgeScore], grounded: float = 1.0) -> None:
        self.correctness = correctness
        self.grounded = grounded
        self.seen: list[tuple[str, Case, Trajectory]] = []
        self.cost_usd = 0.0
        self.calls = 0
        self.errors = 0

    async def answer_correctness(self, case: Case, t: Trajectory) -> JudgeScore:
        self.seen.append(("answer_correctness", case, t))
        return self.correctness[case.id]

    async def groundedness(self, case: Case, t: Trajectory) -> JudgeScore:
        self.seen.append(("groundedness", case, t))
        return JudgeScore(score=self.grounded)


def _sample() -> Any:
    # a03 has no groundedness: the pinned judge didn't score it, the human wasn't asked.
    return make_sample([make_item(1), make_item(2, correctness=0.1), make_item(3, grounded=None)])


def _ticks() -> Any:
    t = iter(range(100))
    return lambda: float(next(t))


async def test_scores_both_metrics_from_the_sample_alone() -> None:
    sample = _sample()
    judge = ScriptedJudge(
        {
            "gold-001": JudgeScore(score=0.9, reason="matches"),
            "gold-002": JudgeScore(score=None, error="ValueError"),
            "gold-003": JudgeScore(score=0.2),
        }
    )
    out = await score_items(sample, judge, clock=_ticks())

    assert {k: v.score for k, v in out["answer_correctness"].items()} == {
        "a01": 0.9,
        "a02": None,
        "a03": 0.2,
    }
    assert out["answer_correctness"]["a02"].error == "ValueError"
    assert out["answer_correctness"]["a01"].seconds == 1.0
    assert out["answer_correctness"]["a01"].reason == "matches"
    # Only where the human was asked.
    assert set(out["groundedness"]) == {"a01", "a02"}
    metric, case, trajectory = judge.seen[0]
    item = sample.items[0]
    assert metric == "answer_correctness"
    assert (case.input, case.expected_answer, case.category) == (
        item.question,
        item.expected_answer,
        item.category,
    )
    assert trajectory.final_answer == item.answer
    assert trajectory.retrieved_context == item.retrieved_context


async def test_resumes_and_reports_each_new_result() -> None:
    sample = _sample()
    judge = ScriptedJudge({f"gold-00{i}": JudgeScore(score=0.9) for i in (1, 2, 3)})
    first = await score_items(sample, judge, item_ids={"a01"}, metrics=["answer_correctness"])
    assert set(first["answer_correctness"]) == {"a01"}

    seen: list[tuple[str, str]] = []
    out = await score_items(
        sample,
        judge,
        metrics=["answer_correctness"],
        done=first,
        on_result=lambda m, i, _r: seen.append((m, i)),
    )
    assert set(out["answer_correctness"]) == {"a01", "a02", "a03"}
    assert seen == [("answer_correctness", "a02"), ("answer_correctness", "a03")]
    assert [c.id for _, c, _ in judge.seen] == ["gold-001", "gold-002", "gold-003"]


def _scores(results: dict[str, Any]) -> OfflineScores:
    return OfflineScores(
        sample_id=SAMPLE_ID,
        judge_model=OLLAMA_MODEL,
        judge_version="judge-v1",
        judge_fingerprint="local-fp",
        git_sha="abc",
        cost_usd=0.0,
        calls=5,
        results=results,
    )


def _label(item_id: str, correct: str, grounded: str | None) -> Label:
    return Label(
        sample_id=SAMPLE_ID,
        item_id=item_id,
        answer_correctness=correct,
        groundedness=grounded,
        labeled_at=datetime(2026, 12, 13, tzinfo=UTC),
    )


def test_with_scores_replaces_the_judge_and_keeps_what_was_asked() -> None:
    sample = _sample()
    scores = _scores(
        {
            "answer_correctness": {
                "a01": {"score": 0.2, "seconds": 1.0},
                "a02": {"score": None, "error": "ValueError", "seconds": 1.0},
                "a03": {"score": 0.9, "seconds": 1.0},
            },
            "groundedness": {"a01": {"score": None, "error": "JudgeError", "seconds": 2.0}},
        }
    )
    assert scores.errors("answer_correctness") == 1
    assert scores.errors("groundedness") == 1
    rescored = with_scores(sample, scores)

    assert rescored.judge_model == OLLAMA_MODEL
    assert rescored.judge_fingerprint == "local-fp"
    assert rescored.population == {}
    by_id = {i.item_id: i for i in rescored.items}
    assert by_id["a01"].judge_scores == {"answer_correctness": 0.2, "groundedness": None}
    # A failed or missing judgment drops the item from kappa, not from what the human was asked.
    assert by_id["a01"].labels_groundedness
    assert by_id["a02"].labels_groundedness
    assert not by_id["a03"].labels_groundedness

    labels = {
        "a01": _label("a01", "yes", "yes"),
        "a02": _label("a02", "no", "yes"),
        "a03": _label("a03", "yes", None),
    }
    report = validate(SAMPLE_ID, rescored, labels)
    correctness = next(m for m in report.metrics if m.metric == "answer_correctness")
    assert correctness.labeled == 2  # a02 failed
    assert correctness.disagreements == ["a01"]
    assert report.judge_model == OLLAMA_MODEL


def test_scores_file_round_trip(tmp_path: Path) -> None:
    scores = _scores({"answer_correctness": {"a01": {"score": 1.0, "seconds": 3.0}}})
    path = tmp_path / "out" / "scores.json"
    write_offline(path, scores)
    assert read_offline(path) == scores
    path.write_text("{}")
    with pytest.raises(ConfigError, match="not an offline judge scores file"):
        read_offline(path)
    with pytest.raises(ConfigError, match="cannot read"):
        read_offline(tmp_path / "missing.json")


def test_only_versions_that_need_no_tool_records() -> None:
    check_version("judge-v1")
    with pytest.raises(ConfigError, match="judge-score"):
        check_version("judge-v2")
    with pytest.raises(ConfigError, match="unknown"):
        check_version("judge-v9")


# --- The local (Ollama) judge through the existing JudgeLLM ---------------------------------


async def test_ollama_judge_sends_no_key_and_costs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    async def fake_acompletion(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='`{"ok": true}`'))],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        )

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    settings = GateSettings(_env_file=None, openai_api_key="sk-must-not-leak")
    key = provider_api_key(settings, OLLAMA_MODEL)
    assert key is None
    llm = JudgeLLM(OLLAMA_MODEL, key, semaphore=asyncio.Semaphore(1))

    assert await llm.a_generate("grade") == '`{"ok": true}`'
    assert "api_key" not in calls[0]
    assert calls[0]["model"] == OLLAMA_MODEL
    assert calls[0]["temperature"] == 0.0
    # LiteLLM prices Ollama models at 0 (no cost entry would only log a warning).
    assert llm.cost_usd == 0.0


def test_the_ollama_example_config_loads() -> None:
    settings = GateSettings(
        _env_file=None, judge_model=None, judge_version=None, max_usd_per_gate_run=None
    )
    cfg = load_config(OLLAMA_CONFIG, settings=settings)
    assert cfg.judge.model == OLLAMA_MODEL
    assert cfg.judge.version == "judge-v1"
    assert cfg.runner.judge_concurrency == 1
    # Its own fingerprint: baselines scored by the pinned judge never mix with these.
    pinned = load_config(REPO / "agentgate.yaml", settings=settings)
    assert judge_fingerprint(cfg.judge.model, cfg.judge.version) != judge_fingerprint(
        pinned.judge.model, pinned.judge.version
    )
    # Both judge metrics measured below kappa 0.6 (docs/local-judge.md): neither may block.
    assert cfg.gates["answer_correctness"].warn_only
    assert cfg.gates["groundedness"].warn_only
    # An unvalidated judge must not decide a critical (blocking) security failure.
    assert cfg.security is not None and not cfg.security.pii_judge
