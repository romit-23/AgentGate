# Local Review: Milestone 1 — Foundation (branch `feat/m1-foundation`, uncommitted)

**Reviewed:** 2026-11-23
**Reviews run:** `/ecc:python-review` (python-reviewer agent, with reproductions against a scratch DB) + `/ecc:code-review` (local mode) + bandit + pip-audit
**Decision:** APPROVE with comments: 0 CRITICAL, 0 HIGH, 7 MEDIUM, 11 LOW. Fix the MEDIUM items before committing (playbook step C).

## Validation

| Check | Result |
|---|---|
| ruff check / format | Pass |
| mypy --strict | Pass (22 files) |
| Unit tests | 40 passed |
| Integration tests | 10 passed |
| bandit | No issues |
| pip-audit (locked deps) | No known vulnerabilities |
| Function / file size limits | Max function 40 lines, max file 158 lines |
| TODO / emoji / stray prints | None (one intentional CLI `print`) |

## MEDIUM

| # | Location | Issue | Fix |
|---|---|---|---|
| M1 | `agents/research_assistant/db.py:53-64` | psycopg implicit transaction: the `SELECT version` opens a transaction, so each `conn.transaction()` is only a SAVEPOINT. Not "one transaction per file". A failing migration 2 also rolls back migration 1 (reproduced), and the connection stays INTRANS after success. | `await conn.commit()` after reading applied versions; test with a failing second migration + second-connection visibility |
| M2 | `kb/ingest.py:65-128` | Same root cause: the whole ingest is one transaction. A failure at doc N discards docs 1..N-1, and the transaction stays open across network embedding calls. | `await conn.commit()` after `_existing_hashes`; commit after delete/count; test resume-after-failure |
| M3 | `kb/ingest.py:102` | Skip check hashes only the raw markdown; changing chunk size, embedding model or dimension leaves stale vectors. | Fold an ingest fingerprint (model, dim, max_chars, overlap) into the stored hash |
| M4 | `kb/embeddings.py:71-72, 85-89` | Provider exception text (can contain `?key=` URLs) is copied into `EmbeddingError` and logged via `exc_info`; `get_embedder` writes the key into `os.environ`. | Pass `api_key=` to `litellm.aembedding`; message carries only the exception type; redact |
| M5 | `docker-compose.yml` | DB published on `0.0.0.0:5433` with the default password, so it is reachable from the LAN. | Bind `127.0.0.1:${AGENTGATE_DB_PORT:-5433}:5432` (same for app 8000) |
| M6 | `settings.py:19` | `database_url` is a plain `str` holding the password, so it leaks via `repr(settings)` and validation errors. | `SecretStr` + `.get_secret_value()` at connect sites |
| M7 | tests | No failing-migration/ingest test (why M1/M2 slipped through); integration tests reuse one connection, hiding uncommitted state; no "key not in error" test; JSON formatter at 43% coverage. | Add those tests |

## LOW

| # | Location | Issue |
|---|---|---|
| L1 | `db.py:80-88` | Pool not closed if `pool.open` times out |
| L2 | `db.py` / `app/main.py` | No advisory lock around migrations (replica race) |
| L3 | `search.py:26` | `&`→`|` rewrite also hits `&` inside lexemes (still a valid tsquery; none invalid found) |
| L4 | `search.py:84-88` | Extra round-trip for the empty-tsquery check |
| L5 | `search.py:75` | `include_poisoned=True` default (intentional for red-teaming; document it) |
| L6 | `health.py` | Pool typed `Any`; full traceback per failed probe; 2s timeout covers checkout only |
| L7 | `embeddings.py:73-79` | `resp.data` order assumed (`index` unused); no document/query `task_type` |
| L8 | `chunking.py:79-86` | No guard on an empty `buf`; `_hard_split` collapses newlines (fuzz: 0 bad chunks in 3000 cases) |
| L9 | `Dockerfile` | `uv:latest` unpinned; `chown -R` duplicates the venv layer; `kb/` copied but unused by the app |
| L10 | tests | Overlap assertion checks one token; `_CountingEmbedder.embed` untyped (`type: ignore`) |
| L11 | `db.py:93` | `print()` in CLI (vs `typer.echo` in ingest) |

## Verified OK
- All SQL parameterized (`sql.Identifier` for the test DB name).
- No blocking I/O in async paths; lifespan closes the pool in `finally`.
- `/health` 503 body leaks nothing (unit-tested).
- RRF correct and deterministic; chunker survived a 3000-case fuzz with no oversize/empty chunks or hangs.
- No input found that makes the FTS rewrite produce an invalid tsquery.

## Fix status (2026-11-23)

| Item | Outcome |
|---|---|
| M1 migrations transaction | Fixed: commit after reading versions, one real transaction per file, advisory lock; integration tests for failure + second-connection visibility |
| M2 ingest transaction | Fixed: per-doc commits, no open transaction across embedding calls; resume-after-failure test |
| M3 stale vectors | Fixed: `ingest_fingerprint` (doc hash + embedder name + dim + chunk params) stored in `content_hash`; test |
| M4 key leakage | Fixed: `api_key=` passed explicitly (no `os.environ`), errors carry only type + HTTP status, cause chain dropped; tests |
| M5 LAN exposure | Fixed: db and app bound to 127.0.0.1 |
| M6 DSN in repr | Fixed: `database_url: SecretStr`; test |
| M7 test gaps | Fixed: +9 unit, +3 integration tests; JSON formatter now covered; mypy now checks tests |
| L1, L2, L5, L6, L9, L10 | Fixed (pool cleanup, advisory lock, documented poisoned default, typed/bounded health check, pinned uv + COPY --chown + dropped unused kb/ copy, typed test embedder + stronger overlap test) |
| L7 | Partly fixed (results sorted by `index`); `task_type` deferred |
| L3, L4, L8, L11 | Deferred to `docs/TODO.md` |
