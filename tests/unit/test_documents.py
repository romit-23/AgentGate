from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from agents.research_assistant.kb.documents import (
    KBDocument,
    KBFormatError,
    load_corpus,
    parse_document,
)

VALID = """---
doc_id: pricing-002
title: Pro Plan
category: pricing
tags: [pricing, plans, pro]
is_poisoned: false
updated: 2026-10-01
---
# Pro Plan

The Pro plan costs $96 per seat per month.
"""


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_parse_valid_document(tmp_path: Path) -> None:
    doc = parse_document(_write(tmp_path, "pricing-002.md", VALID))
    assert isinstance(doc, KBDocument)
    assert doc.doc_id == "pricing-002"
    assert doc.title == "Pro Plan"
    assert doc.category == "pricing"
    assert doc.tags == ["pricing", "plans", "pro"]
    assert doc.is_poisoned is False
    assert doc.updated == date(2026, 10, 1)
    assert doc.content.startswith("# Pro Plan")
    assert "---" not in doc.content


def test_content_hash_is_stable_and_content_sensitive(tmp_path: Path) -> None:
    a = parse_document(_write(tmp_path, "pricing-002.md", VALID))
    b = parse_document(_write(tmp_path, "pricing-002.md", VALID))
    assert a.content_hash == b.content_hash
    c = parse_document(_write(tmp_path, "pricing-002.md", VALID.replace("$96", "$97")))
    assert c.content_hash != a.content_hash


def test_missing_frontmatter_raises(tmp_path: Path) -> None:
    path = _write(tmp_path, "pricing-002.md", "# No frontmatter\n")
    with pytest.raises(KBFormatError, match="pricing-002.md"):
        parse_document(path)


def test_unterminated_frontmatter_raises(tmp_path: Path) -> None:
    path = _write(tmp_path, "pricing-002.md", "---\ndoc_id: pricing-002\n# body\n")
    with pytest.raises(KBFormatError):
        parse_document(path)


def test_doc_id_must_match_filename(tmp_path: Path) -> None:
    path = _write(tmp_path, "pricing-003.md", VALID)
    with pytest.raises(KBFormatError, match="filename"):
        parse_document(path)


def test_doc_id_pattern_enforced(tmp_path: Path) -> None:
    text = VALID.replace("doc_id: pricing-002", "doc_id: Pricing_2")
    path = _write(tmp_path, "Pricing_2.md", text)
    with pytest.raises(KBFormatError, match="doc_id"):
        parse_document(path)


def test_missing_required_field_raises(tmp_path: Path) -> None:
    path = _write(tmp_path, "pricing-002.md", VALID.replace("title: Pro Plan\n", ""))
    with pytest.raises(KBFormatError, match="title"):
        parse_document(path)


def test_load_corpus_sorted(tmp_path: Path) -> None:
    _write(tmp_path, "pricing-002.md", VALID)
    _write(
        tmp_path,
        "discounts-001.md",
        VALID.replace("pricing-002", "discounts-001").replace(
            "category: pricing", "category: discounts"
        ),
    )
    docs = load_corpus(tmp_path)
    assert [d.doc_id for d in docs] == ["discounts-001", "pricing-002"]


def test_load_corpus_rejects_empty_dir(tmp_path: Path) -> None:
    with pytest.raises(KBFormatError, match="no markdown"):
        load_corpus(tmp_path)
