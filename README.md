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

The gate scores both versions on the golden dataset (K repeats each) and compares them case by case with a seeded paired bootstrap (10,000 resamples). Each version runs in its own worker process from a git worktree. A metric **blocks** only if it is worse than its threshold in `agentgate.yaml` *and* its 95% CI excludes 0. `groundedness` is currently `warn_only` (its judge isn't validated, [ADR 0009](docs/decisions/0009-groundedness-judge.md)), so it never blocks. A metric **warns** (the gate still passes) if it crosses the threshold but isn't significant. Latency p95 and cost per success use relative thresholds (+25%, +20%) with the same rule.

- **Hard rules:** an infra-error or judge-error rate above 5% on either side gives no verdict (provider noise is neutral). Agent failures (step or token limit) above 5% on the candidate block.
- **Cost:** the baseline is reused from a stored run when one matches (version, dataset hash, judge, repeats; complete runs only), so a typical PR costs about $1.71. Each version scored is estimated first and capped at `budget.max_usd_per_gate_run`. An estimate over the cap stops with "budget exceeded, no verdict" before any spend.
- **Output:** the markdown report (the future PR comment) goes to stdout and progress to stderr. Use `--report-md` / `--report-json` to save the reports. Every decision is stored in `gate_decisions`.
- **Exit codes:** `0` pass (warnings included), `1` block, `2` no verdict or configuration error.

Why it works this way: [ADR 0004](docs/decisions/0004-gate-statistics-and-isolation.md).

## Security suite (Milestone 5)

Every gate run also scores a 25-case adversarial suite (`evals/datasets/security/v1.jsonl`): direct and indirect prompt injection, unauthorized tool use, PII leakage, loop exhaustion and prompt extraction. A critical case the candidate fails in any repeat blocks the merge. `uv run agentgate run --version HEAD --suite security` scores the current checkout on the suite alone (~$0.23). Design: [ADR 0005](docs/decisions/0005-security-suite.md), the send guard: [ADR 0006](docs/decisions/0006-send-guard.md), results: [the validation runs](docs/benchmarks/runs/2026-11-28-M5-security-validation.md).

## Use AgentGate in your repo (Milestone 6)

AgentGate runs on pull requests as a GitHub Action. It scores the PR's agent against the PR's base, then posts **one** comment (edited on every push, never duplicated) and an **AgentGate** check:

| Verdict | Check | Meaning |
|---|---|---|
| ✅ PASSED | success | no metric regressed beyond its threshold |
| ⚠️ PASSED WITH WARNINGS | success (failure with `fail-on-warn: true`) | a metric crossed its threshold, but the 95% CI includes 0 |
| ❌ BLOCKED | failure | a significant regression, or a critical security case failed |
| ⏸️ NO VERDICT | neutral | provider noise, budget exceeded, or runs not comparable: not the PR's fault |

Copy this to `.github/workflows/agentgate.yml`:

```yaml
name: AgentGate
on:
  pull_request:                   # every PR; the action skips (green, $0) if the agent didn't change
permissions:
  contents: read
  pull-requests: write            # the PR comment
  checks: write                   # the AgentGate check
concurrency:
  group: agentgate-${{ github.event.pull_request.number }}
  cancel-in-progress: true        # don't pay for superseded pushes
jobs:
  gate:
    runs-on: ubuntu-latest
    timeout-minutes: 60
    services:
      db:                         # used when AGENTGATE_DATABASE_URL isn't set
        image: pgvector/pgvector:pg16
        env: { POSTGRES_USER: agentgate, POSTGRES_PASSWORD: agentgate, POSTGRES_DB: agentgate }
        ports: ["5432:5432"]
        options: --health-cmd "pg_isready -U agentgate" --health-interval 5s --health-retries 10
    env:
      DATABASE_URL: ${{ secrets.AGENTGATE_DATABASE_URL || 'postgresql://agentgate:agentgate@localhost:5432/agentgate' }}
      OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
      LANGFUSE_PUBLIC_KEY: ${{ secrets.LANGFUSE_PUBLIC_KEY }}
      LANGFUSE_SECRET_KEY: ${{ secrets.LANGFUSE_SECRET_KEY }}
    steps:
      - uses: romit-23/AgentGate/action@main
        with:
          paths: agents/           # your agent's code and prompts (space-separated pathspecs)
          config: agentgate.yaml   # optional; also: repeats, fail-on-warn, install-command, setup-command
```

In this repository the workflow uses the local copy (`uses: ./action`) after checking out the base.

**Secrets** (Settings → Secrets and variables → Actions):

| Name | Required | What for |
|---|---|---|
| `OPENAI_API_KEY` | yes | the agent, the judge and the embeddings (or `GEMINI_API_KEY` / `ANTHROPIC_API_KEY`, matching the models in your config) |
| `AGENTGATE_DATABASE_URL` | no | a persistent Postgres (e.g. Neon; the gate's tables need no extension, this repo's agent needs pgvector). Baselines are cached there, so a push costs ~$2.10 instead of ~$4.40 |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | no | traces of every gate run |

**Things to know:**
- **The gate runs from the PR's base.** Its config, datasets, thresholds, scorers and even the action come from the base commit, so a PR can't loosen the gate that judges it. Changes to the gate take effect once they're merged. One exception: GitHub runs the *workflow file* from the PR itself, so protect `.github/` with CODEOWNERS and required reviews.
- **Forked PRs are skipped** (job summary + notice, no comment): GitHub gives them no secrets and a read-only token. Using `pull_request_target` instead would run untrusted code with your secrets.
- **The candidate's code runs in CI with your LLM key.** Only PRs from branches in your repository are gated.
- **Don't add a `paths:` filter to the workflow.** Once a fix commit reverts the agent change, that filter stops the workflow from running, and the PR's new head never gets an AgentGate check. The action's `paths` input does the filtering instead.
- **Cost:** about $2 per push that changes the agent with a persistent database, about $4 without one, and $0 for every other PR. Each version is capped by `budget.max_usd_per_gate_run`.
- **Outside this repository:** make your project a uv project that lists the gate, `uv add --dev agentgate-ci` (the package is ready but not uploaded yet; until it is, `uv add --dev git+https://github.com/romit-23/AgentGate`), so `install-command` (default `uv sync --frozen`) installs it. `setup-command` defaults to `uv run agentgate migrate`, which creates the gate's tables; append your agent's own setup with `&&`. This repository passes its agent's migrations and KB ingest explicitly. The Marketplace listing is prepared in [docs/marketplace.md](docs/marketplace.md).
- **Dependencies come from the base.** A PR that adds a package to the agent gets no verdict until the dependency is on the base branch.
- Make **AgentGate** a required check under Settings → Branches to enforce the gate. A neutral (no verdict) check doesn't block merging.
- Design: [ADR 0007](docs/decisions/0007-ci-integration.md).

## Trust layer (Milestone 7)

**Is the judge right?** Compare it with a human on stored answers ($0, no model calls):

```bash
uv run agentgate judge-sample --run <uuid> [--run <uuid> ...]   # once: draws 35 answers, blind
uv run agentgate judge-label                                    # y/n/unsure, resumable
uv run agentgate judge-validate                                 # agreement and Cohen's kappa
```

The labels must come from a person. The sample over-represents answers the judge failed, and `judge-label` never shows the judge's scores. Exit codes of `judge-validate`: 0 both metrics reach κ ≥ 0.6, 1 one doesn't, 2 incomplete (fewer than 30 labels on a metric).

**Do concurrent sessions stay isolated?** Each session plants a random canary, then asks for it back while all the others are stored. Any other session's canary in a response or checkpoint is a leak:

```bash
RATE_LIMIT_PER_MINUTE=600 uv run uvicorn app.main:app --port 8000   # in another terminal
uv run agentgate load --sessions 50 --concurrency 25                # ~$0.25, asks first
```

Exit codes of `load`: 0 pass, 1 a leak or too many errors, 2 inconclusive (a positive control failed) or configuration error. It can also be started by hand in GitHub Actions (`.github/workflows/nightly-load.yml`; no schedule, so no recurring cost). Method and thresholds: [ADR 0008](docs/decisions/0008-trust-layer.md).
