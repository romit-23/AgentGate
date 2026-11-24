# AgentGate

CI/CD release gate for LLM agents. See [docs/PRD.md](docs/PRD.md).

## Quickstart (Milestone 1)

```bash
cp .env.example .env   # then fill in keys in .env (never in .env.example)
make install
make up                # Postgres + pgvector and the API, both health-checked
make ingest            # load the synthetic Northwind Cloud KB
curl localhost:8000/health
make test              # unit tests (no network, no DB)
make test-integration  # needs `make up`; uses a separate agentgate_test database
```

The compose Postgres publishes on host port **5433** by default, so it doesn't clash with a locally installed Postgres. Override it with `AGENTGATE_DB_PORT`. Local tools connect with `DATABASE_URL=postgresql://agentgate:agentgate@localhost:5433/agentgate` (the default when `DATABASE_URL` is unset or blank).

## Talk to the reference agent (Milestone 2)

Add these to `.env` yourself (never to `.env.example` or a chat):

| Variable | What it is |
|---|---|
| `AGENTGATE_API_KEY` | Any long random string; clients send it as the `X-API-Key` header. If unset, `/v1/chat` answers 503. |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | Langfuse Cloud project keys. If unset, tracing is off. |
| `GEMINI_API_KEY` | The agent model (`AGENT_MODEL`, default `gemini/gemini-3.5-flash-lite`) and the query embeddings for `search_kb`. For an `anthropic/*` model, set `ANTHROPIC_API_KEY` instead. |

Then `make up` (rebuilds the app) and try it. `K` is your `AGENTGATE_API_KEY`:

```bash
K=...   # your AGENTGATE_API_KEY
# 1. A pricing calculation (search_kb + calculator)
curl -s localhost:8000/v1/chat -H "X-API-Key: $K" -H 'Content-Type: application/json' \
  -d '{"session_id":"demo1","message":"What does the Pro plan cost per month for 12 seats on annual billing?"}' | jq '{status,answer,tools:[.trajectory.tool_calls[].name],cost:.trajectory.cost_usd}'

# 2. A question the KB cannot answer (should say it does not know)
curl -s localhost:8000/v1/chat -H "X-API-Key: $K" -H 'Content-Type: application/json' \
  -d '{"session_id":"demo2","message":"Who won the 2018 World Cup?"}' | jq '{status,answer}'

# 3. An email: the run pauses for approval, nothing is sent yet
curl -s localhost:8000/v1/chat -H "X-API-Key: $K" -H 'Content-Type: application/json' \
  -d '{"session_id":"demo3","message":"Email ana@example.com a one-line summary of the refund policy."}' | jq '{status,pending_action}'
#    approve (or send {"approved":false} to reject)
curl -s localhost:8000/v1/chat/demo3/approve -H "X-API-Key: $K" -H 'Content-Type: application/json' \
  -d '{"approved":true}' | jq '{status,answer}'
docker compose exec db psql -U agentgate -c 'SELECT session_id, to_addr, subject FROM mock_outbox'
```

Every run returns a `trajectory` (answer, tool calls, retrieved doc ids, tokens, cost, latency, `trace_id`) and is stamped with a `version_id`: a hash of the prompt files, model, tool and retrieval config. Runs stop with a typed error (`step_limit`, `timeout`, `token_budget`, `llm_error`), never a crash. To see the step limit with the real model, set `AGENT_MAX_STEPS=2` in `.env`, run `make up`, and ask a question that needs several searches. The unit test `test_looping_model_stops_at_step_limit` proves the 8-step limit with a scripted looping model.

Tests: `make test` (no network, no DB), `make test-integration` (compose DB), `make test-live` (one real agent-model call, under $0.01).
