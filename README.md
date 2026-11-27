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

Tests: `make test` (no network, no DB; enforced by a socket guard), `make test-integration` (compose DB), `make test-live` (one real agent call and one real judge call).

## Evaluate the agent (Milestone 3)

```bash
make up && make migrate && make ingest          # stack, schema (incl. eval tables), KB
uv run agentgate run --version HEAD --limit 5 --repeats 1   # smoke run
uv run agentgate run --version HEAD --repeats 1             # all 50 golden cases
```

`agentgate run` scores the current checkout on `evals/datasets/golden/v1.jsonl` with the settings in `agentgate.yaml`. Each (case, repeat) runs in its own session, and email approvals follow the case's `approval` block (cases without one are rejected). Every result is scored with:
- deterministic metrics: tool selection, retrieval recall@5, refusal correctness;
- the pinned judge (`openai/gpt-5.2`, temperature 0, prompts `judge-v1`): answer correctness (GEval) and groundedness (Faithfulness).

The command stores everything in `eval_runs` / `case_results` and prints a metrics table. Each run is stamped with the agent `version_id`, the dataset's sha256, the judge fingerprint and the git SHA. Provider failures are retried; if they persist, the case-run counts as an **infra error**. Infra errors are left out of quality metrics and shown as `infra_error_rate`, so provider outages don't look like regressions. A full run (50 cases × 3 repeats) takes about 7 minutes and costs about $1.71. Use `--limit` for quick checks. Baseline results: [docs/benchmarks/RESULTS.md](docs/benchmarks/RESULTS.md).

## Gate a change (Milestone 4)

```bash
make up && make migrate
uv run agentgate run --baseline main --candidate my-branch      # or --candidate . (working tree)
uv run agentgate run --baseline main --candidate main           # A/A: should pass
uv run agentgate run --baseline main --candidate main \
    --candidate-env AGENT_MODEL=openai/gpt-5.4                   # model swap (.env applies to both sides)
uv run agentgate compare --baseline-run <uuid> --candidate-run <uuid>   # replay on stored runs, $0
```

The gate scores both versions on the golden dataset (K repeats each) and compares them case by case with a seeded paired bootstrap (10,000 resamples). Each version runs in its own worker process from a git worktree. A metric **blocks** only if it is worse than its threshold in `agentgate.yaml` *and* its 95% CI excludes 0. It **warns** (the gate still passes) if it crosses the threshold but isn't significant. Latency p95 and cost per success use relative thresholds (+25%, +20%) with the same rule.

- **Hard rules:** an infra-error or judge-error rate above 5% on either side gives no verdict (provider noise is neutral). Agent failures (step or token limit) above 5% on the candidate block.
- **Cost:** the baseline is reused from a stored run when one matches (version, dataset hash, judge, repeats; complete runs only), so a typical PR costs about $1.71. Each version scored is estimated first and capped at `budget.max_usd_per_gate_run`. An estimate over the cap stops with "budget exceeded, no verdict" before any spend.
- **Output:** the markdown report (the future PR comment) goes to stdout and progress to stderr. Use `--report-md` / `--report-json` to save the reports. Every decision is stored in `gate_decisions`.
- **Exit codes:** `0` pass (warnings included), `1` block, `2` no verdict or configuration error.

Why it works this way: [ADR 0004](docs/decisions/0004-gate-statistics-and-isolation.md).
