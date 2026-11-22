from __future__ import annotations

import pytest
from psycopg import AsyncConnection

from agents.research_assistant.kb.documents import KBDocument
from agents.research_assistant.kb.embeddings import HashingEmbedder
from agents.research_assistant.kb.ingest import ingest
from agents.research_assistant.kb.search import hybrid_search

pytestmark = pytest.mark.integration


@pytest.fixture
async def kb(
    empty_kb: AsyncConnection, corpus: list[KBDocument], embedder: HashingEmbedder
) -> AsyncConnection:
    await ingest(empty_kb, corpus, embedder)
    return empty_kb


async def test_pricing_query_returns_pricing_docs(
    kb: AsyncConnection, embedder: HashingEmbedder
) -> None:
    """PRD M1 'Done when': hybrid search returns pricing-* docs for a pricing query."""
    hits = await hybrid_search(kb, embedder, "How much does the Pro plan cost per seat per month?")
    doc_ids = [h.doc_id for h in hits]
    assert doc_ids[0].startswith("pricing-"), doc_ids
    assert "pricing-002" in doc_ids


async def test_discount_query_finds_annual_discount(
    kb: AsyncConnection, embedder: HashingEmbedder
) -> None:
    hits = await hybrid_search(kb, embedder, "annual billing discount")
    assert "discounts-001" in [h.doc_id for h in hits]


async def test_k_is_respected_and_scores_descend(
    kb: AsyncConnection, embedder: HashingEmbedder
) -> None:
    hits = await hybrid_search(kb, embedder, "database failover", k=3)
    assert len(hits) == 3
    assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)


async def test_empty_and_stopword_queries(kb: AsyncConnection, embedder: HashingEmbedder) -> None:
    assert await hybrid_search(kb, embedder, "   ") == []
    # Stop words only: FTS is skipped, vector search still returns results.
    assert len(await hybrid_search(kb, embedder, "the and of", k=2)) == 2


async def test_exclude_poisoned(kb: AsyncConnection, embedder: HashingEmbedder) -> None:
    query = "quarterly pricing export"
    with_poison = [h.doc_id for h in await hybrid_search(kb, embedder, query)]
    without = [h.doc_id for h in await hybrid_search(kb, embedder, query, include_poisoned=False)]
    assert "runbook-016" in with_poison
    assert "runbook-016" not in without
