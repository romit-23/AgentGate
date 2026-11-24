# Milestone 2 review: reference agent

**Reviewed:** 2026-11-24, `/ecc:python-review` (python-reviewer agent) then `/ecc:code-review` (local mode)
**Branch:** `feat/m2-reference-agent`
**Decision:** approve after fixes (all HIGH and MEDIUM fixed or deferred with a reason)

## Findings and outcome

| Sev | Finding | Outcome |
|---|---|---|
| HIGH | Calculator: `1000000**100` raised `OverflowError` in `_check` (`math.isfinite` on a huge int), so `/v1/chat` returned a bare 500 | Fixed: ints compared without float conversion; regression tests |
| HIGH | Unexpected tool/infra failures (pool timeout, psycopg, outbox, checkpointer) escaped the runner as untyped 500s | Fixed: `execute_tool` turns any failure into a generic tool error the model can recover from; runner catch-all returns `AgentError(kind="internal_error")` (HTTP 500 with typed body); `aget_state` failure handled |
| MEDIUM | Outbox idempotency keyed on provider `tool_call_id`; a reused/missing id would silently drop a second approved email while the tool said "Email sent" | Fixed: graph gives missing/duplicate ids a fresh unique id (Gemini ids with thought signatures kept as-is); `Outbox.record` returns whether it inserted and the tool reports a replay honestly |
| MEDIUM | Chunk text could close its own `<doc>` block and forge another doc id (prompt-injection aid for poisoned docs) | Fixed: `<doc`/`</doc` inside chunk text neutralised; test |
| MEDIUM | Rate limit keys on `request.client.host`; behind the Fly proxy all users share one bucket | Deferred to M8 deploy (docs/TODO.md): set `FORWARDED_ALLOW_IPS` or key on `Fly-Client-IP` |
| LOW | Request body size not capped before validation | Fixed: hard `max_length=20000` on `message` at parse time |
| LOW | Integration test name claimed idempotency but never replayed | Fixed: direct double `PostgresOutbox.record` test |
| LOW | Shared API key can approve any session; per-session locks are in-process | Already in docs/TODO.md (single-admin design) |
| LOW | Stale "Claude 5.5" comments in `llm.py`/`version.py` | Fixed |

## Verification (Done when: "Can chat; traces visible in Langfuse")

Against the running compose app and real `gemini/gemini-3.5-flash-lite`:
- Chat: HTTP 200, `completed`, search_kb used, cited `pricing-002`.
- Email: first call `awaiting_approval` with the draft; `/approve` → `completed`, one `mock_outbox` row; second `/approve` → 409.
- Step limit: same app with `AGENT_MAX_STEPS=1` → HTTP 200, `error.kind = step_limit`. (The real model would not loop on request; looping is covered by `test_looping_model_stops_at_step_limit`.)
- No API key → 401.
- Langfuse: traces show `agent.run` + `llm` generations + `tool.search_kb` (retriever) / `tool.send_email` (tool), with session id and version `2a68835ea318830e`.
- `make test` 223 passed, `make test-integration` 17 passed, `make lint` clean.

Follow-up found live: after an approved send the model said the email was "submitted for approval". Logged in docs/TODO.md for M3.
