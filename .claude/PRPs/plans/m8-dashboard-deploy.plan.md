# Plan: Milestone 8 — dashboard, deploy, publish, docs

**Status: approved 2026-12-02, in progress.**

**Owner's decisions (2026-12-02):** D1–D5, D7 as recommended. D6: MIT. D8 overridden: run the 6 extra A/A trials (~$12.25) and a 5th planted regression (`evals/planted/v2.yaml`, ~$2) during M8. Deploying is **not** authorized: build the deploy files, but no `fly` commands, no deploy secrets, no `v*` tag that would trigger `deploy.yml`. Claude may push, open and merge PRs once every required check passes. TestPyPI/PyPI uploads and Marketplace publishing need the owner's accounts, so they stay owner steps.

## Summary
Add the read API and a server-rendered dashboard over the results AgentGate already stores, deploy it, make the CLI and the action installable by other repos, and write the final docs. Seven small PRs, none of which changes `agents/`, so each should get a green $0 AgentGate check and the cached baselines stay valid.

## Source
`docs/PLAYBOOK.md` Milestone 8; `docs/PRD.md` 7.9 (`report`, deferred here by the M4 plan), 7.10, 11, 13, 22.

## What already exists (checked 2026-12-02, main = 780816e)

| Item | State | Evidence |
|---|---|---|
| `/health`, `/v1/chat`, `/v1/chat/{id}/approve`, `/docs` | Built | `app/main.py`, `app/routes/` |
| `POST /api/runs`, `GET /api/runs/{id}`, `/api/decisions/{id}`, `/api/versions` | Missing | no `/api` router |
| Dashboard `/`, `/runs/{id}` | Missing | no templates or static files |
| `agentgate report` | Missing | no such command in `agentgate/cli.py` |
| Data the dashboard needs | Stored | `gate_decisions.report_json` holds the full `GateReport` (deltas, CIs, security); `case_results` holds scores and trace ids |
| Admin key | Name only | `AGENTGATE_ADMIN_KEY` is in `.env.example`; no settings class reads it |
| Dockerfile | Single-stage, non-root, 1.14 GB | no `evals/` or `agentgate.yaml` in the image |
| `fly.toml`, `deploy.yml`, release workflow, `LICENSE` | Missing | |
| Wheel | Builds, **not publishable** | see findings 4 and 5 |
| Action | Works in this repo | `action/action.yml`; PR #7 |
| `docs/architecture.md` | Missing | |
| ADRs asked for by the playbook | 1 of 4 | 0004 covers statistical gating; missing: judge separation, Langfuse, modular monolith |
| README | Stale | still milestone-by-milestone; Gemini variables in the M2 section |

### PRD 22 today
| Box | State |
|---|---|
| `docker compose up` full stack | Built in M1; re-verify at the end |
| `agentgate run` verdict with CIs | Done (M4) |
| Security suite; critical failure blocks | Done (M5) |
| Single updating comment + check | Done (M6, PR #7) |
| Example repo, ≥ 3 real gated PRs | **1 PR** (#7, blocked then passed) |
| A/A, planted, judge validation in `RESULTS.md` | Done; the box asks for results, not targets. Targets missed: A/A 4 of 10, planted 4 of 5–8, groundedness κ 0.42 of 0.6 |
| Load/isolation at 50 sessions | Done (M7) |
| Public dashboard, `/docs`, `/health` | Not started |
| README: diagram, quickstart, numbers, limitations | Partial |
| Demo video | Owner, last |

## Findings the design depends on

1. **All 18 local decisions have no PR number.** PR #7's decisions are in the Neon database used by CI. A dashboard on that database starts with one PR's runs; M4–M7 results exist only in the local Postgres.
2. **Copying the local runs into that Neon database would corrupt the gate.** `_FIND_CACHED` reuses the newest matching run, so CI could compare its latency with a laptop-measured baseline. p95 was 4.9 s in CI (PR #7) and 8.0 s in one local candidate run. A masked latency regression is worse than a thin dashboard.
3. **A health check that queries the DB keeps Neon awake.** Free plan: 100 CU-hours/month, suspends after 5 idle minutes. At 0.25 CU, always on is about 183 CU-hours. Fly must probe a DB-free endpoint.
4. **The wheel ships top-level `agents` and `app` packages.** `agents` is also the import name of the OpenAI Agents SDK. The wheel must contain `agentgate` only.
5. **A PyPI install could not create its tables.** The migration runner is `agents/research_assistant/db.py`, and `migrations/` is not in the wheel. Migrations 0003–0005 are the gate's own and idempotent.
6. **Everything under `agents/research_assistant/*.py` is hashed into `version_id`.** New settings go in a new `app/settings.py`, not the agent's `Settings`.
7. **Runs use several judges and datasets.** A trend line mixing them would show judge changes as agent changes. Trends are limited to one dataset + judge fingerprint, full completed runs only.
8. **Langfuse links need a login.** Making a trace public is per trace and, per Langfuse's SDK reference, cannot be undone programmatically.
9. **Memory:** importing `app.main` takes 254 MB, 280 MB with deepeval. 512 MB fits a dashboard; scoring on the same machine would want 1 GB.
10. **The container has no git**, so a run started there would be stamped `unknown`, which breaks the traceability rule. The image needs a build-time SHA.
11. **Marketplace rules** (GitHub docs): one metadata file at the repo root, a unique name that matches no GitHub user or organization, only files the action needs, 2FA and the Developer Agreement. This repo can't be the listing, so a separate `agentgate-action` repo is needed.
12. **`main` requires the checks AgentGate, lint-and-unit and integration.** Every M8 PR goes through them.

## Decisions for the owner

| # | Question | Recommendation | Alternative |
|---|---|---|---|
| D1 | What does the public dashboard read? | **The CI Neon database, through a read-only role, with no import.** It updates on every gated PR. M4–M7 results are linked from `RESULTS.md`. | A second Neon project holding a one-off copy of local runs: fuller, but static and extra upkeep |
| D2 | Is `/v1/chat` live in public? | **No: dashboard-only mode.** No LLM key and no DB write access on the public machine. Chat stays in `docker compose`. | Full mode: needs an LLM key, a writable role and 1 GB |
| D3 | Where does `POST /api/runs` work? | **Locally / compose only.** On Fly the admin key is unset, so it answers 503. | Enabled on Fly: a public endpoint that can spend about $2 per call |
| D4 | Machine | **512 MB shared-cpu-1x, always on, about $4/month** at Fly's published RAM price (256 MB $2.19 + $6/GB-month). Confirm in Fly's calculator. | Auto-stop: cheaper, slow first request. Saves nothing on Neon once finding 3 is fixed |
| D5 | "Example repo with ≥ 3 gated PRs" | **Use this repo**: #7 plus two new demo PRs, closed unmerged. About $4.20 with a cached baseline, up to about $8.30 if none is reused. PRD 13's "demo agent repo" is then recorded as a deviation. | A separate repo with its own agent and dataset: stronger proof, much more work and cost |
| D6 | License | **MIT or Apache-2.0; owner picks.** The repo is public with no license, so nobody may legally reuse it. | — |
| D7 | Real PyPI in v1? | **TestPyPI now, PyPI after a clean install test.** PRD 14 lists PyPI as second to cut. | Both at once |
| D8 | 6 more A/A trials (about $12.25)? | **Not in M8.** Nothing here changes `agents/`, so the baseline stays usable. | Run before the demo PRs |

## PR split

### PR 1 — read API and `agentgate report` (`feat/m8-dashboard`, this branch)
Includes the CLAUDE.md wording fix and this plan.
- `agentgate/reads.py`: read-only queries and Pydantic models (versions, run, decision, failing cases). Parameterized SQL, allowlisted columns. Never returns trajectories, answers, tool arguments or `datasets.path`.
- `app/routes/api.py`: `GET /api/versions` (paged), `/api/runs/{run_id}`, `/api/decisions/{decision_id}`. Invalid uuid → 422, missing → 404, response models on every route.
- `agentgate report --run <id> --format md|json`: renders the stored decision for a run through the existing reporters. No decision: exit 2 with a clear message.
- **Tests:** unit with a fake reader; integration on seeded rows; a test that the API's JSON contains no trajectory field.
- **Done when:** `report` reproduces a stored decision's markdown, and the endpoints appear in `/docs`.

### PR 2 — dashboard pages (`feat/m8-dashboard-pages`)
- Jinja2 templates with autoescape, one CSS file and a vendored HTMX file (no CDN). Declare `jinja2` directly; 3.1.6 is already locked.
- `/`: version history (version, date, verdict, key metrics), sparklines as inline SVG, HTMX paging.
- `/runs/{id}`: metric table. Each run metric has a case-bootstrap CI; if the run was a gate candidate, also Δ and its CI from the stored report. Failing cases (golden below `success_threshold`, or a failed security check) with a trace link labeled "Langfuse (login)" when `LANGFUSE_PROJECT_ID` is set.
- Verdict of a version = its newest decision as candidate, or "baseline only". Trends follow finding 7. Every page shows the dataset, judge fingerprint and git SHA.
- Security headers and CSP, with a narrow exception for `/docs` (Swagger loads from a CDN).
- If time runs short, sparklines are the first cut (PRD 14).
- **Tests:** escaping of hostile refs and reasons; empty database; no-verdict decision with NULL runs; a trend never mixes fingerprints; no external URLs in the HTML.
- **Done when:** the pages are checked in a browser against the local database, desktop and mobile width.

### PR 3 — `POST /api/runs` (`feat/m8-run-trigger`)
- `app/settings.py` with `AGENTGATE_ADMIN_KEY`. Constant-time check, fails closed (503 unset, 401 wrong), rate-limited before the key check, like `/v1/chat`.
- Body: suite and an optional limit. Returns 202 with a pre-generated `run_id`; starts `python -m agentgate run --version HEAD` as a child process (argv list, no shell). One run at a time, else 409. The budget cap in `agentgate.yaml` applies.
- A hidden `--run-id` option on `agentgate run`, valid for a single suite only.
- `AGENTGATE_GIT_SHA` is used when git is unavailable (finding 10). With neither, the endpoint refuses to start.
- **Tests:** the process launcher is faked. No real run, $0.

### PR 4 — container and deploy files (`feat/m8-deploy`)
- Multi-stage, non-root Dockerfile with a pinned base digest, the SHA build arg, `evals/` and `agentgate.yaml`. Image scan in CI (docs/TODO.md base-image item).
- `AGENTGATE_SERVE_AGENT=false`: no migrations, agent, checkpointer or LLM key; chat routes answer 503. Dashboard pool uses psycopg's connection check, so a Neon suspend doesn't break the next request.
- `GET /livez` (no DB) for Fly. `/health` keeps its DB check.
- Client IP: use `Fly-Client-IP` only behind an explicit flag. After deploy, verify with a forged header that Fly overwrites it, since its docs don't settle spoofing.
- `fly.toml`; `deploy.yml` on `v*` tags, in a protected GitHub environment, with actions pinned by SHA. `docs/deploy.md`: the read-only role SQL (SELECT on the five eval tables), the direct (non-pooled) Neon URL for anything that migrates, rollback.
- **Tests:** dashboard-only app starts with no LLM key; a write with the read-only role fails (integration); workflow tests like `test_ci_workflows.py`.
- **Done when:** the image runs locally in both modes. **Deploying is a separate step that needs an explicit OK.**

### PR 5 — packaging (`feat/m8-package`)
- Wheel = `agentgate` only. Agent/API dependencies (fastapi, uvicorn, jinja2, langgraph*, langfuse, pgvector) move to a uv group included by default, so `uv sync --frozen` behaves as it does today. Check that the action's base install, Docker and an editable install all still import `agents` and `app`. Keep locked versions unchanged.
- `agentgate migrate`: applies 0003–0005, shipped inside the wheel, sharing `schema_migrations` with the existing runner.
- `LICENSE` (D6), project metadata, `0.1.0`. `release.yml`: trusted publishing (OIDC, no token), TestPyPI first, PyPI behind a manual approval.
- **Tests:** build the wheel, install it in a clean venv, run `agentgate --help` and `agentgate migrate` on an empty database; assert the wheel's top-level names.
- **Done when:** the clean-venv test passes in CI. Uploading needs an explicit OK.

### PR 6 — Marketplace preparation (`feat/m8-marketplace`)
- `docs/marketplace.md` and the files for `romit-23/agentgate-action`: a root `action.yml` that forwards its inputs (including the token, explicitly) to `romit-23/AgentGate/action@<tag>`, a README and the license. One implementation stays here.
- Fix the outside-repo install instructions; the defaults of `install-command` and `setup-command` fit only this repo.
- **Done when:** input forwarding is tested. Creating the repo and publishing are owner steps. The action can't be confirmed end to end until the tag exists and a gated PR uses it.

### PR 7 — docs (`docs/m8-final`)
- `docs/architecture.md` (diagram, component responsibilities); ADRs 0010 judge separation, 0011 Langfuse over custom tracing, 0012 modular monolith, 0013 public deployment (D1–D4).
- README rewritten: one-liner, video placeholder, quickstart, "Use in your repo", limitations. Every number comes from `RESULTS.md`, and small samples carry their bounds: A/A 0 of 4 (upper bound 53%), planted 4 of 4 (lower bound 47%, two on 1 of 3 repeats), groundedness κ 0.42 and warn-only. Also stated: cost about $2 per push against PRD 12's ≤ $1, and no claim that the agent is secure.
- Stale text in `.env.example` (Gemma judge), `docs/TODO.md` and `CLAUDE.md`.
- Then PRD 22 line by line with evidence, and the three resume bullets using only `RESULTS.md` numbers, missing ones marked.

### Order
1 → 2 → 3 → 4 → deploy → 5 → TestPyPI → demo PRs → 6 → 7 → video. PRs 3 and 5 depend only on PR 1 and main, so they can move.

## What only the owner can do

| When | Step |
|---|---|
| Now | Decide D1–D8 |
| Before deploy | Fly: account, billing, `flyctl` login (not installed here), create the app; create a deploy token and add it as the GitHub secret `FLY_API_TOKEN`; create the protected `production` environment |
| Before deploy | Neon: run the read-only role SQL on the CI database; set `DATABASE_URL` with `fly secrets set` (never in chat); check the plan's storage and CU-hours |
| Before deploy | Give the Langfuse project id (not a secret) for trace links |
| Before TestPyPI/PyPI | Accounts with 2FA; pending trusted publishers on each site (separate records: package `agentgate-ci`, this repo, the workflow filename, the environment); recheck that the name is free |
| Before Marketplace | 2FA and Developer Agreement; check the action name against existing actions, users and organizations; create `agentgate-action` and publish a release with the Marketplace box |
| Demo PRs | Approve the cost per PR |
| End | Record the video; approve each push, merge, tag and deploy |

## Budget
| Item | Estimate |
|---|---|
| PRs 1–7, all tests | $0 (no model calls; `agents/` unchanged) |
| Two demo PRs | about $4.20 if the Neon baseline is reused; up to about $8.30 |
| Hosting | about $4/month Fly, Neon free plan |
| Optional A/A | about $12.25 |

Whether Neon's cached baseline still matches is not verified. `agents/` and the datasets are unchanged since PR #7's base, and `agentgate.yaml` differs by 3 lines (`groundedness` became warn-only), so it should. A cold baseline costs about $2 more.

## Risks
| Risk | Mitigation |
|---|---|
| A PR touches `agents/` by accident | Check `git diff --stat main -- agents` before each push; expect "nothing to gate" |
| `uv.lock` moves the agent's dependency versions without changing `version_id` | Review the lock diff in PRs 2 and 5; only direct-dependency metadata may change |
| Public page leaks stored content | Allowlisted columns, read-only role, the no-trajectory test |
| The dependency-group change breaks the action's install | Test wheel and editable installs before merging; the action runs from the base, so a break shows up only on the next PR |
| Scope creep | Anything outside this list goes to `docs/TODO.md` |

## Not building
User accounts, a tracing UI, SPA, write actions in the dashboard, Kubernetes, nightly load schedule, more planted regressions, a new judge version, changes under `agents/`.

## Validation for every PR
`make lint`, `make test`, `make test-integration`, the PR's own "done when", a code review, then stop for the owner's OK before any push.
