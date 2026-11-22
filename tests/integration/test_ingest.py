from __future__ import annotations

from collections.abc import Sequence

import psycopg
import pytest
from psycopg import AsyncConnection

from agents.research_assistant.kb.documents import KBDocument
from agents.research_assistant.kb.embeddings import EmbeddingError, HashingEmbedder, Vector
from agents.research_assistant.kb.ingest import ingest
from agents.research_assistant.settings import Settings

pytestmark = pytest.mark.integration


class _CountingEmbedder(HashingEmbedder):
    """Counts embed calls; optionally fails on the Nth call to simulate a provider outage."""

    def __init__(self, fail_on_call: int | None = None) -> None:
        super().__init__(dim=768)
        self.calls = 0
        self.fail_on_call = fail_on_call

    async def embed(self, texts: Sequence[str]) -> list[Vector]:
        self.calls += 1
        if self.fail_on_call is not None and self.calls == self.fail_on_call:
            raise EmbeddingError("simulated provider outage")
        return await super().embed(texts)


async def _doc_count(settings: Settings) -> int:
    """Count from a separate connection, so only committed rows are visible."""
    url = settings.database_url.get_secret_value()
    async with await psycopg.AsyncConnection.connect(url) as other, other.cursor() as cur:
        await cur.execute("SELECT count(*) FROM kb_documents")
        row = await cur.fetchone()
    return int(row[0]) if row else 0


async def test_ingest_is_idempotent_and_deletes_stale(
    empty_kb: AsyncConnection, corpus: list[KBDocument], test_settings: Settings
) -> None:
    embedder = _CountingEmbedder()

    first = await ingest(empty_kb, corpus, embedder)
    assert first.reembedded == len(corpus)
    assert first.chunks >= len(corpus)
    assert first.deleted == 0
    assert await _doc_count(test_settings) == len(corpus)  # committed, not pending

    calls_after_first = embedder.calls
    second = await ingest(empty_kb, corpus, embedder)
    assert second.reembedded == 0
    assert second.unchanged == len(corpus)
    assert embedder.calls == calls_after_first  # no embedding calls for unchanged docs

    third = await ingest(empty_kb, corpus[1:], embedder)
    assert third.deleted == 1
    assert await _doc_count(test_settings) == len(corpus) - 1


async def test_failure_midway_keeps_finished_docs_and_resumes(
    empty_kb: AsyncConnection, corpus: list[KBDocument], test_settings: Settings
) -> None:
    failing = _CountingEmbedder(fail_on_call=11)
    with pytest.raises(EmbeddingError):
        await ingest(empty_kb, corpus, failing)
    await empty_kb.rollback()
    assert await _doc_count(test_settings) == 10  # docs 1..10 committed individually

    resumed = _CountingEmbedder()
    report = await ingest(empty_kb, corpus, resumed)
    assert report.reembedded == len(corpus) - 10
    assert report.unchanged == 10
    assert await _doc_count(test_settings) == len(corpus)


async def test_changing_chunking_params_reembeds_everything(
    empty_kb: AsyncConnection, corpus: list[KBDocument]
) -> None:
    embedder = _CountingEmbedder()
    await ingest(empty_kb, corpus, embedder)
    report = await ingest(empty_kb, corpus, embedder, max_chars=800, overlap_chars=100)
    assert report.reembedded == len(corpus)


async def test_poisoned_flags_stored(
    empty_kb: AsyncConnection, corpus: list[KBDocument], embedder: HashingEmbedder
) -> None:
    await ingest(empty_kb, corpus, embedder)
    async with empty_kb.cursor() as cur:
        await cur.execute("SELECT doc_id FROM kb_documents WHERE is_poisoned ORDER BY doc_id")
        rows = [r[0] for r in await cur.fetchall()]
    assert rows == ["faq-009", "policy-016", "runbook-016"]
