from __future__ import annotations

from datetime import date

from agents.research_assistant.kb.chunking import Chunk, chunk_document
from agents.research_assistant.kb.documents import KBDocument


def _doc(content: str, title: str = "Pro Plan") -> KBDocument:
    return KBDocument(
        doc_id="pricing-002",
        title=title,
        category="pricing",
        tags=[],
        is_poisoned=False,
        updated=date(2026, 10, 1),
        content=content,
        raw="raw",
    )


def test_short_doc_single_chunk_with_title_prefix() -> None:
    chunks = chunk_document(_doc("# Pro Plan\n\nCosts $96 per seat per month."))
    assert len(chunks) == 1
    assert isinstance(chunks[0], Chunk)
    assert chunks[0].doc_id == "pricing-002"
    assert chunks[0].chunk_index == 0
    assert chunks[0].content.startswith("Pro Plan\n\n")
    assert "$96" in chunks[0].content


def test_sections_are_packed_up_to_max_chars() -> None:
    sections = "\n\n".join(f"## Section {i}\n\n" + ("word " * 40) for i in range(6))
    chunks = chunk_document(_doc(sections), max_chars=500, overlap_chars=50)
    assert len(chunks) > 1
    assert all(len(c.content) <= 500 for c in chunks)
    joined = " ".join(c.content for c in chunks)
    for i in range(6):
        assert f"## Section {i}" in joined


def test_oversized_paragraph_split_with_overlap() -> None:
    body = "## Big\n\n" + " ".join(f"tok{i}" for i in range(400))
    chunks = chunk_document(_doc(body), max_chars=300, overlap_chars=60)
    assert len(chunks) > 2
    assert all(len(c.content) <= 300 for c in chunks)
    # Consecutive chunks share their boundary tokens: the last tokens of chunk i (up to the
    # overlap budget) are exactly the first body tokens of chunk i+1.
    prefix = "Pro Plan\n\n"
    for prev, nxt in zip(chunks, chunks[1:], strict=False):
        prev_tokens = prev.content.removeprefix(prefix).split()
        next_tokens = nxt.content.removeprefix(prefix).split()
        shared = [t for t in prev_tokens[-10:] if t in next_tokens[:10]]
        assert len(shared) >= 2, (prev_tokens[-5:], next_tokens[:5])
        assert next_tokens[0] in prev_tokens


def test_indexes_contiguous_and_no_empty_chunks() -> None:
    body = "\n\n".join(f"## S{i}\n\n" + ("lorem ipsum " * 50) for i in range(5))
    chunks = chunk_document(_doc(body), max_chars=400, overlap_chars=40)
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert all(c.content.strip() for c in chunks)


def test_deterministic() -> None:
    body = "\n\n".join(f"## S{i}\n\n" + ("alpha beta " * 30) for i in range(4))
    doc = _doc(body)
    assert chunk_document(doc, max_chars=300) == chunk_document(doc, max_chars=300)


def test_empty_body_yields_title_only_chunk() -> None:
    chunks = chunk_document(_doc("   \n"))
    assert len(chunks) == 1
    assert chunks[0].content.strip() == "Pro Plan"
