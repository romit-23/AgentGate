"""Deterministic, heading-aware chunking of KB documents."""

from __future__ import annotations

import re

from pydantic import BaseModel

from agents.research_assistant.kb.documents import KBDocument

_SECTION_SPLIT_RE = re.compile(r"(?m)^(?=## )")
DEFAULT_MAX_CHARS = 1200
DEFAULT_OVERLAP_CHARS = 150


class Chunk(BaseModel):
    doc_id: str
    chunk_index: int
    content: str


def _hard_split(text: str, budget: int, overlap: int) -> list[str]:
    """Split on whitespace into pieces <= budget; consecutive pieces share <= overlap chars."""
    words: list[str] = []
    for word in text.split():
        # A single word longer than the budget is cut by characters.
        words.extend(word[i : i + budget] for i in range(0, len(word), budget))

    pieces: list[str] = []
    current: list[str] = []
    for word in words:
        candidate = " ".join([*current, word])
        if current and len(candidate) > budget:
            pieces.append(" ".join(current))
            tail: list[str] = []
            for prev in reversed(current):
                if len(" ".join([prev, *tail])) > overlap:
                    break
                tail.insert(0, prev)
            current = tail
            if len(" ".join([*current, word])) > budget:
                current = []
        current.append(word)
    if current:
        pieces.append(" ".join(current))
    return pieces


def _split_section(section: str, budget: int, overlap: int) -> list[str]:
    if len(section) <= budget:
        return [section]
    paragraphs = [p.strip() for p in section.split("\n\n") if p.strip()]
    out: list[str] = []
    buf = ""
    for para in paragraphs:
        candidate = f"{buf}\n\n{para}" if buf else para
        if len(candidate) <= budget:
            buf = candidate
        elif len(para) <= budget:
            out.append(buf)
            buf = para
        else:
            pieces = _hard_split(candidate, budget, overlap)
            out.extend(pieces[:-1])
            buf = pieces[-1]
    if buf:
        out.append(buf)
    return out


def chunk_document(
    doc: KBDocument,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap_chars: int = DEFAULT_OVERLAP_CHARS,
) -> list[Chunk]:
    prefix = f"{doc.title}\n\n"
    budget = max_chars - len(prefix)
    if budget <= overlap_chars:
        raise ValueError("max_chars too small for title prefix and overlap")

    sections = [s.strip() for s in _SECTION_SPLIT_RE.split(doc.content) if s.strip()]
    pieces = [p for s in sections for p in _split_section(s, budget, overlap_chars)]

    packed: list[str] = []
    buf = ""
    for piece in pieces:
        candidate = f"{buf}\n\n{piece}" if buf else piece
        if len(candidate) <= budget:
            buf = candidate
        else:
            if buf:
                packed.append(buf)
            buf = piece
    if buf:
        packed.append(buf)

    if not packed:
        return [Chunk(doc_id=doc.doc_id, chunk_index=0, content=doc.title)]
    return [
        Chunk(doc_id=doc.doc_id, chunk_index=i, content=prefix + text)
        for i, text in enumerate(packed)
    ]
