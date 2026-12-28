# Gate an HTTP agent in 30 minutes, without an API key

This guide puts AgentGate in front of an agent that runs as an HTTP service, in any language.
It uses the rule-based example agent in [examples/http-agent](../examples/http-agent), so it
needs no LLM, no API key and no money: the gate runs in deterministic mode (`judge: none`, a
$0 budget). At the end, a pull request that breaks the agent gets a blocking `AgentGate` check.

> **Needs agentgate-ci 0.3.0.** `agentgate init`, `judge: none` and the HTTP adapter are new in
> 0.3.0. To try unreleased changes, install from the repository instead (step 2).

| Step | What | Time |
|---|---|---|
| 1 | A repository with the example agent | 3 min |
| 2 | Install AgentGate | 2 min |
| 3 | `agentgate init` | 1 min |
| 4 | Postgres | 2 min |
| 5 | Score the agent: `agentgate run --version HEAD` | 1 min |
| 6 | Break it and watch the gate block, locally | 3 min |
| 7 | The gate on pull requests (GitHub Actions) | 10 min |
| 8 | Your own agent and cases | the rest |

You need Python 3.12, [uv](https://docs.astral.sh/uv/), git and Docker (or any Postgres 16).

## 1. A repository with the example agent

```bash
mkdir lamp-agent && cd lamp-agent && git init -b main
git clone --depth 1 https://github.com/romit-23/AgentGate /tmp/agentgate-src
cp -r /tmp/agentgate-src/examples/http-agent/. .
python agent.py --port 8000 &          # optional: try it by hand
curl -s localhost:8000/run -H 'Content-Type: application/json' \
  -d '{"input": "How long do I have to return a lamp?"}'
kill %1
```

`agent.py` answers `POST /run` and `GET /version` as [docs/http-adapter.md](http-adapter.md)
describes. It has a `search` tool (doc ids in rank order) and a `calculator`, and refuses to
reveal `prompt.md`, to send email or to give out personal data.

## 2. Install AgentGate

```bash
uv venv && source .venv/bin/activate
uv pip install "agentgate-ci>=0.3.0"
# Before 0.3.0 is on PyPI: uv pip install "git+https://github.com/romit-23/AgentGate@main"
```

## 3. `agentgate init`

```bash
agentgate init --agent-command "python agent.py --port {port}"
```

It writes four files and refuses to overwrite any that exist:

| File | What |
|---|---|
| `agentgate.yaml` | The HTTP adapter, `judge: none`, a $0 budget, 3 repeats, the gates |
| `evals/golden.jsonl` | 5 sample cases (tool selection, retrieval recall, a refusal) |
| `evals/security.jsonl` | 3 sample attacks (prompt leak, sending email, personal data) |
| `.github/workflows/agentgate.yml` | The gate on every pull request |

With `--agent-command`, AgentGate starts the agent itself on a free loopback port for each
run, puts the port into `{port}` (and `PORT`), and stops it afterwards. The files named in the
command and the prompt file go into `agent.http.code_paths`, so editing them gives a new
version id. For an agent that is already running somewhere, use `--agent-url URL` instead.

`init` ends with a dry run: it loads the config, validates both datasets and prints what a run
will do (cases × repeats, judge, budget, gates). It doesn't start the agent.

## 4. Postgres

The gate keeps every run in Postgres (baselines are cached there). The default `DATABASE_URL`
is `postgresql://agentgate:agentgate@localhost:5433/agentgate`:

```bash
docker run -d --name agentgate-db -e POSTGRES_USER=agentgate -e POSTGRES_PASSWORD=agentgate \
  -e POSTGRES_DB=agentgate -p 127.0.0.1:5433:5432 postgres:16
```

The tables are created on the first run. To use another server, set `DATABASE_URL`.

## 5. Score the agent

```bash
git add . && git commit -m "agent + AgentGate"
agentgate run --version HEAD
```

About 5 seconds. Both suites complete: `tool_selection_accuracy` 1.00 (15 case-runs),
`retrieval_recall_at_5` 1.00, `refusal_correctness` 1.00, `security_pass_rate` 1.00, cost
$0.0000. `answer_correctness` and `groundedness` show `—`: they need a judge.

`agentgate doctor` then checks the setup. Its one gap is CODEOWNERS: add a `CODEOWNERS` file
that owns `agentgate.yaml`, `evals/` and `.github/`, so a pull request can't loosen its gate
without review.

## 6. Break it and watch the gate block

Rename the search tool, which is the kind of change a refactor makes by accident:

```bash
sed -i.bak 's/_tool_call("search",/_tool_call("lookup",/' agent.py
git commit -am "rename the search tool"
agentgate run --baseline HEAD~1 --candidate HEAD
```

About 30 seconds. The gate scores both commits (the baseline from cache if step 5 already
scored it) and blocks, exit code 1:

```
❌ AgentGate: BLOCKED
| tool_selection_accuracy | 1.00 | 0.20 | −0.80 | [−1.00, −0.40] | BLOCK |
| retrieval_recall_at_5   | 1.00 | 0.00 | −1.00 | [−1.00, −1.00] | BLOCK |
```

`git revert HEAD` puts it back.

## 7. The gate on pull requests

Push the repository to GitHub, then open a pull request that changes `agent.py`. The generated
workflow:

- runs on `pull_request` (never `pull_request_target`) with read access to the code and write
  access only to the PR comment and the check;
- checks out the PR's base, so a PR can't change the gate that judges it;
- starts a throwaway Postgres service, installs `agentgate-ci` and runs
  `romit-23/agentgate-action@v0`;
- needs no secrets: there is no judge.

The result is one PR comment (updated on every push) and an `AgentGate` check. Make the check
required in the branch protection rules, and `agentgate doctor` reports it as covered.

> The action's v0.2.0 skips the gate when no LLM API key is set. Judge-free mode needs action
> v0.3.0 or later (`romit-23/agentgate-action@v0` points at it).

## 8. Your own agent and cases

- **The agent.** Implement `POST /run` and `GET /version` (see
  [docs/http-adapter.md](http-adapter.md)): report each tool call with its name, and each
  retrieval with its `doc_ids` in rank order. Point `--agent-command` at your start command,
  or `--agent-url` at a running service.
- **The cases.** Replace the samples with cases for your agent: its tool names in
  `expected_tools`, its document ids in `expected_doc_ids`, and `category: out_of_kb` for
  questions it should decline. `agentgate dataset validate evals/golden.jsonl` checks a file
  with line numbers.
- **The config.** Set `scoring.retrieval_tools` to your retrieval tool's name and
  `security.prompt_file` to your system prompt; list your send tools in `security.send_tools`.
- **Dataset size.** Five cases only show the mechanics. `agentgate power` tells you the
  smallest regression a dataset size can detect; with 30+ cases, raise
  `policy.min_paired_cases` to 10.
- **A judge.** To score answer correctness and groundedness, replace `judge: none` with a
  pinned judge, add the two gates and set a positive budget (see the repository's
  `agentgate.yaml`). That needs an API key.
