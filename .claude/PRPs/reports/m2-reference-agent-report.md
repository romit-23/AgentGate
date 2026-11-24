# Implementation Report: Milestone 2 — Reference agent

## Summary
Built the system under test: a LangGraph research assistant over the Northwind Cloud KB with `search_kb`, `calculator` and `send_email` tools. `send_email` pauses the run with a LangGraph interrupt; the email is recorded to `mock_outbox` only after approval, from a node that cannot re-run before the decision. Each run is bounded (≤8 steps, ≤30 s, per-run token budget), versioned (`version_id` hash), traced to Langfuse (agent/generation/retriever/tool spans with `session_id` + `version_id`), and returns a `Trajectory`. Exposed as `POST /v1/chat` and `POST /v1/chat/{session_id}/approve` behind an `X-API-Key` header (fail-closed) and a per-IP sliding-window rate limit. Conversation state persists in Postgres via the LangGraph checkpointer.

## Assessment vs Reality

| Metric | Predicted (Plan) | Actual |
|---|---|---|
| Complexity | Large | Large |
| Files changed | ~26 created + 6 updated | 31 created + 11 updated (incl. lockfile, docs) |
| Source / test lines | — | ~1,430 source / ~1,510 test |

## Tasks Completed

| # | Task | Status | Notes |
|---|---|---|---|
| 1 | Dependencies + settings | Done | Hard bounds via `Field(ge, le)` |
| 2 | Trajectory models | Done | `agentgate/adapters/base.py`, no LangGraph import |
| 3 | Prompt + version hash | Done | |
| 4 | Calculator | Done | AST allowlist + size bounds |
| 5 | Email validator + outbox + migration 0002 | Done | Idempotent per (session, tool_call) |
| 6 | search_kb | Done | |
| 7 | Tool registry | Done | Deviated: file layout (see below) |
| 8 | LLM wrapper | Done | |
| 9 | Checkpointer | Done | Separate pool; ADR addendum |
| 10 | Tracing | Done | |
| 11 | Graph | Done | |
| 12 | Runner | Done | Added dangling-tool-call repair (see below) |
| 13 | API | Done | |
| 14 | Integration tests | Done | |
| 15 | Live smoke test | Written, **not run** | Needs the user's OK for a paid call |
| 16 | Docs | Done | README, ADR addendum, TODO, CLAUDE.md, .env.example |

## Validation Results

| Level | Status | Notes |
|---|---|---|
| Static analysis | Pass | `make lint`: ruff, ruff format, mypy strict on 69 files, 0 issues |
| Unit tests | Pass | 195 passed (146 new), no network/DB |
| Integration | Pass | 16 passed (3 new) against compose Postgres |
| Build | Pass | `make up`: image rebuilt, app + db healthy; `/health` 200; `/v1/chat` without key → 401; checkpoint tables + `mock_outbox` exist; app logs `app.started` with `version_id a85d6d4f53baaa19` |
| Coverage (unit) | 87% total | New modules 91–100% |
| Live test | Not run | `make test-live`, est. < $0.01 |
| Manual curl / Langfuse UI | Not run | Paid model calls; awaiting user OK |

## Deviations from Plan

1. **Tool module layout.** WHAT: `ToolError` lives in `tools/base.py` and the specs, `ToolDeps` and `execute_tool` live in `tools/registry.py` (the plan said `tools/__init__.py`). WHY: `calculator`/`search_kb` import `ToolError`, and the registry imports them, which would be a circular import through `__init__`.
2. **Invalid email drafts report status `error`, not `rejected`.** WHAT: a draft that fails validation is never shown for approval; the tools node's re-validation reports it as `error`. WHY: `rejected` now means only "a human said no", which is the cleaner signal for the M3/M5 scorers.
3. **Dangling tool calls are closed on the next turn.** WHAT: if a run times out during tool execution, the next `chat` adds `tool call cancelled` tool messages before the new user message. WHY: found by a test. Without it the history holds an unanswered tool call, which providers reject, so the session would be stuck.
4. **The system prompt is prepended per call, not stored in the checkpoint.** WHY: a prompt change (a new version) takes effect for existing sessions, and checkpoints don't duplicate it.
5. **`create_app(chat_model=...)`** was added (the plan allowed "pick the smaller change") for the full-app integration test.
6. **Integration `test_settings` clears the Langfuse keys** so tests never send traces, even when `.env` has keys.
7. **Ruff ignores S106 in `tests/**`** (fake secrets passed as keyword args), alongside the existing S105.

## Issues Encountered

- **Langfuse caches its tracer per public key.** A second `Langfuse(...)` with the same key reused the first test's (already shut down) exporter, so no spans were captured. Fix: a unique public key per test.
- **LangGraph's `END` is typed `str`**, so mypy rejected the `Literal` router return. Fix: a local `Literal["__end__"]` constant.
- `ruff format` also re-indented Python code blocks inside the plan markdown (cosmetic).

## Tests Written

| Test file | Tests | Area |
|---|---|---|
| `tests/unit/test_settings.py` | +10 | Defaults, hard bounds, secrets not in repr |
| `tests/unit/test_calculator.py` | 34 | Arithmetic, injection, DoS bounds |
| `tests/unit/test_email_tool.py` | 13 | Address/subject/body validation, header injection, idempotent outbox |
| `tests/unit/test_search_tool.py` | 11 | Formatting, truncation, k clamping, bad queries, embedding failure |
| `tests/unit/test_tool_registry.py` | 14 | Specs, dispatch, malformed args, approval gating, re-validation |
| `tests/unit/test_llm.py` | 5 | Message conversion, usage/cost, no temperature, key redaction |
| `tests/unit/test_version.py` | 10 | Determinism, what does/doesn't change the hash |
| `tests/unit/test_graph.py` | 18 | Approval flow, limits, timeout recovery, isolation, LLM errors |
| `tests/unit/test_tracing.py` | 5 | Span types, linkage, metadata, usage/cost, disabled client |
| `tests/unit/test_security.py` | 11 | Rate limiter, API key 401/503 |
| `tests/unit/test_chat_api.py` | 15 | Routes, 409/422/429/502, log hygiene |
| `tests/integration/test_agent_pg.py` | 3 | Checkpointer restart-resume, outbox row, real retrieval, full app |
| `tests/integration/test_agent_live.py` | 1 | Real model uses the calculator (live, skipped by default) |

## Next Steps
- [ ] User OK → `make test-live` and the README curl checks; confirm traces in the Langfuse UI
- [ ] `/ecc:python-review`, then `/ecc:code-review`
- [ ] Verify against PRD §14 "Done when", then commit
