# Implementation Report: Milestone 1 — Foundation

## Summary
Scaffolded the repo (uv, ruff, strict mypy, pytest, Makefile) and added a docker-compose stack (pgvector pg16 + FastAPI, both health-checked). Added a plain-SQL migration for `kb_documents`/`kb_chunks`, a 70-doc synthetic Northwind Cloud KB (fake PII, 3 poisoned docs), idempotent ingestion with Gemini embeddings via LiteLLM, hybrid search (pgvector + full-text, RRF), and `GET /health`.

## Assessment vs Reality

| Metric | Predicted (Plan) | Actual |
|---|---|---|
| Complexity | Large | Large |
| Confidence | 8/10 | Single pass; the main risk (LiteLLM dims) did not materialize |
| Files | ~100 | 113 new (70 KB docs, 22 source, 14 test, 7 config/docs) |

## Tasks Completed

| # | Task | Status | Notes |
|---|---|---|---|
| 1 | Scaffold + tooling | Done | |
| 2 | docker-compose + Dockerfile | Done | Deviated: DB host port 5433 (see below) |
| 3 | Migration + runner + ADR | Done | |
| 4 | 70-doc KB | Done | 6 pricing, 4 discounts, 16 policy, 16 runbook, 10 product, 9 faq, 6 employee, 3 org |
| 5 | Document loader | Done | |
| 6 | Chunker | Done | 70 docs → 75 chunks at 1200 chars |
| 7 | Embeddings | Done | Async `aembedding` honours `dimensions=768` (live test) |
| 8 | Ingestion | Done | |
| 9 | Hybrid search | Done | |
| 10 | FastAPI + /health | Done | |
| 11 | `.env.example` update | Done | Recreated keyless template after the user moved the key to `.env` |

## Validation Results

| Level | Status | Notes |
|---|---|---|
| Static analysis | Pass | ruff check, ruff format, mypy --strict: 0 issues |
| Unit tests | Pass | 40 passed (no network, no DB); 71% line coverage of agents/ + app/ |
| Build | Pass | `make up`: db + app healthy |
| Integration | Pass | 10 passed against the isolated `agentgate_test` DB |
| Live | Pass | Gemini returns normalized 768-dim vectors |
| Edge cases | Pass | empty and stop-word queries, stale-doc deletion, no re-embed when unchanged, `/health` 503 with DB stopped then 200 after restart |

### Real-embedding spot check (`make ingest` with Gemini)
- "What is the monthly cost of the Pro plan for 12 seats after the annual discount?" → `discounts-001, pricing-002, discounts-002, faq-001, pricing-001`
- "Who do I escalate a database incident to?" → `org-003, runbook-003, runbook-001, policy-009, faq-009`
- "How long are audit logs kept on Pro?" → `product-008, policy-008, pricing-002, pricing-005, runbook-011`
- Ingest run 1: 70 docs / 75 chunks, 70 re-embedded. Run 2: 0 re-embedded, 70 unchanged.

## Deviations from Plan
1. **DB host port 5433 instead of 5432.** WHAT: compose maps `${AGENTGATE_DB_PORT:-5433}:5432`, and the settings default URL uses 5433. WHY: a system PostgreSQL service on the dev machine already listens on 5432.
2. **`env_ignore_empty=True` in Settings** (+ `tests/unit/test_settings.py`). WHY: a `.env` copied from `.env.example` contains blank lines like `EMBEDDING_DIM=`, which crashed app startup.
3. **Integration tests use a separate `<db>_test` database.** WHY: the tests truncate KB tables and must not wipe the dev KB loaded by `make ingest`.
4. **`include_poisoned` filter tested in integration**, plus `KBDocument.raw` field (the hash source). Small additions, no scope change.
5. **README.md created** (hatchling needs the `readme` file); it holds the quickstart.

## Issues Encountered
- Port 5432 already in use → deviation 1.
- App crashed on startup from an empty `EMBEDDING_DIM` in `.env` → deviation 2.
- `.env` still points `DATABASE_URL` at `localhost:5432` with the template's `CHANGE_ME` password, so local commands were run with `DATABASE_URL=...:5433` exported. **The user needs to fix `.env`** (or delete that line, so the default applies).

## Tests Written

| Test file | Tests | Area |
|---|---|---|
| tests/unit/test_documents.py | 9 | frontmatter parsing/validation |
| tests/unit/test_chunking.py | 6 | chunker |
| tests/unit/test_embeddings.py | 7 | hashing + LiteLLM embedders (mocked) |
| tests/unit/test_rrf.py | 4 | rank fusion |
| tests/unit/test_health.py | 2 | /health 200/503, no detail leak |
| tests/unit/test_kb_corpus.py | 10 | KB consistency, fake-PII rules |
| tests/unit/test_settings.py | 2 | env handling |
| tests/integration/* | 10 | migrations, ingest, hybrid search, health with real DB |
| tests/integration/test_embeddings_live.py | 1 | real Gemini (live) |

## Next Steps
- [ ] User: move the Gemini key out of `.env.example` into `.env`, set `DATABASE_URL` in `.env` to port 5433 (or delete it), then Task 11
- [ ] Step C: `/ecc:python-review`, `/ecc:code-review`
- [ ] Step D: verify against PRD §14 and commit
