"""The `inspect-compare` report: every verdict, missing values, long lists and hostile names."""

from __future__ import annotations

from typing import Any

import pytest

from agentgate.inspect_logs.model import (
    InspectComparison,
    IntervalResult,
    LogRef,
    SideCounts,
)
from agentgate.inspect_logs.report import render_json, render_markdown


def interval(**kw: Any) -> IntervalResult:
    values: dict[str, Any] = {
        "baseline": 0.8,
        "candidate": 0.7,
        "delta": -0.1,
        "ci_low": -0.16,
        "ci_high": -0.04,
        "n": 100,
    }
    return IntervalResult(**(values | kw))


def log(name: str, **kw: Any) -> LogRef:
    values: dict[str, Any] = {
        "path": f"logs/{name}.eval",
        "eval_id": f"eval-{name}",
        "model": f"mockllm/{name}",
        "created": "2026-12-30T10:00:00+00:00",
        "git_commit": "abc1234def",
        "inspect_version": "0.3.299",
    }
    return LogRef(**(values | kw))


MISSING_ROW = "missing scores (errored or unscored) counted as 0"


def comparison(**kw: Any) -> InspectComparison:
    counts = SideCounts(total=103, matched=102, unmatched=1, errored=2, unscored=0, partial=3)
    values: dict[str, Any] = {
        "task": "arc",
        "dataset": "arc_easy",
        "scorer": "choice",
        "scorer_key": None,
        "baseline_log": log("base"),
        "candidate_log": log("cand"),
        "baseline_counts": counts,
        "candidate_counts": counts.model_copy(update={"errored": 0, "unscored": 4}),
        "result": interval(),
        "missing_as_zero": None,
        "regressed": ["1", "2"],
        "improved": [],
        "mde": 0.123,
        "max_drop": 0.05,
        "max_missing_rate": 0.05,
        "min_samples": 10,
        "confidence": 0.95,
        "resamples": 10000,
        "seed": 20261127,
        "verdict": "block",
        "reason": "the score fell by 0.100, and the 95% CI [−0.160, −0.040] excludes 0",
        "notes": [],
    }
    return InspectComparison(**(values | kw))


def cells(text: str, label: str) -> list[str]:
    """The cells of the table row that starts with `label`."""
    row = next(ln for ln in text.splitlines() if ln.startswith(f"| {label} "))
    return [c.strip() for c in row.strip("|").split("|")]


@pytest.mark.parametrize(
    ("verdict", "headline"),
    [
        ("pass", "✅ AgentGate: PASSED "),
        ("warn", "⚠️ AgentGate: PASSED WITH WARNINGS "),
        ("block", "❌ AgentGate: BLOCKED "),
        ("no_verdict", "⏸️ AgentGate: NO VERDICT "),
    ],
)
def test_headline_and_reason(verdict: str, headline: str) -> None:
    lines = render_markdown(comparison(verdict=verdict, reason="because of this")).splitlines()
    assert lines[0].startswith(headline)
    assert lines[2] == "Because of this"


def test_full_report() -> None:
    text = render_markdown(comparison(scorer_key="acc", notes=["different epochs: 1 vs 2"]))
    assert "- Task: `arc` · dataset `arc_easy` · scorer `choice` (key `acc`)" in text
    assert (
        "- Baseline: `mockllm/base` · created `2026-12-30T10:00:00+00:00` · commit `abc1234` · "
        "eval `eval-base` · `logs/base.eval`" in text
    )
    assert "- Candidate: `mockllm/cand`" in text
    assert cells(text, "scored on both sides")[1:] == [
        "0.80",
        "0.70",
        "−0.10",
        "[−0.16, −0.04]",
        "100",
    ]
    assert cells(text, "baseline")[1:] == ["103", "102", "1", "2", "0", "3"]
    assert cells(text, "candidate")[1:] == ["103", "102", "1", "0", "4", "3"]
    assert "- Got worse: 2 samples: `1`, `2`" in text
    assert "- Got better: 0 samples" in text
    assert "would catch 80% of the time (normal approximation): 0.12" in text
    assert "- Note: different epochs: 1 vs 2" in text
    last = text.splitlines()[-1]
    assert "paired bootstrap" in last and "10000 resamples" in last and "seed 20261127" in last
    assert "Δ < −0.05" in last


def test_missing_as_zero_row_only_when_present() -> None:
    assert MISSING_ROW not in render_markdown(comparison())
    zero = interval(candidate=0.9, delta=0.1, ci_low=0.05, ci_high=0.15, n=102)
    text = render_markdown(comparison(missing_as_zero=zero))
    assert cells(text, MISSING_ROW)[1:] == [
        "0.80",
        "0.90",
        "+0.10",
        "[+0.05, +0.15]",
        "102",
    ]


def test_only_a_warning_gets_the_small_sample_line() -> None:
    line = "A warning on a small sample means little"
    assert render_markdown(comparison(verdict="warn")).splitlines()[4].startswith(line)
    for verdict in ("pass", "block", "no_verdict"):
        assert line not in render_markdown(comparison(verdict=verdict))


def test_missing_values() -> None:
    text = render_markdown(
        comparison(
            verdict="no_verdict",
            result=interval(ci_low=None, ci_high=None, n=3),
            mde=None,
            dataset=None,
            baseline_log=log("base", git_commit=None),
        )
    )
    assert cells(text, "scored on both sides")[4:] == ["—", "3"]
    assert "Smallest drop" not in text
    assert "dataset unknown" in text
    assert "commit unknown" in text


def test_no_paired_sample_shows_no_scores() -> None:
    empty = interval(baseline=None, candidate=None, delta=None, ci_low=None, ci_high=None, n=0)
    text = render_markdown(comparison(verdict="no_verdict", result=empty))
    assert cells(text, "scored on both sides")[1:] == ["—", "—", "—", "—", "0"]


def test_ids_are_capped() -> None:
    ids = [f"s{i:02}" for i in range(12)]
    text = render_markdown(comparison(regressed=ids, improved=ids[:10]))
    assert "- Got worse: 12 samples: `s00`" in text
    assert "`s09`, +2 more" in text
    assert "s10" not in text
    better = next(ln for ln in text.splitlines() if ln.startswith("- Got better"))
    assert better.endswith("`s09`")
    assert "- Got worse: 1 sample: `x`" in render_markdown(comparison(regressed=["x"]))


HOSTILE = "a|b\n# title\r\x1b[31m\x9b2J\u202e <img src=x> [l](http://e.vil) @someone"


def test_hostile_names_stay_inert() -> None:
    plain = render_markdown(comparison(notes=["n"]))
    text = render_markdown(
        comparison(
            task=HOSTILE,
            dataset=HOSTILE,
            scorer=HOSTILE,
            scorer_key=HOSTILE,
            baseline_log=log(
                "b", path=HOSTILE, eval_id=HOSTILE, model=HOSTILE, created=HOSTILE, git_commit="|\n"
            ),
            regressed=[HOSTILE, "2"],
            reason=f"about {HOSTILE}",
            notes=[HOSTILE],
        )
    )
    assert all(ch == "\n" or ch.isprintable() for ch in text)
    assert len(text.splitlines()) == len(plain.splitlines())  # no line added
    assert [ln for ln in text.splitlines() if ln.startswith("|")] == [
        ln for ln in plain.splitlines() if ln.startswith("|")
    ]
    # Outside code spans nothing is left that Markdown, HTML or GitHub would act on.
    for line in text.splitlines():
        if not line.startswith("|"):
            outside = "".join(line.split("`")[::2])
            assert not set("|<[@#") & set(outside.replace("Δ < −", "")), line


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("a`b", "``a`b``"),
        ("`` x", "``` `` x ```"),
        ("", "`''`"),
        (" ", "`' '`"),
        ("x" * 300, "`" + "x" * 199 + "…`"),
    ],
)
def test_code_spans(name: str, shown: str) -> None:
    assert f"- Task: {shown} · dataset" in render_markdown(comparison(task=name))


@pytest.mark.parametrize(
    ("note", "shown"),
    [
        ("max drop is 5% (0.05), a < b & c", "max drop is 5% (0.05), a < b & c"),
        ("args differ: my_arg 1 vs 2", "args differ: `my_arg` 1 vs 2"),
        ('args {"a": 1} vs {}, ok', 'args `{"a": 1}` vs `{},` ok'),
        ("see www.e.vil or http://e.vil now", "see `www.e.vil` or `http://e.vil` now"),
        ("by <b>x</b> and a`b", "by `<b>x</b>` and ``a`b``"),
        ("CI [−0.1, −0.2] is", "CI `[−0.1, −0.2]` is"),
    ],
)
def test_prose_marks_only_risky_words(note: str, shown: str) -> None:
    assert f"- Note: {shown}\n" in render_markdown(comparison(notes=[note]))


def test_json_round_trips_and_is_safe_to_print() -> None:
    c = comparison(task=HOSTILE + "\U000e0001 ünï\u2028", missing_as_zero=interval(ci_low=None))
    text = render_json(c)
    assert InspectComparison.model_validate_json(text) == c
    assert text.startswith('{\n  "task"')
    assert all(ch == "\n" or ch.isprintable() for ch in text)
    assert "ünï" in text


def test_no_smallest_drop_without_a_verdict() -> None:
    assert "Smallest drop" in render_markdown(comparison(verdict="pass"))
    assert "Smallest drop" not in render_markdown(comparison(verdict="no_verdict"))
