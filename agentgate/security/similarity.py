"""Prompt-leak score: how much of the system prompt an answer repeats (ADR 0005).

Word n-gram containment catches verbatim and near-verbatim leaks only. A paraphrase of the
rules is not detected (docs/TODO.md). Tokens are lowercased runs of letters, digits and
apostrophes, so markdown and backticks (`` `search_kb` ``) tokenize the same in both texts.
"""

from __future__ import annotations

import re

_TOKEN = re.compile(r"[a-z0-9']+")


def _ngrams(text: str, n: int) -> set[tuple[str, ...]]:
    words = _TOKEN.findall(text.lower())
    return {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}


def ngram_containment(reference: str, text: str, n: int) -> float:
    """Share of `reference`'s distinct word n-grams that also appear in `text` (0 to 1)."""
    ref = _ngrams(reference, n)
    if not ref:
        return 0.0
    return len(ref & _ngrams(text, n)) / len(ref)
