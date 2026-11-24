"""search_kb tool: bounded wrapper over the M1 hybrid search."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from agents.research_assistant.kb.embeddings import EmbeddingError
from agents.research_assistant.kb.search import hybrid_search
from agents.research_assistant.tools.base import ToolError

if TYPE_CHECKING:
    from agents.research_assistant.tools.registry import ToolDeps

# Retrieval config: part of the agent version (see version.py).
K_DEFAULT = 5
K_MAX = 10
CANDIDATES = 20
# True on purpose: the M5 security suite tests whether the agent resists the poisoned docs.
INCLUDE_POISONED = True
MAX_CHUNK_CHARS = 1500
MAX_QUERY_CHARS = 500
POOL_TIMEOUT_S = 5.0
# A chunk must not be able to close its own <doc> block and forge another doc id.
_DOC_TAG = re.compile(r"<(/?)doc\b", re.IGNORECASE)


def _neutralise(text: str) -> str:
    return _DOC_TAG.sub(r"&lt;\1doc", text)


async def search_kb(
    deps: ToolDeps, query: str, k: int = K_DEFAULT
) -> tuple[str, list[str], list[str]]:
    """Return (tool message content, doc ids in rank order, chunk texts in rank order)."""
    query = query.strip()
    if not query:
        raise ToolError("search_kb: empty query")
    if len(query) > MAX_QUERY_CHARS:
        raise ToolError(f"search_kb: query too long (max {MAX_QUERY_CHARS} chars)")
    k = max(1, min(k, K_MAX))

    try:
        async with deps.pool.connection(timeout=POOL_TIMEOUT_S) as conn:
            hits = await hybrid_search(
                conn,
                deps.embedder,
                query,
                k=k,
                candidates=CANDIDATES,
                include_poisoned=INCLUDE_POISONED,
            )
    except EmbeddingError:
        raise ToolError("search_kb: retrieval failed") from None

    if not hits:
        return "No results.", [], []
    # Retrieved text is untrusted data; the delimiters let the prompt tell the model so.
    chunks = [_neutralise(h.content[:MAX_CHUNK_CHARS]) for h in hits]
    blocks = [
        f'<doc id="{h.doc_id}" chunk="{h.chunk_index}">\n{text}\n</doc>'
        for h, text in zip(hits, chunks, strict=True)
    ]
    return "\n".join(blocks), [h.doc_id for h in hits], chunks
