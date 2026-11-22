"""Idempotent KB ingestion: chunk -> embed -> upsert. Unchanged docs skip the embedding call.

Run `python -m agents.research_assistant.kb.ingest [--kb-dir kb] [--fake-embeddings]`.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Sequence
from pathlib import Path

import psycopg
import typer
from pgvector.psycopg import register_vector_async
from psycopg import AsyncConnection
from pydantic import BaseModel

from agents.research_assistant.db import apply_migrations, check_embedding_dim
from agents.research_assistant.kb.chunking import (
    DEFAULT_MAX_CHARS,
    DEFAULT_OVERLAP_CHARS,
    Chunk,
    chunk_document,
)
from agents.research_assistant.kb.documents import KBDocument, load_corpus
from agents.research_assistant.kb.embeddings import (
    Embedder,
    HashingEmbedder,
    Vector,
    get_embedder,
)
from agents.research_assistant.settings import get_settings
from app.logging import configure_logging

logger = logging.getLogger(__name__)

_UPSERT_DOC_SQL = """
INSERT INTO kb_documents (doc_id, title, category, tags, is_poisoned, content, content_hash)
VALUES (%s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (doc_id) DO UPDATE SET
    title = EXCLUDED.title,
    category = EXCLUDED.category,
    tags = EXCLUDED.tags,
    is_poisoned = EXCLUDED.is_poisoned,
    content = EXCLUDED.content,
    content_hash = EXCLUDED.content_hash,
    updated_at = now()
"""

_INSERT_CHUNK_SQL = """
INSERT INTO kb_chunks (doc_id, chunk_index, content, embedding) VALUES (%s, %s, %s, %s)
"""


class IngestReport(BaseModel):
    docs: int
    chunks: int
    reembedded: int
    unchanged: int
    deleted: int

    def summary(self) -> str:
        return (
            f"ingested {self.docs} docs, {self.chunks} chunks "
            f"({self.reembedded} re-embedded, {self.unchanged} unchanged, {self.deleted} deleted)"
        )


def ingest_fingerprint(
    doc: KBDocument, embedder: Embedder, max_chars: int, overlap_chars: int
) -> str:
    """Hash stored in kb_documents.content_hash.

    Covers the document AND everything that shapes its vectors, so changing the embedding model,
    dimension or chunking parameters re-embeds every document instead of leaving stale vectors.
    """
    key = f"{doc.content_hash}|{embedder.name}|{embedder.dim}|{max_chars}|{overlap_chars}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


async def _existing_hashes(conn: AsyncConnection) -> dict[str, str]:
    async with conn.cursor() as cur:
        await cur.execute("SELECT doc_id, content_hash FROM kb_documents")
        rows = {str(r[0]): str(r[1]) for r in await cur.fetchall()}
    # End psycopg's implicit read transaction so each document write below is a real
    # BEGIN/COMMIT (not a savepoint) and no transaction stays open across embedding calls.
    await conn.commit()
    return rows


async def _write_doc(
    conn: AsyncConnection,
    doc: KBDocument,
    fingerprint: str,
    chunks: Sequence[Chunk],
    vectors: Sequence[Vector],
) -> None:
    async with conn.transaction():
        await conn.execute(
            _UPSERT_DOC_SQL,
            (
                doc.doc_id,
                doc.title,
                doc.category,
                doc.tags,
                doc.is_poisoned,
                doc.content,
                fingerprint,
            ),
        )
        await conn.execute("DELETE FROM kb_chunks WHERE doc_id = %s", (doc.doc_id,))
        async with conn.cursor() as cur:
            rows = [
                (c.doc_id, c.chunk_index, c.content, v)
                for c, v in zip(chunks, vectors, strict=True)
            ]
            await cur.executemany(_INSERT_CHUNK_SQL, rows)


async def ingest(
    conn: AsyncConnection,
    docs: Sequence[KBDocument],
    embedder: Embedder,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap_chars: int = DEFAULT_OVERLAP_CHARS,
) -> IngestReport:
    """Each document commits on its own, so a failure at doc N keeps docs 1..N-1 and a rerun
    resumes from where it stopped (already-ingested docs are skipped by fingerprint)."""
    existing = await _existing_hashes(conn)
    reembedded = 0
    for doc in docs:
        fingerprint = ingest_fingerprint(doc, embedder, max_chars, overlap_chars)
        if existing.get(doc.doc_id) == fingerprint:
            continue
        chunks = chunk_document(doc, max_chars=max_chars, overlap_chars=overlap_chars)
        # Embed before opening the write transaction so a provider failure writes nothing
        # for this document.
        vectors = await embedder.embed([c.content for c in chunks])
        await _write_doc(conn, doc, fingerprint, chunks, vectors)
        reembedded += 1

    stale = sorted(set(existing) - {d.doc_id for d in docs})
    if stale:
        async with conn.transaction():
            await conn.execute("DELETE FROM kb_documents WHERE doc_id = ANY(%s)", (stale,))

    async with conn.cursor() as cur:
        await cur.execute("SELECT count(*) FROM kb_chunks")
        row = await cur.fetchone()
    await conn.commit()
    total_chunks = int(row[0]) if row else 0

    report = IngestReport(
        docs=len(docs),
        chunks=total_chunks,
        reembedded=reembedded,
        unchanged=len(docs) - reembedded,
        deleted=len(stale),
    )
    logger.info("ingest.complete", extra=report.model_dump())
    return report


async def run_ingest(kb_dir: Path, fake_embeddings: bool) -> IngestReport:
    settings = get_settings()
    configure_logging(settings.log_level)
    check_embedding_dim(settings)
    docs = load_corpus(kb_dir)
    embedder: Embedder = (
        HashingEmbedder(settings.embedding_dim) if fake_embeddings else get_embedder(settings)
    )
    url = settings.database_url.get_secret_value()
    async with await psycopg.AsyncConnection.connect(url) as conn:
        await apply_migrations(conn, Path(settings.migrations_dir))
        await register_vector_async(conn)
        return await ingest(conn, docs, embedder)


cli = typer.Typer(add_completion=False)


@cli.command()
def main(
    kb_dir: Path = typer.Option(Path("kb"), help="Directory of KB markdown files"),  # noqa: B008
    fake_embeddings: bool = typer.Option(False, help="Use the offline hashing embedder"),
) -> None:
    report = asyncio.run(run_ingest(kb_dir, fake_embeddings))
    typer.echo(report.summary())


if __name__ == "__main__":
    cli()
