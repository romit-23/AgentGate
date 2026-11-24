# ADR 0001: Plain SQL migrations instead of Alembic

- **Status:** Accepted
- **Date:** 2026-11-22

## Decision
Schema changes are numbered plain SQL files in `migrations/` (`NNNN_description.sql`), applied in order by a ~40-line runner (`agents/research_assistant/db.py`). The runner records applied versions in a `schema_migrations` table, and each file runs in its own transaction.

## Why
There's no ORM. The data access is raw parameterized SQL, and there are only a handful of tables. pgvector and tsvector DDL (vector columns, HNSW/GIN indexes, generated columns) reads most clearly as raw SQL. Alembic would add SQLAlchemy and autogenerate machinery we'd never use.

## Transaction semantics
psycopg 3 opens an implicit transaction on the first statement, so a `conn.transaction()` block nested inside it is only a SAVEPOINT. The runner commits after reading `schema_migrations`, so each file's block is a real BEGIN/COMMIT. A failing file therefore leaves earlier files applied. A session-level `pg_advisory_lock` serializes concurrent runners (e.g. app replicas starting together). Integration tests check this from a second connection.

## Consequences
- No automatic down-migrations. A rollback is a new forward migration.
- The embedding dimension is fixed in SQL (`vector(768)`). `check_embedding_dim` refuses to start if `EMBEDDING_DIM` disagrees, so changing the model's dimension needs a new migration.

## Addendum (2026-11-23, Milestone 2): third-party schema
The LangGraph Postgres checkpointer (`langgraph-checkpoint-postgres`) owns its own tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`) and creates and migrates them itself through `AsyncPostgresSaver.setup()`, which the app runs at startup (it is idempotent). These tables are deliberately **not** in `migrations/`: copying the library's DDL would drift from the library version. Our own tables (`kb_*`, `mock_outbox`) stay in plain SQL here. The checkpointer uses a separate connection pool, because it needs autocommit, dict rows and no prepared statements.
