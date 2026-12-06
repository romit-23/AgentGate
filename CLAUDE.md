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
| Agent model | `openai/gpt-5.4-mini` (via LiteLLM) | **Changed 2026-11-27** from `gpt-4o-mini` (the 2026-11-26 baseline) to a GPT-5.2+ model, see [ADR 0003](docs/decisions/0003-openai-model-stack.md). $0.75 / $4.50 per 1M tokens. Sampling stays at the provider default ("default" in the version tuple). `provider_api_key` picks the key from the model's provider prefix (`gemini/`, `openai/`, `anthropic/`), so switching provider is a config change. |
| Judge model | `openai/gpt-5.2`, pinned, temperature 0, prompts `judge-v1`, 60 s timeout | **Changed 2026-11-27** from `gpt-4.1-mini` (ADR 0003). $1.75 / $14 per 1M tokens. Of the GPT-5.2+ models on the key, only 5.2, 5.4, 5.4-mini and 5.4-nano accept `temperature=0`; 5.5 and 5.6-* reject it, so they can't be the judge. A full-size judge grading a smaller agent. Same vendor, so self-preference risk is higher. The M7 judge-validation check (κ ≥ 0.6 against hand labels) is the guard on judge quality and can't be cut. Changing the judge changes the fingerprint and invalidates cached baselines. |
| Embeddings | `openai/text-embedding-3-small` at 768 dims (L2-normalized), via LiteLLM | **Changed 2026-11-26** (ADR 0003); KB re-ingested. The dimension is fixed by `vector(768)` in `migrations/0001_kb.sql`; changing it needs a migration. |
| "Stronger candidate" for the model-swap demo | `openai/gpt-5.4` | $2.50 / $15 per 1M tokens. Used only in demo/planted-regression runs. |
| Hosting | Self-hosted dashboard: Fly.io (1 shared-CPU machine, optional) + Neon free Postgres (pgvector) | **The website (ADR 0014, 2026-12-06) must cost $0:** homepage, video and `/demo` on Cloudflare Pages; sign-in, ingest and per-repo dashboards as FastAPI (`web/`) on Vercel Hobby (non-commercial use only); a separate Neon free database. Free subdomains (`*.pages.dev`, `*.vercel.app`), no card, no paid domain. |
| Package name | `agentgate-ci` on PyPI (`agentgate` is taken) | Import name and CLI command stay `agentgate`. |
| Langfuse | Cloud free tier | Move to self-hosted only if trace volume exceeds the quota. |
| Budget | ≤ $3 per gate run | **Raised 2026-11-27** from $1, because the gpt-5.2 judge costs ~$0.0128 per case-run (measured; 6× gpt-4.1-mini). About $2.20 per 150-run gate run ($0.28 agent + $1.92 judge), ~$45/month at 20 runs, more when the baseline isn't cached. Enforced on agent + judge spend by the runner; a run that hits it is `budget_exceeded` and can't be a baseline. **Applies per version scored** (ADR 0004): a cold baseline is a separate run, cached afterwards. |

## Current milestone

**Website (v2), phase 2 of 5: accounts** (code done on branch `feat/website-phase2`: GitHub App user sign-in with state + PKCE, the GitHub token revoked right after reading the profile, server-side sessions in a separate website database (`web/sql/`, `make web-migrate`), `/app` empty state, `/app/settings`, sign out, delete account; accounts stay off until `WEB_APP_URL`, `WEB_DATABASE_URL` and the App's client id/secret are set; next the owner creates the GitHub App, docs/deploy.md). Phase 1, public site, live at https://agentgate-ci.pages.dev (PR #33; `web/` FastAPI + Jinja pages, GSAP motion, video with captions, `make web` / `make web-site` static export for Cloudflare Pages, docs/deploy.md; next the owner creates the Pages project and approves the legal drafts, then phase 2, GitHub sign-in). Phase 0: decisions and docs (branch `docs/website-phase0`, plan [docs/plans/2026-12-05-hosted-website.md](docs/plans/2026-12-05-hosted-website.md), [ADR 0014](docs/decisions/0014-hosted-website.md)). Owner confirmed D1–D8 on 2026-12-06: GitHub App sign-in (Metadata: read), results uploaded by the action with GitHub OIDC (opt-in `dashboard-url`, a failed upload never changes the verdict), only scores/latency/cost stored (no prompts or answers), access mirrors GitHub, **$0 hosting** (Cloudflare Pages + Vercel Hobby + Neon free, free subdomains), privacy/terms as marked drafts, code in a new `web/` package that must not import the agent stack, the 8.4 MB video committed under `web/static/media/`. The owner approved the homepage mockup on 2026-12-06. Owner-only steps: creating the GitHub App and its secrets, the Vercel/Pages/Neon projects, approving legal drafts, every push/merge/release.

Before that: **Milestone 8 code done (PRs #15–#20 on main): read API + `agentgate report`, dashboard pages, `POST /api/runs` behind the admin key, deployable image with dashboard-only mode (`AGENTGATE_SERVE_AGENT=false`, `fly.toml`, docs/deploy.md), publishable `agentgate-ci` 0.1.0 + `agentgate migrate`, Marketplace listing files (docs/marketplace.md). Trust layer complete: A/A **0 of 10** blocked (upper bound 26%), replaying all 110 pairs across the two batches gave 5 latency/cost blocks with a baseline from the faster day, fixed by ADR 0010 (latency/cost block only when both runs finished within 12 h; replay: 0 blocks, all 25 stored decisions unchanged); planted regressions **5 of 5** (v1 + `evals/planted/v2.yaml`, lower bound 55%). PR #21 (comment-only demo) passed in 7:38 for $1.95. Final docs (README rewrite, RESULTS.md scorecard) on `docs/m8-final`. **OpenAI credits ran out on 2026-12-03: no new paid runs; never use the OpenAI key until the owner says it's funded.** Dashboard live as a static snapshot at https://agentgate-dashboard.pages.dev (`make site`, Cloudflare Pages, 2026-12-05). `agentgate-ci` 0.1.0 is on PyPI (tag v0.1.0, 2026-12-05). The Fly deploy is opt-in (`FLY_DEPLOY` repository variable). The action is on the GitHub Marketplace (https://github.com/marketplace/actions/agentgate-release-gate, `romit-23/agentgate-action` v0.1.0). Demo video (2 min, voiceover) embedded at the top of the README (2026-12-05). Remaining owner step: Fly deploy (optional). Optional v2: a second provider stack (TODO, "Provider credits").**

History: **Milestone 6 done (PRs #6, #8, #9, #10 on main). The gate runs on pull requests: `action/action.yml` (composite, runs from the PR's BASE, diffs `base...head` over `paths` and gates only agent changes), `agentgate ci-publish` (ONE updating PR comment + an `AgentGate` check: success/failure/neutral), `.github/workflows/agentgate.yml` (every PR) and `ci.yml` (lint, mypy, unit, integration). Persistent Neon DB via secret `AGENTGATE_DATABASE_URL` caches baselines. Design: ADR 0007. Live check on PR #7 (docs/benchmarks/runs/2026-11-29-M6-pr-validation.md): broken prompt → ❌ BLOCKED (tool_selection_accuracy −0.19), fix → ✅, same comment edited; $5.94. M5 (security suite + send guard, ADR 0005/0006) and the version-id fix (#5) are on main too. Milestone 7 phase 1 done (PR #12 on main, ADR 0008): load/isolation passes (50 sessions, 0 leaks, 0 errors, $0.18); judge validation FAILS on groundedness (correctness κ 0.81, groundedness κ 0.42, target 0.6; the judge doesn't see calculator results). Groundedness is now `warn_only`; `judge-v2`/`judge-v3` exist but `judge-v1` stays pinned (ADR 0009). Both were tested on the labeled sample and rejected (κ 0.20 / 0.08, $0.40); fresh sample v2 is unused. Decided: groundedness stays warn-only; the load workflow is manual-only. A/A test: 0 of 4 trials blocked, 95% upper bound 53% ($10.27, `agentgate aa-test`, PR #13 on main). Planted regressions: 4 of 4 blocked as predicted, 95% lower bound 47%, two on 1 of 3 repeats ($7.16, `agentgate planted-test`, `evals/planted/v1.yaml`, PR #14 on main). Then Milestone 8 (above).**

Local dev notes: the compose Postgres listens on `127.0.0.1:5433` (a system Postgres owns 5432). `make up`, `make ingest`, `make test`, `make test-integration` (isolated `agentgate_test` DB), `make test-live` (real provider APIs), `make lint` (ruff + mypy strict incl. tests).

## Non-goals (v1, from PRD section 3)

- Building a tracing UI. Langfuse does that.
- Building scoring primitives from scratch. Use DeepEval, and write custom evaluators only for agent-specific metrics.
- Multi-tenant SaaS, billing, or user accounts beyond a single admin key. **Exception (ADR 0014):** the hosted website may have GitHub sign-in accounts and per-repository dashboards. Still no billing.
- Kubernetes, microservices or MLflow.
- Claiming the agent is "secure". AgentGate reports pass rates on a documented suite, nothing more.

If something useful falls outside the current milestone or these non-goals, list it in `docs/TODO.md` instead of building it.
