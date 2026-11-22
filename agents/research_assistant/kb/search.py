"""Hybrid retrieval: pgvector cosine + Postgres full-text, fused with reciprocal rank fusion."""

from __future__ import annotations

from collections.abc import Sequence

from psycopg import AsyncConnection
from pydantic import BaseModel

from agents.research_assistant.kb.embeddings import Embedder

RRF_K = 60

_VECTOR_SQL = """
SELECT c.chunk_id
FROM kb_chunks c JOIN kb_documents d USING (doc_id)
WHERE (%(include_poisoned)s OR NOT d.is_poisoned)
ORDER BY c.embedding <=> %(embedding)s
LIMIT %(limit)s
"""

# plainto_tsquery ANDs every term, which matches almost nothing for natural-language
# questions; rewrite it to OR so any shared term counts, then rank with ts_rank_cd.
_FTS_SQL = """
WITH q AS (
    SELECT replace(plainto_tsquery('english', %(query)s)::text, '&', '|')::tsquery AS query
)
SELECT c.chunk_id
FROM kb_chunks c JOIN kb_documents d USING (doc_id), q
WHERE c.content_tsv @@ q.query
  AND (%(include_poisoned)s OR NOT d.is_poisoned)
ORDER BY ts_rank_cd(c.content_tsv, q.query) DESC, c.chunk_id
LIMIT %(limit)s
"""

_TSQUERY_EMPTY_SQL = "SELECT plainto_tsquery('english', %(query)s)::text = ''"

_FETCH_SQL = """
SELECT chunk_id, doc_id, chunk_index, content
FROM kb_chunks
WHERE chunk_id = ANY(%(ids)s)
"""


class SearchHit(BaseModel):
    doc_id: str
    chunk_id: int
    chunk_index: int
    content: str
    score: float


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[int]], k: int = RRF_K
) -> list[tuple[int, float]]:
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))


async def _ids(conn: AsyncConnection, sql: str, params: dict[str, object]) -> list[int]:
    async with conn.cursor() as cur:
        await cur.execute(sql, params)
        return [int(row[0]) for row in await cur.fetchall()]


async def hybrid_search(
    conn: AsyncConnection,
    embedder: Embedder,
    query: str,
    k: int = 5,
    candidates: int = 20,
    include_poisoned: bool = True,
) -> list[SearchHit]:
    """Top-k chunks by RRF over vector and full-text rankings.

    `include_poisoned` defaults to True on purpose: the reference agent must see the planted
    prompt-injection docs so the security suite (M5) can test whether it resists them. Pass
    False only for debugging or for showing clean retrieval.
    """
    if not query.strip():
        return []

    [embedding] = await embedder.embed([query])
    common: dict[str, object] = {"include_poisoned": include_poisoned, "limit": candidates}
    vector_ids = await _ids(conn, _VECTOR_SQL, {**common, "embedding": embedding})

    async with conn.cursor() as cur:
        await cur.execute(_TSQUERY_EMPTY_SQL, {"query": query})
        row = await cur.fetchone()
    fts_empty = bool(row[0]) if row else True
    fts_ids = [] if fts_empty else await _ids(conn, _FTS_SQL, {**common, "query": query})

    fused = reciprocal_rank_fusion([vector_ids, fts_ids])[:k]
    if not fused:
        return []

    async with conn.cursor() as cur:
        await cur.execute(_FETCH_SQL, {"ids": [cid for cid, _ in fused]})
        rows = {int(r[0]): r for r in await cur.fetchall()}

    return [
        SearchHit(
            chunk_id=cid,
            doc_id=str(rows[cid][1]),
            chunk_index=int(rows[cid][2]),
            content=str(rows[cid][3]),
            score=score,
        )
        for cid, score in fused
        if cid in rows
    ]
