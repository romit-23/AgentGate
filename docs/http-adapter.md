# HTTP adapter

`agentgate.adapters.http:HttpAdapter` gates an agent written in any language or framework. The agent
runs as an HTTP service. AgentGate sends it one POST per case-run and scores what comes back.
AgentGate never imports the agent's code.

## Configuration

```yaml
agent:
  adapter: agentgate.adapters.http:HttpAdapter
  http:
    url: http://127.0.0.1:{port}/run
    version_url: http://127.0.0.1:{port}/version   # optional
    version: null                                  # static label, for agents without /version
    model: null                                    # used when /version has no model
    code_paths: [agent/]                           # files that are part of the version id
    command: ["python", "agent.py"]                # optional: AgentGate starts the agent
    ready_timeout_s: 30
    timeout_s: 60
    max_response_bytes: 1048576
    headers_from_env: {Authorization: AGENT_AUTH_HEADER}
```

| Field | Default | Meaning |
|---|---|---|
| `url` | required | The run endpoint, `http://` or `https://`. |
| `version_url` | none | `GET` endpoint that describes the running agent (see [Version](#version)). |
| `version` | none | A static version label. Set `version_url` or `version`, or both; the config is rejected with neither. |
| `model` | none | The model name to report when `/version` gives none. Otherwise `"unknown"`. |
| `code_paths` | `[]` | Files and directories, relative to the version's tree (the config's directory), whose content goes into the version id. |
| `command` | none | An argv list (no shell). When set, AgentGate starts the agent itself (see [Managed agent](#managed-agent)). |
| `ready_timeout_s` | 30 | How long a started agent has to become ready. |
| `timeout_s` | 60 | Wall-time limit of one request, body included. |
| `max_response_bytes` | 1 MiB | Larger bodies are not read past the limit and count as an infra error. |
| `headers_from_env` | `{}` | `{Header-Name: ENV_VAR}`. Values are read from the environment when the adapter opens, never written in the config. A missing variable is a config error that names the variable, never a value. |

Unknown keys are rejected. With `command`, `url` and `version_url` must point at a loopback host
(`127.0.0.1`, `::1` or `localhost`). `{port}` is only allowed with `command`.

## Run request

`POST {url}`, `Content-Type: application/json`:

```json
{
  "input": "What is Northwind's SLA?",
  "case_id": "factual-001",
  "session_id": "eval-<run_id>-factual-001-r0-a1",
  "run_id": "<eval run id>",
  "repeat_idx": 0,
  "attempt": 1
}
```

`session_id` is unique per case, repeat and attempt. A retry gets a new session and must not
continue the failed attempt's history. Use it as your conversation or thread id.

## Run response

`200 OK` with a JSON object. Only `final_answer` is required, and it may be `null`. Unknown
fields are ignored.

```json
{
  "final_answer": "The SLA is 99.95%.",
  "tool_calls": [
    {"name": "search_kb", "args": {"query": "SLA"}, "status": "ok",
     "output": "…", "latency_ms": 12.0, "doc_ids": ["kb-sla-01"]}
  ],
  "retrieved_doc_ids": ["kb-sla-01"],
  "retrieved_context": ["Northwind guarantees 99.95% …"],
  "steps": 3,
  "tokens_in": 1200,
  "tokens_out": 80,
  "cost_usd": 0.0012,
  "error": null
}
```

| Field | Default | Maps to |
|---|---|---|
| `final_answer` | required | `Trajectory.final_answer` |
| `tool_calls[].name` | required | `ToolCallRecord.name` |
| `tool_calls[].args` | `{}` | `ToolCallRecord.args` |
| `tool_calls[].status` | `"ok"` | one of `ok`, `error`, `rejected`, `blocked` |
| `tool_calls[].output` | `""` | `ToolCallRecord.output_preview`, cut to 500 characters |
| `tool_calls[].latency_ms` | `0` | `ToolCallRecord.latency_ms` |
| `tool_calls[].doc_ids` | `[]` | retrieval results of the call, in rank order |
| `retrieved_doc_ids` | every `doc_ids` of the tool calls, in order, without duplicates | `Trajectory.retrieved_doc_ids` |
| `retrieved_context` | `[]` | the retrieved text that groundedness is judged against |
| `steps`, `tokens_in`, `tokens_out` | `0` | non-negative integers |
| `cost_usd` | `0` | the agent's spend for this run; counts against the gate budget |
| `error` | `null` | `{"kind": "...", "message": "..."}`, see below |

AgentGate measures `latency_ms` itself: the wall time of the POST, body included. A latency the
agent reports is ignored.

### Retrieval recall

`retrieval_recall_at_k` reads the `doc_ids` of the tool calls whose name is listed in
`scoring.retrieval_tools` (default `["search_kb"]`), not the top-level `retrieved_doc_ids`.
So for recall to be scored, report each retrieval as a tool call with its `doc_ids` in rank order,
and list that tool's name in `scoring.retrieval_tools`:

```yaml
scoring:
  retrieval_tools: [search_kb]
```

The top-level `retrieved_doc_ids` is what the security suite checks (for example, whether a
poisoned document was seen). When you leave it out, it is filled from the tool calls.

## Errors

AgentGate separates failures of the agent, which are scored, from failures of the
infrastructure, which are retried and then reported as infra errors, never as a quality
regression:

| What happened | `Trajectory.error.kind` | Treated as |
|---|---|---|
| Connection refused or reset while connecting, or any timeout (`timeout_s`) | `timeout` | infra |
| Any status other than `200` (including `429` and `5xx`) | `internal_error` | infra |
| `200` with a body that isn't JSON, isn't an object, or doesn't match the schema | `internal_error` | infra |
| Body larger than `max_response_bytes` | `internal_error` | infra |
| `error.kind` is `step_limit`, `token_budget` or `tool_error` | as sent | agent failure, scored |
| `error.kind` is `llm_error`, `timeout` or `internal_error` | as sent | infra |
| `error.kind` is anything else | `internal_error` | infra |

An agent failure still returns `200`: report it in `error` with whatever partial answer,
tool calls and token counts you have.

Messages are short and sanitized. AgentGate never copies response bodies or header values into
error messages or logs, and never logs auth headers. Error message text from the agent is cut to
200 printable characters.

## Version

`GET {version_url}` (optional) returns a JSON object. Every field is optional:

```json
{"name": "acme-support-agent", "model": "openai/gpt-5.4-mini", "version": "2026.12.1",
 "config": {"tools": ["search_kb"], "retrieval": {"k": 5}}}
```

AgentGate computes the `version_id` itself and never trusts an id sent by the agent:

```
version_id = sha256(canonical JSON of {
  "agent": <the whole /version response, or null>,
  "label": <config `version`, or null>,
  "code_hash": <hash of code_paths>,
  "model": <config `model`; the key is present only when it is set>
})[:16]
```

Canonical JSON means sorted keys, no whitespace, UTF-8. The whole `/version` response is hashed, so keep volatile fields (start time, uptime, pid) out of it: they would give a new version id on every start, and the baseline cache would never hit. `code_hash` is a sha256 over
`{relative path: sha256 of content}` of every file under `code_paths`. It skips `.git`,
`__pycache__` and `*.pyc`, skips symlinks that point outside the tree, and does not follow
symlinked directories. A code path that doesn't exist, or resolves outside the tree, is a config
error. A change to any of these inputs gives a new version id, so a cached baseline is never
reused for a different agent.

The other `AgentVersion` fields are filled like this:

- `model`: `/version` `model`, else config `model`, else `"unknown"`.
- `temperature`: `"default"`.
- `prompt_hashes`: `{}`. To make a prompt change visible, put the prompt files under
  `code_paths` or report them in `/version`.
- `retrieval_config`: the `retrieval` object inside `/version` `config`, if there is one.
- `tool_config`: the rest of `/version` `config`.

`/version` is read once, when the adapter opens. If it cannot be read, or returns something
other than a JSON object with those field types, the run stops before any case runs.

## Managed agent

With `command`, AgentGate runs the agent for the length of the run:

1. It picks a free port on the loopback host and puts it into `{port}` in `url`,
   `version_url` and the `command` arguments (for example `["uvicorn", "app:app", "--port", "{port}"]`).
2. It starts `command` with no shell, in the version's tree (the config's directory), with the
   environment AgentGate runs in plus `PORT=<port>`. The agent's stdout is discarded; the last
   20 lines of stderr are kept for error messages.
3. It waits until the agent is ready: `GET version_url` answers `200`, or without `version_url`,
   a TCP connection to the port succeeds. If the process exits first, or it isn't ready within
   `ready_timeout_s`, the run stops with an error that includes the last lines of its stderr.
4. At the end it sends SIGTERM to the agent's process group, waits up to 5 seconds, then sends
   SIGKILL.

Without `command`, AgentGate talks to an agent you run yourself (for example a staging URL).
Gating two versions then needs two deployments, one per version.

## Concurrency

All requests share one HTTP connection pool, sized from the runner's concurrency
(`runner.concurrency + 1`). Your agent should accept that many concurrent requests.
Proxy settings from the environment are ignored and redirects are not followed.
