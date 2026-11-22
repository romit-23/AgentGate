# TODO

Deferred items. Each one names where it came from. Pick them up when they matter; none blocks the current milestone.

## From the Milestone 1 review (`.claude/PRPs/reviews/m1-foundation-review.md`)

- **L3: FTS OR-rewrite touches `&` inside lexemes** (`agents/research_assistant/kb/search.py`). `'a.com/x&y'` becomes `'a.com/x|y'`. The query is still a valid tsquery, just with a slightly wrong lexeme. Fix: build the OR from `tsvector_to_array`/lexemes in SQL instead of text replacement.
- **L4: Extra round-trip per search** for the empty-tsquery check. Fold it into `_FTS_SQL` (`WHERE q.query <> ''::tsquery`).
- **L7: No document/query `task_type`** for Gemini embeddings. Check LiteLLM support for `gemini-embedding-2`, then measure retrieval recall before/after in M3.
- **L8: `_hard_split` collapses newlines** inside very large paragraphs (affects code blocks/lists). Not hit by the current KB (max doc fits in 2 chunks).
- **L11: `print()` in `db.py` CLI** vs `typer.echo` in the ingest CLI. Cosmetic.

## Found during the review fixes

- **Base image CVEs:** the IDE scanner reports 8 high-severity vulnerabilities in `python:3.12-slim`. Before the Fly.io deploy (M8), pin a patched digest or evaluate a distroless/chainguard Python base, and add an image scan to CI.
