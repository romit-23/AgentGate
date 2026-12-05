"""The demo video's captions (web/tools/captions.py): timing, line fitting, the committed file."""

from __future__ import annotations

import json

import pytest

from web.tools.captions import (
    DEFAULT_OUT,
    DEFAULT_TIMELINE,
    DEFAULT_VO,
    LINE,
    CaptionError,
    Word,
    align,
    chunks,
    cues,
    timestamp,
    to_vtt,
    wrap,
)


def _words(text: str) -> list[Word]:
    return [Word(w, float(i), float(i) + 0.5) for i, w in enumerate(text.split())]


def test_align_joins_tokens_a_word_is_read_as() -> None:
    tokens = [("Agent", 0.1, 0.4), ("Gate", 0.4, 0.7), ("ships.", 0.8, 1.0)]
    words = align("AgentGate ships.", tokens, offset=2.0)
    assert [(w.text, w.start, w.end) for w in words] == [
        ("AgentGate", 2.1, 2.7),
        ("ships.", 2.8, 3.0),
    ]


def test_align_reads_spelled_out_words() -> None:
    tokens = [("on", 0.0, 0.2), ("pie", 0.3, 0.4), ("pee", 0.4, 0.5), ("eye.", 0.5, 0.7)]
    words = align("on PyPI.", tokens, offset=0.0)
    assert words[-1] == Word("PyPI.", 0.3, 0.7)


def test_align_rejects_text_that_does_not_match_the_timings() -> None:
    with pytest.raises(CaptionError, match="doesn't match"):
        align("AgentGate ships", [("Agent", 0, 1), ("Gate", 1, 2), ("stops", 2, 3)], 0.0)
    with pytest.raises(CaptionError, match="left over"):
        align("Agent", [("Agent", 0, 1), ("Gate", 1, 2)], 0.0)


def test_wrap_fits_two_even_lines_or_none() -> None:
    assert wrap(_words("short line")) == ("short line",)
    two = wrap(_words("a safety check for AI agents, before they ship to your users"))
    assert two is not None and len(two) == 2
    assert all(len(line) <= LINE for line in two)
    assert wrap(_words(" ".join(["word"] * 40))) is None


def test_chunks_prefer_a_break_after_a_comma() -> None:
    sentence = _words(
        "The gate runs your agent old against new on every pull request, "
        "and it blocks the merge when quality gets measurably worse."
    )
    pieces = chunks(sentence)
    assert len(pieces) == 2
    assert pieces[0][-1].text == "request,"
    assert all(wrap(p) is not None for p in pieces)


def test_timestamp() -> None:
    assert timestamp(0.367) == "00:00:00.367"
    assert timestamp(126.51) == "00:02:06.510"


def test_committed_captions_match_the_voiceover() -> None:
    """The VTT file served next to the video is what the tool writes from the voiceover data."""
    items = cues(json.loads(DEFAULT_VO.read_text()), json.loads(DEFAULT_TIMELINE.read_text()))
    assert DEFAULT_OUT.read_text(encoding="utf-8") == to_vtt(items)
    assert all(len(line) <= LINE for c in items for line in c.lines)
    assert all(1 <= len(c.lines) <= 2 for c in items)
    assert all(a.end <= b.start for a, b in zip(items, items[1:], strict=False))
    total = json.loads(DEFAULT_TIMELINE.read_text())
    assert items[-1].end <= total["total"] / total["fps"]
