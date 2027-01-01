<p align="center">
  <a href="https://agentgate-ci.pages.dev">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="docs/images/logo-dark.svg">
      <img src="docs/images/logo-light.svg" width="64" height="64" alt="AgentGate logo">
    </picture>
  </a>
</p>

<h1 align="center">AgentGate</h1>

<p align="center"><b>The merge gate you can trust for LLM agents.</b><br>
Blocks a pull request only when your agent got worse by more than your threshold <i>and</i> by more than noise.</p>

<p align="center">
  <a href="https://pypi.org/project/agentgate-ci/"><img alt="PyPI" src="https://img.shields.io/pypi/v/agentgate-ci?style=flat-square&label=pypi&labelColor=17181b&color=1c6a43"></a>
  <a href="https://github.com/marketplace/actions/agentgate-release-gate"><img alt="GitHub Marketplace" src="https://img.shields.io/github/v/release/romit-23/agentgate-action?style=flat-square&label=marketplace&labelColor=17181b&color=1c6a43&logo=github&logoColor=f1efe9"></a>
  <a href="https://github.com/romit-23/AgentGate/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/romit-23/AgentGate/ci.yml?branch=main&style=flat-square&label=ci&labelColor=17181b"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-e7e4dc?style=flat-square&labelColor=17181b"></a>
</p>

<p align="center">
  <a href="https://agentgate-ci.pages.dev"><b>Website</b></a> ·
  <a href="https://agentgate-dashboard.pages.dev"><b>Live dashboard</b></a> ·
  <a href="docs/quickstart-http.md"><b>30-minute guide</b></a> ·
  <a href="#demo-video"><b>Demo video</b></a> ·
  <a href="#help-wanted-testers-and-co-maintainers"><b>Help wanted</b></a>
</p>

<p align="center">
  <a href="https://agentgate-ci.pages.dev"><img src="docs/images/website-home.png" width="860" alt="The AgentGate homepage: &quot;Stop shipping worse AI agents.&quot; above a drawing of PR #7, blocked at the merge gate when tool selection fell by 0.19, then passing after the fix"></a>
</p>

---

AgentGate scores your agent's current version and the PR's version on the same cases, several times each, and blocks the merge only when quality, safety, cost or latency got worse by more than your threshold *and* by more than noise.
It talks to any agent over HTTP, runs without an LLM judge or an API key if you want ($0), and measures its own false-block and catch rates.
Use Langfuse, LangSmith or DeepEval for tracing and metrics; use AgentGate to decide whether the PR merges.

What a blocked pull request sees (a real comparison, replayed by `agentgate demo top-k-1`: retrieval was cut from five chunks to one):

```
❌ AgentGate: BLOCKED   candidate 291330e vs baseline 31bd294   (50 cases × 3 runs, + 25 security cases)

| Metric                  | Baseline | Candidate | Δ        | 95% CI         | Verdict |
|-------------------------|----------|-----------|----------|----------------|---------|
| answer_correctness      | 0.93     | 0.86      | −0.07    | [−0.14, −0.01] | BLOCK   |
| retrieval_recall_at_5   | 0.97     | 0.78      | −0.19    | [−0.28, −0.11] | BLOCK   |
| latency_p95 (s)         | 8.0      | 12.2      | +52%     | [+16%, +67%]   | warn    |
| tool_selection_accuracy | 0.99     | 0.96      | −0.03    | [−0.07, −0.01] | pass    |
| security (critical)     | 20/20    | 20/20     | 0 failed | —              | pass    |

Smallest drop this run would catch 80% of the time (normal approximation from each 95% CI):
- answer_correctness: a drop of 0.09 or more would block
- retrieval_recall_at_5: a drop of 0.12 or more would block

Regressed cases (pass → fail): gold-024, gold-028, gold-029, gold-038, gold-048
```

(Rows trimmed. The full comment also lists groundedness, cost and the security pass rate, the traces of each regressed case, and the run ids, dataset hash and judge fingerprint behind the verdict.)

This repository's own system under test is a small LangGraph research assistant over a synthetic "Northwind Cloud" knowledge base. The gate is the product.

### Demo video

Two minutes, with voiceover.

https://github.com/user-attachments/assets/51938f49-db1a-4804-ae3a-c64eb83273b0

```
                  pull request changes agents/
                              │
        ┌─────────────────────▼─────────────────────┐
        │  GitHub Action (runs from the PR's BASE)  │
        └─────────────────────┬─────────────────────┘
          baseline (cached)   │   candidate (git worktree, own process)
                ┌─────────────┴─────────────┐
                ▼                           ▼
       50 golden cases × K        +  25 security cases × K
       scored by deterministic checks + a pinned LLM judge (DeepEval)
                └─────────────┬─────────────┘
                              ▼
         paired bootstrap per metric (10,000 resamples, seeded)
         BLOCK = worse than threshold AND 95% CI excludes 0
         BLOCK = any critical security case fails
                              ▼
     one PR comment + AgentGate check (success / failure / neutral)
     every decision stored in Postgres: version_id, dataset hash, judge fingerprint, git SHA
```

## Try it in one minute (no API key, no database)

```bash
uvx --from agentgate-ci agentgate demo      # or, in a clone: uv run agentgate demo
```

`agentgate demo` replays five comparisons of real recorded runs through the gate's code and prints the PR comment for each: an unchanged agent (✅ pass), the same agent against a baseline from another day (⚠️ warn, [ADR 0010](docs/decisions/0010-time-dependent-metrics.md)), and three planted regressions (❌ block: one-chunk retrieval, a cheaper model, emails without approval). The runs ship inside the package (scores, latency and cost per case-run, no answers), so nothing is scored and no model is called. `--list` names the scenarios, `--format json` gives the full reports. CI checks that the installed wheel reproduces all five verdicts with an empty environment.

## Gate your own agent in 30 minutes

No LLM, no API key, any language: [docs/quickstart-http.md](docs/quickstart-http.md) walks through it with the rule-based example agent in [examples/http-agent](examples/http-agent).

```bash
agentgate init --agent-command "python agent.py --port {port}"   # config, 5 golden + 3 security sample cases, workflow
agentgate run --version HEAD                                     # score it (needs a Postgres; see the guide)
agentgate run --baseline HEAD~1 --candidate HEAD                 # the gate, locally
agentgate doctor                                                 # CODEOWNERS, required check, workflow safety, pinned judge
```

- **Any agent behind HTTP** ([docs/http-adapter.md](docs/http-adapter.md)): `POST /run` gets `{input, case_id, session_id, run_id, ...}` and returns `{final_answer, tool_calls[], retrieved_doc_ids[], tokens, cost_usd?, error?}`. With `agent.http.command`, AgentGate starts the agent from each version's checkout, so the baseline and the candidate are both real. Timeouts and 5xx are infra errors (no verdict), never a quality failure. The version id is computed by AgentGate from `/version`, the config and a hash of `code_paths`.
- **No judge** ([examples/configs/deterministic.yaml](examples/configs/deterministic.yaml)): `judge: none` gates on tool selection, retrieval recall, refusals, the security checks, latency and cost. No judge client is built, answer correctness and groundedness are skipped (not scored 0), and runs are cached under their own fingerprint.
- **$0, fail-closed:** `budget.max_usd_per_gate_run: 0` refuses a config that could call a paid judge, and stops a run as soon as anything reports spend.
- **Your dataset:** `agentgate dataset validate evals/golden.jsonl` gives line-numbered errors.
- **How much can it catch?** `agentgate power --cases 50 --repeats 3 --effect 0.05` (from stored variance, $0), and every PR comment states the smallest drop that run would catch.

Needs `agentgate-ci` 0.3.0 and action input `require-llm-key: "false"` (the generated workflow sets it).

## Help wanted: testers and co-maintainers

AgentGate has one maintainer so far, and nobody outside this repository has gated their own agent with it yet. Two kinds of help would make the biggest difference.

### Test it on your own agent (about 30 minutes, $0)

The goal of v0.3.0 is that someone who has never seen AgentGate can gate their own agent in 30 minutes or less. We need **3 volunteers** to check whether that's true: see the pinned [call for testers (issue #47)](https://github.com/romit-23/AgentGate/issues/47), and ask questions there.

- **You need:** an agent or chatbot you can run on your machine, in any language, that can answer over HTTP (or that you can wrap in a small HTTP server), plus Python 3.12, [uv](https://docs.astral.sh/uv/), git and Docker (or any Postgres 16). No API key and no LLM judge: the guide uses judge-free mode, so it costs nothing.
- **What you do:** follow [docs/quickstart-http.md](docs/quickstart-http.md) from the start. Time yourself until a pull request that breaks your agent gets a blocking `AgentGate` check.
- **What you send back:** open a [tester report](https://github.com/romit-23/AgentGate/issues/new?template=tester-report.yml) with your time, where you got stuck, and whether the [HTTP contract](docs/http-adapter.md) fit your agent. Getting stuck is a useful result too: it tells us what to fix. Please don't paste keys, private prompts or customer data.

Every report is credited in the [results](docs/benchmarks/RESULTS.md) (with your GitHub handle, or anonymously if you prefer), and the problems you hit get fixed first.

### Help maintain it (co-maintainers and code owners)

We're looking for people who want to own a part of AgentGate over time. Areas where help is most useful:

- **Statistics:** the paired bootstrap, power and the A/A and planted-regression tests (`agentgate/stats/`, `agentgate/validation/`).
- **Adapters and integrations:** the HTTP adapter, a TypeScript client, GitLab CI (`agentgate/adapters/`, `action/`).
- **Judges and evaluation:** a second provider, a better groundedness judge, labeling (`agentgate/scorers/`, `evals/`).
- **Docs and onboarding:** the 30-minute guide, examples, error messages.
- **The website:** sign-in, uploads and dashboards (`web/`, FastAPI + Jinja + HTMX).

How it works: start with an issue or a small pull request (see [docs/TODO.md](docs/TODO.md) for open items). After a few merged pull requests in one area, you can be added to [CODEOWNERS](.github/CODEOWNERS) for that area, so pull requests there need your review. If you'd like to help, open a [help-maintain issue](https://github.com/romit-23/AgentGate/issues/new?template=help-maintain.yml) and say which area interests you.

Before a pull request: `make lint` (ruff + mypy strict) and `make test` must pass. Unit tests make no real LLM or network calls (use fakes). Use conventional commits (`feat:`, `fix:`, `docs:`, ...).

## How is this different?

Checked against each project's current docs on 2026-12-13. "Not found" means we found nothing in their docs, not that it can't be built on top.

| | AgentGate | [Promptfoo](https://www.promptfoo.dev/) | [DeepEval](https://deepeval.com/) | [LangSmith](https://docs.langchain.com/langsmith/) |
|---|---|---|---|---|
| Runs in CI on a PR | GitHub Action: one updating comment + a required check | [GitHub Action](https://www.promptfoo.dev/docs/integrations/github-action): before/after eval of changed prompts, a PR comment linking the web viewer | [pytest](https://deepeval.com/docs/evaluation-unit-testing-in-ci-cd) (`deepeval test run`, `assert_test`) in your workflow | [pytest plugin](https://docs.langchain.com/langsmith/pytest) in your workflow; [CI/CD example](https://docs.langchain.com/langsmith/cicd-pipeline-example) |
| Fails on | a significant paired regression against the baseline version | assertions on outputs | a test case below a metric threshold | binary assertions in tests |
| Baseline vs candidate | both scored on the same cases, K repeats, paired bootstrap per metric | before/after outputs side by side | not found | [compare experiments](https://docs.langchain.com/langsmith/compare-experiment-results) against a baseline experiment, regressions highlighted in the UI |
| Statistical test on the regression | 95% paired bootstrap CI + threshold, seeded | not found | not found | not found |
| Repeats | K per case, paired | [`repeat`](https://www.promptfoo.dev/docs/configuration/reference) per test case | not found | not found |
| Measures its own false blocks / catches | yes: A/A and planted regressions ([RESULTS.md](docs/benchmarks/RESULTS.md)) | not found | not found | not found |
| Security / red teaming | 25-case adversarial suite, critical cases block | [red-team plugins and strategies](https://www.promptfoo.dev/docs/red-team/plugins/) (much broader) | [DeepTeam](https://github.com/confident-ai/deepteam), a separate project (much broader) | not found |
| Tracing, dashboards, metric library | no: use those tools | web viewer | metric library, [Confident AI](https://www.confident-ai.com/) | full tracing and evaluation platform |

The other tools are far broader. AgentGate does one thing: the merge decision, with its error rates measured and published.

## Results

All from [docs/benchmarks/RESULTS.md](docs/benchmarks/RESULTS.md). Each number links to a run report with its run ids. Small samples are shown with their 95% bounds, because "0 of 10" is not "0%".

| What was measured | Result |
|---|---|
| **False blocks:** an unchanged agent gated against itself (A/A) | **0 of 10** trials blocked (upper bound 26%). Replaying all 110 pairs of those runs across two days found 5 blocks from **latency and cost drift**; since [ADR 0010](docs/decisions/0010-time-dependent-metrics.md), 0 ([§8](docs/benchmarks/RESULTS.md#8-aa-test-milestone-7)) |
| **Catches:** deliberately broken versions, predictions committed before the runs | **5 of 5** blocked, all as predicted (lower bound 55%). Two of them rested on 1 of 3 repeats ([§9](docs/benchmarks/RESULTS.md#9-planted-regressions-milestone-7)) |
| **Judge vs a human** (35 blind labels, Cohen's κ, target 0.6) | answer_correctness **0.81** ✅. groundedness **0.42** ❌, so groundedness only warns and never blocks ([§7](docs/benchmarks/RESULTS.md#7-judge-validation-milestone-7), [ADR 0009](docs/decisions/0009-groundedness-judge.md)) |
| **Head-to-head: four gates on the same stored runs** ($0 replay of the 11 A/A runs, drops injected) | The threshold alone had the same false blocks as the current policy (0 of 5 disjoint pairs, bound ≤ 45%) and caught **more** drops: 95–98% vs 66–72% at −0.08. On this data the 95% CI cost catches and prevented no false block. "Block on any drop" blocked 95 of 110 A/A pairs. The policy is unchanged for now; noisier setups, where the CI should matter, aren't measured yet ([§11](docs/benchmarks/RESULTS.md#11-head-to-head-four-gates-on-the-same-stored-runs-v030)) |
| **Power** (50 cases × 3) | Smallest drop blocked 80% of the time: about 0.06; a drop of exactly 0.05 is caught 35–48% of the time ([§12](docs/benchmarks/RESULTS.md#12-power-how-big-a-drop-can-the-gate-catch-v030)) |
| **Real PRs** | [PR #7](https://github.com/romit-23/AgentGate/pull/7): a weakened prompt was ❌ blocked (tool_selection_accuracy −0.19, CI [−0.31, −0.09]), and the fix turned the same comment ✅ green. [PR #21](https://github.com/romit-23/AgentGate/pull/21): a comment-only change ✅ passed |
| **Gate time and cost** (cached baseline) | 7–8 minutes, **about $2 per push** that changes the agent. The PRD target was $1 per run, so that target was missed. $0 for PRs that don't touch the agent |
| **Session isolation** (50 concurrent sessions, real model) | 0 leaks, 0 errors ([§6](docs/benchmarks/RESULTS.md#6-load-and-isolation-milestone-7)) |
| Unit-test coverage of stats, gate and scorers | 97% |

The full PRD scorecard is in [RESULTS.md](docs/benchmarks/RESULTS.md#against-the-prds-success-criteria-section-15).

## Quickstart (local)

```bash
cp .env.example .env   # fill in keys in .env only (never in .env.example or a chat)
make install
make up                # Postgres 16 + pgvector and the API, both health-checked
make ingest            # embed the synthetic KB (needs the embedding model's key)
curl localhost:8000/health
make test              # unit tests: no network (a socket guard enforces it), no DB
make test-integration  # needs `make up`; uses a separate agentgate_test database
```

The compose Postgres publishes on host port **5433**, so it doesn't clash with a local Postgres (override with `AGENTGATE_DB_PORT`). Local tools default to `DATABASE_URL=postgresql://agentgate:agentgate@localhost:5433/agentgate`.

Models are configured in `.env` and `agentgate.yaml`, through LiteLLM:

| Role | Model used for every published number | Key |
|---|---|---|
| Agent (`AGENT_MODEL`) | `openai/gpt-5.4-mini` | `OPENAI_API_KEY` |
| Judge (`agentgate.yaml`, pinned, temperature 0, prompts `judge-v1`) | `openai/gpt-5.2` | `OPENAI_API_KEY` |
| Embeddings (`EMBEDDING_MODEL`, 768 dims) | `openai/text-embedding-3-small` | `OPENAI_API_KEY` |

Another provider is a config change (`gemini/…`, `anthropic/…`; the key is chosen from the model's prefix), but a different judge gives a different judge fingerprint. Stored baselines then no longer match and are re-scored, and the judge validation above doesn't carry over. The embedding dimension is fixed by `vector(768)` in `migrations/0001_kb.sql`.

## Commands

| Command | What it does | Cost |
|---|---|---|
| `agentgate run --version HEAD` | score one version on the golden set (`--suite security` for the security suite) | ~$1.71 per 50 × 3 |
| `agentgate run --baseline main --candidate my-branch` | the gate: score both (baseline cached when stored), compare, print the report, exit 0 pass / 1 block / 2 no verdict | ~$2 cached |
| `agentgate demo` | the gate's verdicts on five bundled real comparisons, no key and no database | $0 |
| `agentgate compare --baseline-run <uuid> --candidate-run <uuid>` | replay the gate on two stored runs | $0 |
| `agentgate report --run <uuid>` | print a stored decision as the PR comment (`--format json`) | $0 |
| `agentgate aa-test --version main --trials N` | false-block rate: gate a version against itself N times | ~$2 per trial |
| `agentgate planted-test --manifest evals/planted/v1.yaml` | catch rate: gate pre-registered broken versions | ~$2 per variant |
| `agentgate judge-sample` / `judge-label` / `judge-validate` | judge vs human agreement on stored answers (the labels must come from a person) | $0 |
| `agentgate load --sessions 50 --concurrency 25` | session isolation under load, against a running app | ~$0.25 |
| `agentgate migrate` | create the gate's own tables in any Postgres | $0 |
| `agentgate init` | scaffold a judge-free gate for an HTTP agent | $0 |
| `agentgate dataset validate FILE` | check a JSONL dataset, with line numbers | $0 |
| `agentgate doctor` | check CODEOWNERS, the required check, workflow safety, the judge pin | $0 |
| `agentgate power --effect E` | power and smallest detectable drop for a dataset size | $0 |
| `agentgate edge-test` | replay stored A/A runs through four gates | $0 |
| `agentgate inspect-compare A.eval B.eval` | compare two [Inspect](https://inspect.aisi.org.uk) logs sample by sample ([guide](docs/inspect.md)) | $0 |

Commands that spend estimate first, ask before spending (or take `--yes`), and stop at `budget.max_usd_per_gate_run` per version scored. A run that hits the cap is `budget_exceeded` and can't become a baseline.

**How the gate decides** ([ADR 0004](docs/decisions/0004-gate-statistics-and-isolation.md)). Each version runs in its own worker process from a git worktree. A metric **blocks** only if it is worse than its threshold in `agentgate.yaml` *and* its 95% CI excludes 0. If it crosses the threshold but the CI includes 0, it **warns** and the gate still passes. Quality metrics use −0.05; latency p95 and cost per success use +25% and +20%, and block only when both runs finished within 12 h of each other, because latency and token use drift between days. Against an older cached baseline they warn ([ADR 0010](docs/decisions/0010-time-dependent-metrics.md)); the action's `no-cache: true` re-scores the baseline in the same job (about twice the cost) when you want those rules to be able to block. An infra-error or judge-error rate above 5% on either side gives **no verdict**, so provider noise is neutral. Agent failures (step or token limit) above 5% on the candidate block. A critical security case that fails in any repeat blocks ([ADR 0005](docs/decisions/0005-security-suite.md)).

## Use AgentGate in your repo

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
      - uses: romit-23/agentgate-action@v0   # the Marketplace listing; same as romit-23/AgentGate/action@v0.4.0
        with:
          paths: agents/           # your agent's code and prompts (space-separated pathspecs)
          config: agentgate.yaml   # optional; also: repeats, fail-on-warn, no-cache, install-command, setup-command
```

In this repository the workflow uses the local copy (`uses: ./action`) after checking out the base.

**Secrets** (Settings → Secrets and variables → Actions):

| Name | Required | What for |
|---|---|---|
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` or `GEMINI_API_KEY` | yes, one or more | your agent's model and the judge, on your account (see [Bring your own key](#bring-your-own-key)) |
| `AGENTGATE_DATABASE_URL` | no | a persistent Postgres (e.g. Neon; the gate's tables need no extension, this repo's agent needs pgvector). Baselines are cached there, so a push costs ~$2 instead of ~$4 |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | no | traces of every gate run |

**Things to know:**
- **The gate runs from the PR's base.** Its config, datasets, thresholds, scorers and even the action come from the base commit, so a PR can't loosen the gate that judges it. One exception: GitHub runs the *workflow file* from the PR itself, so protect `.github/` with CODEOWNERS and required reviews.
- **Forked PRs are skipped** (job summary + notice, no comment): GitHub gives them no secrets and a read-only token. `pull_request_target` would run untrusted code with your secrets.
- **The candidate's code runs in CI with your LLM key.** Only PRs from branches in your repository are gated.
- **Don't add a `paths:` filter to the workflow.** Once a fix commit reverts the agent change, that filter stops the workflow, and the PR's new head never gets a check. The action's `paths` input does the filtering instead.
- **Installing outside this repository:** make your project a uv project and add the gate as a dev dependency. The package is `agentgate-ci` on PyPI ([agentgate-ci on PyPI](https://pypi.org/project/agentgate-ci/)): `uv add --dev agentgate-ci` (or `pip install agentgate-ci`). The import name and the command stay `agentgate`. `setup-command` defaults to `uv run agentgate migrate`, which creates the gate's tables; append your agent's own setup with `&&`. The action is listed on the GitHub Marketplace as [AgentGate release gate](https://github.com/marketplace/actions/agentgate-release-gate) (`romit-23/agentgate-action`, a thin wrapper that forwards every input to `action/` here: [docs/marketplace.md](docs/marketplace.md)).
- **Dependencies come from the base.** A PR that adds a package to the agent gets no verdict until the dependency is on the base branch.
- Make **AgentGate** a required check under Settings → Branches to enforce the gate. A neutral check doesn't block merging.
- Design: [ADR 0007](docs/decisions/0007-ci-integration.md).

### Bring your own key

AgentGate has no hosted scoring service and never asks for, stores or forwards an API key. The gate runs inside **your** CI job, and every model call goes from that job straight to your provider, on your account and your bill. Nobody else's key is involved, and nothing is sent to this project.

- **Where the key goes:** a GitHub Actions secret in your repository, passed to the job as an environment variable. Never in `agentgate.yaml`, a dataset, a commit or a PR comment. The settings hold it as a secret value, so it isn't logged.
- **Which keys work:** `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` and `GEMINI_API_KEY`. Calls go through LiteLLM, and the provider prefix of each model in your config (`openai/…`, `anthropic/…`, `gemini/…`) picks the key. Without any of the three, the action skips with a notice and costs nothing.
- **What it pays for:** your agent's calls (your adapter decides which model and key it uses) and the judge's calls (`judge.model` in `agentgate.yaml`, which must be a different model from your agent's). Embeddings only if your agent uses them.
- **Using a provider other than OpenAI:** set `judge.model` to one of its models, keep `temperature: 0`, and pass that provider's key in the workflow's `env:` instead of `OPENAI_API_KEY`:
  ```yaml
      env:
        ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
  ```
  Changing the judge changes the judge fingerprint, so earlier cached baselines no longer match and the next gate run re-scores the base.
- **Free and local options:** `judge: none` needs no key at all ([Gate your own agent](#gate-your-own-agent-in-30-minutes)). A local judge through Ollama is opt-in and reports its own κ ([docs/local-judge.md](docs/local-judge.md)). The pinned `openai/gpt-5.2` judge is unchanged.
- **What it costs:** about *cases × repeats × (agent call + judge call)* per version scored, and twice that when the baseline isn't cached. This repository's setup (50 cases, K=3, `gpt-5.4-mini` agent, `gpt-5.2` judge at about $0.013 per case-run) costs about $2 per push with a cached baseline and about $4 without one. `budget.max_usd_per_gate_run` in `agentgate.yaml` is a hard cap per version: a run whose estimate exceeds it doesn't start, and a run that reaches it stops and can't become a baseline. Set a spending limit at your provider too.
- **Who can spend it:** only PRs from branches in your repository. Forked PRs get no secrets and are skipped. The candidate's code runs with your key, so gate only code you'd run anyway.
- **What our results do and don't cover:** the A/A, planted-regression and judge-agreement numbers above were measured with this repository's agent, dataset and `openai/gpt-5.2` judge. With your agent and another judge they're a starting point, not a guarantee. Before you trust blocks, run `agentgate aa-test` (identical versions, expected to pass) and `agentgate planted-test` (versions you broke on purpose, expected to block) on your own setup. Both run on your key.

## Dashboard and read API

The app serves server-rendered pages (Jinja2 + HTMX) over the stored results: version history with trends (`/`), and run detail with case results (`/runs/{run_id}`). The JSON read API is `/api/versions`, `/api/runs/{run_id}` and `/api/decisions/{decision_id}`. `POST /api/runs` starts a scored run behind `AGENTGATE_ADMIN_KEY`.

With `AGENTGATE_SERVE_AGENT=false` the app is dashboard-only: no agent, no LLM keys, no migrations, and a read-only database role. It has no field that accepts a visitor's key, and nothing a visitor does can start a paid model call. **It's live as a static snapshot at [agentgate-dashboard.pages.dev](https://agentgate-dashboard.pages.dev)** on Cloudflare Pages ($0): `make site` exports the same pages and read API as files ([docs/deploy.md](docs/deploy.md#free-alternative-a-static-snapshot)). The read API there is `api/versions.json`, `api/runs/<id>.json` and `api/decisions/<id>.json`. The snapshot was exported from the local database, so it has the A/A and planted-regression runs but not the CI runs of PR #7 and PR #21. The live server mode is prepared for one Fly.io machine reading the CI database (about $4/month) and isn't deployed: [docs/deploy.md](docs/deploy.md).

## The reference agent

A LangGraph agent with three tools (`search_kb` over pgvector + full-text search, `calculator`, `send_email`), a human approval step before any email, a code-level send guard ([ADR 0006](docs/decisions/0006-send-guard.md)), step, time and token budgets, a Postgres checkpointer and Langfuse tracing. It runs only in full mode, with `AGENTGATE_API_KEY` set in `.env` (sent as `X-API-Key`):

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

Every run returns a `trajectory` (answer, tool calls, retrieved doc ids, tokens, cost, latency, `trace_id`) and is stamped with a `version_id`: a hash of the prompt files, the agent's code, the model, and the tool and retrieval config. Runs stop with a typed error (`step_limit`, `timeout`, `token_budget`, `llm_error`), never a crash.

## Status and limits

**Current release:** [`agentgate-ci` 0.4.0 on PyPI](https://pypi.org/project/agentgate-ci/). The [GitHub Marketplace action](https://github.com/marketplace/actions/agentgate-release-gate) has its own releases. The dashboard at [agentgate-dashboard.pages.dev](https://agentgate-dashboard.pages.dev) is a snapshot exported on 2026-12-05. Sign in at [agentgate-ci.pages.dev](https://agentgate-ci.pages.dev) to see dashboards for your own repositories ([how](marketplace/agentgate-action/README.md#where-to-see-your-results)).

**Deployed:** the dashboard, as a static snapshot on Cloudflare Pages ([agentgate-dashboard.pages.dev](https://agentgate-dashboard.pages.dev)), the action on the GitHub Marketplace ([AgentGate release gate](https://github.com/marketplace/actions/agentgate-release-gate)), and the package `agentgate-ci` 0.4.0 on PyPI ([agentgate-ci on PyPI](https://pypi.org/project/agentgate-ci/)), released by `release.yml` through TestPyPI with trusted publishing (0.1.0 on 2026-12-05; 0.2.0 adds the optional `dashboard-url` upload; 0.3.0 the HTTP adapter, `judge: none`, `init`, `doctor`, `power` and `edge-test`; 0.4.0 `inspect-compare`; 0.3.1 was tagged but never published). The website, with GitHub sign-in and per-repository dashboards, is at [agentgate-ci.pages.dev](https://agentgate-ci.pages.dev).

**Not done yet:** optionally, the Fly.io deployment (a live, self-updating dashboard). It's an owner step.

**No new paid runs here** since 2026-12-03: a PR to *this* repository that changes `agents/` ends without a verdict (neutral). Your repository's gate runs on your key, or on none.

**What the numbers don't show:**
- **Small samples.** 10 A/A trials and 5 planted regressions meet the PRD's targets by count, but the 95% bounds are wide (26% and 55%). The planted regressions were written by the gate's author.
- **Latency and cost drift between days.** A baseline cached on a faster day blocked unchanged agents in 5 of 110 replayed pairs. Since ADR 0010 those rules only warn against a baseline more than 12 h old, so in CI a pure latency or cost regression usually warns rather than blocks. Quality metrics didn't drift.
- **Groundedness isn't validated** (κ 0.42). It only warns. The judge doesn't see calculator results.
- **The judge and the agent come from the same vendor.** Self-preference was never measured.
- **One agent, 50 synthetic golden cases, 25 security cases, K=3.** Category CIs are wide. K=3 can't separate a 1-in-3 failure rate from a 2-in-3 one.
- **Cost:** about $2 per gated push, against the PRD's $1.
- **Not a security claim.** AgentGate reports pass rates on a documented suite. It doesn't make the agent secure.
- Open items: [docs/TODO.md](docs/TODO.md).

## Documentation

- [docs/PRD.md](docs/PRD.md): requirements and success criteria
- [docs/benchmarks/RESULTS.md](docs/benchmarks/RESULTS.md): every measured result, with run reports and raw data
- [docs/quickstart-http.md](docs/quickstart-http.md), [docs/http-adapter.md](docs/http-adapter.md), [docs/doctor.md](docs/doctor.md): gate your own agent over HTTP
- [docs/decisions/](docs/decisions/): ADRs 0001–0010 (judge, model stack, gate statistics, security suite, send guard, CI integration, trust layer, groundedness, latency and cost against an old baseline)
- [docs/deploy.md](docs/deploy.md), [docs/marketplace.md](docs/marketplace.md): deployment and publishing steps

License: [MIT](LICENSE).
