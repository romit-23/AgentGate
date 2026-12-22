<p align="center">
  <a href="https://agentgate-ci.pages.dev">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/romit-23/AgentGate/main/docs/images/logo-dark.svg">
      <img src="https://raw.githubusercontent.com/romit-23/AgentGate/main/docs/images/logo-light.svg" width="64" height="64" alt="AgentGate logo">
    </picture>
  </a>
</p>

<h1 align="center">AgentGate release gate</h1>

<p align="center"><b>The merge gate you can trust for LLM agents.</b><br>
Blocks a pull request only when your agent got worse by more than your threshold <i>and</i> by more than noise.</p>

<p align="center">
  <a href="https://github.com/marketplace/actions/agentgate-release-gate"><img alt="GitHub Marketplace release" src="https://img.shields.io/github/v/release/romit-23/agentgate-action?style=flat-square&label=marketplace&labelColor=17181b&color=1c6a43&logo=github&logoColor=f1efe9"></a>
  <a href="https://pypi.org/project/agentgate-ci/"><img alt="PyPI" src="https://img.shields.io/pypi/v/agentgate-ci?style=flat-square&label=pypi&labelColor=17181b&color=1c6a43"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-e7e4dc?style=flat-square&labelColor=17181b"></a>
</p>

<p align="center">
  <a href="https://agentgate-ci.pages.dev"><b>Website</b></a> ·
  <a href="https://agentgate-dashboard.pages.dev"><b>Live dashboard</b></a> ·
  <a href="https://github.com/romit-23/AgentGate/blob/main/docs/quickstart-http.md"><b>30-minute guide</b></a> ·
  <a href="https://github.com/romit-23/AgentGate#demo-video"><b>Demo video</b></a> ·
  <a href="https://github.com/romit-23/AgentGate"><b>Source and docs</b></a>
</p>

<p align="center">
  <a href="https://agentgate-ci.pages.dev"><img src="https://raw.githubusercontent.com/romit-23/AgentGate/main/docs/images/website-home.png" width="860" alt="The AgentGate homepage: &quot;Stop shipping worse AI agents.&quot; above a drawing of PR #7, blocked at the merge gate when tool selection fell by 0.19, then passing after the fix"></a>
</p>

---

A GitHub Action that stops a pull request from merging when it makes your LLM agent worse. On every PR that changes the agent, it scores the PR's version and the base's version on your golden dataset (and optionally an adversarial security suite), several repeats each. It compares the two with a paired bootstrap and posts **one updating PR comment** and an **`AgentGate` check**: ❌ block, ⚠️ warn, ✅ pass, or neutral when nothing could be compared.

It blocks only on a statistically significant regression in answer quality, tool use, retrieval, safety, cost or latency, against thresholds you set. It doesn't certify that your agent is safe: it reports pass rates on the suite you give it.

This repository only lists the action on the Marketplace. The implementation, docs and issues are in [romit-23/AgentGate](https://github.com/romit-23/AgentGate).

## What your repository needs

1. **A uv project that lists the gate:** `uv add --dev agentgate-ci`. The action runs `uv sync --frozen`, then `uv run agentgate …`.
2. **An adapter:** a class implementing AgentGate's `AgentAdapter` protocol (`load_version`, `run` → trajectory), importable from your repository's root.
3. **`agentgate.yaml`** at the root: the adapter's import path, the dataset, the judge model, repeats, per-metric thresholds and a per-run budget. See the reference config in the AgentGate repository.
4. **A golden dataset** (JSONL, one case per line: `id`, `input`, `expected_answer`, `expected_tools`, …) and, optionally, a security suite.
5. **Secrets:** your own LLM key (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY` or `GEMINI_API_KEY`, see [Bring your own key](#bring-your-own-key)) and, optionally, `AGENTGATE_DATABASE_URL`, a persistent Postgres that caches baseline runs. Without it each push re-scores the base too, which roughly doubles the cost.

## Usage

```yaml
# .github/workflows/agentgate.yml
name: AgentGate
on:
  pull_request:

permissions:
  contents: read
  pull-requests: write   # the PR comment
  checks: write          # the AgentGate check

concurrency:
  group: agentgate-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  gate:
    runs-on: ubuntu-latest
    timeout-minutes: 60
    services:
      db:   # used when AGENTGATE_DATABASE_URL isn't set
        image: postgres:16
        env:
          POSTGRES_USER: agentgate
          POSTGRES_PASSWORD: agentgate
          POSTGRES_DB: agentgate
        ports: ["5432:5432"]
        options: >-
          --health-cmd "pg_isready -U agentgate -d agentgate"
          --health-interval 5s --health-timeout 3s --health-retries 10
    env:
      DATABASE_URL: ${{ secrets.AGENTGATE_DATABASE_URL || 'postgresql://agentgate:agentgate@localhost:5432/agentgate' }}
      OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
    steps:
      - uses: romit-23/agentgate-action@v0.3.0
        with:
          paths: my_agent/ prompts/   # what counts as "the agent"
```

The action checks out the PR's **base** itself and runs the gate from there, so a PR can't change the config, dataset or thresholds that judge it. Forked PRs are skipped, with a notice, because they don't receive secrets.

## Inputs

| Input | Default | |
|---|---|---|
| `config` | `agentgate.yaml` | Path to the config, read from the base. |
| `paths` | `agents/` | Pathspecs that make up the agent. A PR that doesn't touch them gets a green check at no cost. |
| `repeats` | from the config | Override the repeats. |
| `fail-on-warn` | `false` | Fail the check on WARN too. |
| `no-cache` | `false` | Re-score the baseline in the same job (about twice the cost), so latency and cost rules can block against a fresh baseline. |
| `install-command` | `uv sync --frozen` | Installs agentgate and your agent. |
| `setup-command` | `uv run agentgate migrate` | Prepares the database: the gate's tables, plus your agent's own setup if it needs any (append with `&&`). Empty to skip. |
| `python-version` | `3.12` | |
| `github-token` | `github.token` | Needs `pull-requests: write` and `checks: write`. |
| `require-llm-key` | `true` | From v0.3.0. `true` skips the gate when no OpenAI, Gemini or Anthropic key is set. Set `false` for a config with `judge: none` and an agent that needs no key. |
| `dashboard-url` | empty (off) | From v0.2.0. The AgentGate website's address, to keep each verdict in a per-repository dashboard; needs `permissions: id-token: write`. See [Where to see your results](#where-to-see-your-results). |

Outputs: `skipped`, `agent-changed`, `gate-exit-code` (0 pass or warn, 1 block, 2 no verdict).

## Where to see your results

Every verdict is on the pull request: one updating comment and an `AgentGate` check. From v0.2.0 you can also keep the history, with trend charts per metric, on the AgentGate website. It's optional and free:

1. Install the [AgentGate CI GitHub App](https://github.com/apps/agentgate-ci) on the repository. It asks only for Metadata: read.
2. Sign in with GitHub at [agentgate-ci.pages.dev](https://agentgate-ci.pages.dev) and open the setup page. It shows the exact workflow lines, including the `dashboard-url` value, and ticks each step as it happens.
3. In the workflow, add `id-token: write` to the job's `permissions` and `dashboard-url` to the action's inputs.

What's uploaded: the verdict, each metric's comparison, per-case scores, latency and cost, commit SHAs, version ids, dataset hash and judge version. Never your prompts, your agent's answers or any key. The upload is signed by GitHub (an OIDC token for your repository), so nobody else can send results for it. A failed upload adds one line to the PR comment and never changes the verdict. Only people who can access the repository on GitHub see its results, and uninstalling the App deletes them.

## Bring your own key

The action has no hosted service behind it. It runs in your job, and every model call goes from your runner straight to your provider, on your key and your bill. It never asks for, stores or forwards a key, and nothing is sent to the AgentGate project.

- **Where the key goes:** a repository secret, passed to the job in `env:`. Never in `agentgate.yaml` or a commit.
- **Which keys work:** `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`. The provider prefix of each model in your config (`openai/…`, `anthropic/…`, `gemini/…`) picks the key. With none of them set, the action skips with a notice and costs nothing.
- **Another provider:** set `judge.model` in `agentgate.yaml` to that provider's model (it must differ from your agent's model) and put its key in `env:` instead of `OPENAI_API_KEY`, e.g. `ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}`.
- **Who can spend it:** only PRs from branches in your repository; forked PRs get no secrets and are skipped. The candidate's code runs with your key.
- **Trust your own setup first:** the published false-block and catch rates were measured with the AgentGate repository's agent and an `openai/gpt-5.2` judge. Run `agentgate aa-test` and `agentgate planted-test` on your own agent and judge before you rely on blocks.

## Cost

You pay your model provider for the agent and judge calls on PRs that change the agent: about *cases × repeats × (agent call + judge call)* per version scored, twice that when the baseline isn't cached. For scale, the reference setup (50 cases, 3 repeats, a `gpt-5.4-mini` agent and a `gpt-5.2` judge) costs about $2 per push with a cached baseline and $4 without. The run stops before it starts if the estimate exceeds `budget.max_usd_per_gate_run` in `agentgate.yaml`, and stops when it reaches it. Set a spending limit at your provider too. PRs that don't touch the agent cost nothing.

## License

MIT
