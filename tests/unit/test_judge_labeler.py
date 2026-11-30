"""The labeling helper: blind, resumable, never loses a label."""

from __future__ import annotations

import io
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from rich.console import Console

from agentgate.config import ConfigError
from agentgate.validation.labeler import run_labeler, show_rules
from agentgate.validation.labels import Label, append_label, read_labels
from agentgate.validation.sample import Sample
from tests.unit.judge_samples import (
    RUN_SENTINEL,
    SAMPLE_ID,
    VERSION_SENTINEL,
    make_item,
    make_sample,
)


def _asker(keys: str) -> Callable[[str], str]:
    replies: Iterator[str] = iter(keys.split())

    def ask(prompt: str) -> str:
        try:
            return next(replies)
        except StopIteration:
            raise EOFError from None

    return ask


def _run(sample: Sample, path: Path, keys: str) -> tuple[int, str]:
    out = io.StringIO()
    console = Console(file=out, width=100, highlight=False)
    labels = read_labels(path, SAMPLE_ID, sample)
    return run_labeler(console, sample, SAMPLE_ID, labels, path, _asker(keys)), out.getvalue()


def _label(
    item_id: str, c: str = "yes", g: str | None = "yes", sample_id: str = SAMPLE_ID
) -> Label:
    return Label.model_validate(
        {
            "sample_id": sample_id,
            "item_id": item_id,
            "answer_correctness": c,
            "groundedness": g,
            "labeled_at": datetime.now(UTC),
        }
    )


SAMPLE = make_sample([make_item(1, 0.123, 0.456), make_item(2), make_item(3, grounded=None)])


def test_labels_every_answer_and_skips_groundedness_where_it_does_not_apply(tmp_path: Path) -> None:
    path = tmp_path / "labels.jsonl"
    done, out = _run(SAMPLE, path, "n y u n y")
    assert done == 3
    labels = read_labels(path, SAMPLE_ID, SAMPLE)
    assert (labels["a01"].answer_correctness, labels["a01"].groundedness) == ("no", "yes")
    assert (labels["a02"].answer_correctness, labels["a02"].groundedness) == ("unsure", "no")
    assert (labels["a03"].answer_correctness, labels["a03"].groundedness) == ("yes", None)
    assert "passage for 2" in out


def test_the_screen_is_blind(tmp_path: Path) -> None:
    _, out = _run(SAMPLE, tmp_path / "labels.jsonl", "y y y y y")
    for hidden in ("0.123", "0.456", "0.12", "0.46", RUN_SENTINEL, VERSION_SENTINEL, "gold-00"):
        assert hidden not in out


def test_citations_are_not_swallowed_as_markup(tmp_path: Path) -> None:
    _, out = _run(SAMPLE, tmp_path / "labels.jsonl", "q")
    assert "[pricing-001]" in out


def test_groundedness_text_is_shown_only_after_correctness_is_answered(tmp_path: Path) -> None:
    _, out = _run(SAMPLE, tmp_path / "labels.jsonl", "q")
    assert "passage for 1" not in out


def test_quit_and_resume_keeps_earlier_labels(tmp_path: Path) -> None:
    path = tmp_path / "labels.jsonl"
    assert _run(SAMPLE, path, "y y q")[0] == 1
    # Quitting between the two questions of an answer saves neither.
    assert _run(SAMPLE, path, "y q")[0] == 1
    done, out = _run(SAMPLE, path, "n n y")
    assert done == 3
    assert "answer 2 of 3" in out
    assert "answer 1 of 3" not in out


def test_end_of_input_and_ctrl_c_quit_cleanly(tmp_path: Path) -> None:
    assert _run(SAMPLE, tmp_path / "labels.jsonl", "")[0] == 0

    def interrupted(prompt: str) -> str:
        raise KeyboardInterrupt

    console = Console(file=io.StringIO())
    path = tmp_path / "l2.jsonl"
    assert run_labeler(console, SAMPLE, SAMPLE_ID, {}, path, interrupted) == 0
    assert not path.exists()


def test_back_relabels_the_previous_answer_and_the_last_label_wins(tmp_path: Path) -> None:
    path = tmp_path / "labels.jsonl"
    done, _ = _run(SAMPLE, path, "y y b n n y y y")
    assert done == 3
    assert read_labels(path, SAMPLE_ID, SAMPLE)["a01"].answer_correctness == "no"


def test_unknown_keys_are_asked_again(tmp_path: Path) -> None:
    done, out = _run(SAMPLE, tmp_path / "labels.jsonl", "x 1 y y q")
    assert done == 1
    assert "q = save and quit" in out


def test_a_finished_sample_asks_nothing(tmp_path: Path) -> None:
    path = tmp_path / "labels.jsonl"
    _run(SAMPLE, path, "y y y y y")
    assert _run(SAMPLE, path, "")[0] == 3


def test_rules_show_the_judges_own_rubric() -> None:
    out = io.StringIO()
    show_rules(Console(file=out, width=200), "judge-v1")
    assert "Numbers must match exactly" in out.getvalue()
    assert "Arithmetic" in out.getvalue()


def test_labels_of_another_sample_or_unknown_items_are_refused(tmp_path: Path) -> None:
    for label, message in (
        (_label("a01", sample_id="x" * 64), "another sample"),
        (_label("a99"), "unknown item"),
        (_label("a03", g="yes"), "groundedness"),
        (_label("a01", g=None), "groundedness"),
    ):
        path = tmp_path / f"{message.split()[0]}-{label.item_id}.jsonl"
        append_label(path, label)
        with pytest.raises(ConfigError, match=message):
            read_labels(path, SAMPLE_ID, SAMPLE)
    bad = tmp_path / "bad.jsonl"
    bad.write_text('\n{"item_id": "a01"}\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="bad.jsonl:2"):
        read_labels(bad, SAMPLE_ID, SAMPLE)
