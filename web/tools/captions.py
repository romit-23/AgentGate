"""Generate the demo video's WebVTT captions from the voiceover's word timings.

    uv run python -m web.tools.captions

Inputs (copied from the video project, `~/Desktop/agentgate-video/src/data/`):
- `vo-full.json`: one entry per scene, with its text and word timings in seconds from the start
  of that scene's voice clip;
- `timeline-full.json`: the scenes' start frames, the fps and `voiceDelay` (frames between a
  scene's start and its voice clip).

A word starts at (scene.from + voiceDelay) / fps + word.start. Cues break at sentence ends and
hold at most two lines of at most 42 characters. The output is committed, so the site needs no
build step.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT_VO = HERE / "data" / "vo-full.json"
DEFAULT_TIMELINE = HERE / "data" / "timeline-full.json"
DEFAULT_OUT = HERE.parent / "static" / "media" / "agentgate-demo.en.vtt"
LINE = 42
MIN_CUE_S = 1.0
HOLD_S = 0.3
GAP_S = 0.05
# Words the voice spells out: written form -> the letters of the spoken tokens.
SPOKEN = {"pypi": "piepeeeye"}


class CaptionError(ValueError):
    """The text and the word timings don't line up."""


@dataclass(frozen=True)
class Word:
    text: str
    start: float
    end: float


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    lines: tuple[str, ...]


def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z]", "", s.lower())


def align(text: str, tokens: list[tuple[str, float, float]], offset: float) -> list[Word]:
    """The text's words with times. A text word can span several tokens ("AgentGate" is read as
    "Agent" + "Gate", "PyPI" as "pie pee eye"), so tokens are consumed until their letters match
    the word's."""
    words: list[Word] = []
    i = 0
    for raw in text.split():
        target = SPOKEN.get(_norm(raw), _norm(raw))
        if not target:
            raise CaptionError(f"no letters in {raw!r}")
        got, start, end = "", -1.0, 0.0
        while got != target:
            if i >= len(tokens) or not target.startswith(got + _norm(tokens[i][0])):
                near = tokens[i][0] if i < len(tokens) else "the end"
                raise CaptionError(f"{raw!r} doesn't match the timings at {near!r}")
            tok, t0, t1 = tokens[i]
            got += _norm(tok)
            start = t0 if start < 0 else start
            end = t1
            i += 1
        words.append(Word(raw, round(offset + start, 3), round(offset + end, 3)))
    if i != len(tokens):
        raise CaptionError(f"{len(tokens) - i} timed tokens left over after {text[:30]!r}")
    return words


def _sentences(words: list[Word]) -> list[list[Word]]:
    out: list[list[Word]] = [[]]
    for w in words:
        out[-1].append(w)
        if w.text.endswith((".", "?", "!")):
            out.append([])
    return [s for s in out if s]


def _text(ws: list[Word]) -> str:
    return " ".join(w.text for w in ws)


def wrap(ws: list[Word]) -> tuple[str, ...] | None:
    """One or two lines of at most LINE characters, split as evenly as possible; None if the
    words don't fit."""
    text = _text(ws)
    if len(text) <= LINE:
        return (text,)
    best: tuple[str, str] | None = None
    for k in range(1, len(ws)):
        a, b = _text(ws[:k]), _text(ws[k:])
        fits = len(a) <= LINE and len(b) <= LINE
        if fits and (best is None or max(len(a), len(b)) < max(len(best[0]), len(best[1]))):
            best = (a, b)
    return best


def chunks(sentence: list[Word]) -> list[list[Word]]:
    """Split a sentence into pieces that fit two lines, preferring a break after a comma, then
    the most even split."""
    if wrap(sentence) is not None:
        return [sentence]
    cut, best = 0, (2, 10**9)
    for k in range(1, len(sentence)):
        head, tail = sentence[:k], sentence[k:]
        if wrap(head) is None:
            break
        score = (0 if head[-1].text.endswith(",") else 1, abs(len(_text(head)) - len(_text(tail))))
        if score < best:
            cut, best = k, score
    if cut == 0:
        raise CaptionError(f"can't fit {sentence[0].text!r} on two lines")
    return [sentence[:cut], *chunks(sentence[cut:])]


def cues(vo: list[dict[str, Any]], timeline: dict[str, Any]) -> list[Cue]:
    fps = float(timeline["fps"])
    delay = float(timeline["voiceDelay"])
    starts = {str(s["id"]): float(s["from"]) for s in timeline["scenes"]}
    total = float(timeline["total"]) / fps
    pieces: list[list[Word]] = []
    for line in vo:
        scene = str(line["id"])
        if scene not in starts:
            raise CaptionError(f"scene {scene!r} isn't in the timeline")
        offset = (starts[scene] + delay) / fps
        tokens = [(str(t), float(a), float(b)) for t, a, b in line["words"]]
        for sentence in _sentences(align(str(line["text"]), tokens, offset)):
            pieces += chunks(sentence)
    pieces.sort(key=lambda p: p[0].start)
    out: list[Cue] = []
    for n, piece in enumerate(pieces):
        start = piece[0].start
        limit = pieces[n + 1][0].start - GAP_S if n + 1 < len(pieces) else total
        end = min(max(piece[-1].end + HOLD_S, start + MIN_CUE_S), limit)
        lines = wrap(piece)
        if lines is None:  # chunks() only returns pieces that wrap
            raise CaptionError(f"piece {_text(piece)!r} doesn't fit")
        out.append(Cue(start, round(max(end, start + 0.2), 3), lines))
    return out


def timestamp(s: float) -> str:
    ms = round(s * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    sec, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{sec:02d}.{ms:03d}"


def to_vtt(items: list[Cue]) -> str:
    body = ["WEBVTT", ""]
    for n, c in enumerate(items, 1):
        body += [str(n), f"{timestamp(c.start)} --> {timestamp(c.end)}", *c.lines, ""]
    return "\n".join(body)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m web.tools.captions", description="Write the demo video's captions."
    )
    parser.add_argument("--vo", type=Path, default=DEFAULT_VO)
    parser.add_argument("--timeline", type=Path, default=DEFAULT_TIMELINE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    items = cues(json.loads(args.vo.read_text()), json.loads(args.timeline.read_text()))
    args.out.write_text(to_vtt(items), encoding="utf-8")
    print(f"{args.out}: {len(items)} cues, the last ends at {timestamp(items[-1].end)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
