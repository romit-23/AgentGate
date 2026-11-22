# AgentGate

AgentGate is a CI/CD release gate for LLM agents. Before a new agent version (prompt, model, tool or retrieval change) ships, it runs the candidate and the current baseline against a golden dataset and an adversarial security suite (K repeats each), compares them with a paired bootstrap, and **blocks the merge if quality, safety, cost or latency regress by a statistically significant amount**. The verdict is posted as a GitHub check and a single updating PR comment. A small LangGraph research assistant over a synthetic "Northwind Cloud" knowledge base is the system under test; the gate is the product.

**Source of truth:** [docs/PRD.md](docs/PRD.md). Build workflow: [docs/PLAYBOOK.md](docs/PLAYBOOK.md).

## Stack

Python 3.12, uv, FastAPI, Pydantic v2, LangGraph (+ Postgres checkpointer), LiteLLM, Postgres 16 + pgvector, DeepEval, Langfuse, Typer, pytest (+ pytest-asyncio, httpx), ruff, mypy, Docker / docker-compose. Dashboard: Jinja2 + HTMX (no SPA).

## Conventions

- Repo layout follows PRD section 19 (`agentgate/` core package, `agents/research_assistant/`, `app/`, `kb/`, `evals/`, `action/`, `tests/{unit,integration,security,load}/`). Only create what the current milestone needs.
- Type hints everywhere; mypy must pass. Ruff for lint + format.
- Async I/O for network and DB calls.
- **No real LLM or network calls in unit tests.** Use fakes/fixtures. Real-API tests are marked `@pytest.mark.live` and skipped by default.
- The gate never imports LangGraph directly; it talks to agents only through the `AgentAdapter` protocol (`agentgate/adapters/base.py`).
- Secrets only via `.env` (never committed); `.env.example` lists every variable with no real values. Never paste keys into chat.
- Conventional commits (`feat:`, `fix:`, `test:`, `chore:`, `docs:`, `refactor:`), grouped by concern. Don't push unless asked.
- Every result must be traceable to version_id + dataset hash + judge version + git SHA.

## Decisions (resolved 2026-11-22, PRD section 21)

| Decision | Choice | Notes |
|---|---|---|
| Agent model | `claude-haiku-5-5` (Anthropic, via LiteLLM) | $0.10 / $0.50 per 1M tokens. Claude 5.5 models reject non-default `temperature`; leave sampling at the default and record "default" as the temperature in the version tuple. |
| Judge model | Cheap model from a **different vendor** (Gemini Flash or GPT mini class), pinned | Exact model chosen and pricing verified at the start of Milestone 3. Must differ from the agent, run at temperature 0, and use versioned prompts (`judge-v1`). A Sonnet-class judge would be about $4 per gate run, which is over budget. |
| Embeddings | `gemini/gemini-embedding-2` at 768 dims (L2-normalized), via LiteLLM | Anthropic has no embeddings endpoint. The dimension is fixed by `vector(768)` in `migrations/0001_kb.sql`; changing it needs a migration. |
| "Stronger candidate" for the model-swap demo | `claude-sonnet-5-5` | Used only in demo/planted-regression runs. |
| Hosting | Fly.io (1 shared-CPU machine) + Neon free Postgres (pgvector) | |
| Package name | `agentgate-ci` on PyPI (`agentgate` is taken) | Import name and CLI command stay `agentgate`. |
| Langfuse | Cloud free tier | Move to self-hosted only if trace volume exceeds the quota. |
| Budget | ≤ $1 per gate run, < $20/month | Estimated about $0.65 per gate run with the choices above. |

## Current milestone

**Milestone 1 (Foundation) done → next: Milestone 2 (reference agent: LangGraph, tools, approval, budgets, tracing).** Update this line at the end of every milestone.

Local dev notes: the compose Postgres listens on `127.0.0.1:5433` (a system Postgres owns 5432). `make up`, `make ingest`, `make test`, `make test-integration` (isolated `agentgate_test` DB), `make test-live` (real Gemini), `make lint` (ruff + mypy strict incl. tests).

## Non-goals (v1, from PRD section 3)

- Building a tracing UI. Langfuse does that.
- Building scoring primitives from scratch. Use DeepEval, and write custom evaluators only for agent-specific metrics.
- Multi-tenant SaaS, billing, or user accounts beyond a single admin key.
- Kubernetes, microservices or MLflow.
- Claiming the agent is "secure". AgentGate reports pass rates on a documented suite, nothing more.

If something useful falls outside the current milestone or these non-goals, list it in `docs/TODO.md` instead of building it.
