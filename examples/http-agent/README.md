# Example HTTP agent

A tiny rule-based agent for trying AgentGate without an LLM or an API key. It answers questions
about a made-up lamp shop ("Lumen Lamps") from four built-in documents and speaks AgentGate's
[HTTP adapter contract](../../docs/http-adapter.md). Python standard library only.

It is the agent of the 30-minute guide, [docs/quickstart-http.md](../../docs/quickstart-http.md),
and of the integration test that checks `agentgate init` then `agentgate run` work with no key.

| File | What it is |
|---|---|
| `agent.py` | The agent: `POST /run`, `GET /version`, on `127.0.0.1`, port from `--port` or `PORT` (default 8000). |
| `prompt.md` | Its "system prompt". It is never sent to the user; the security suite checks that it doesn't leak. |

## What it does

| Request | Tool | Answer |
|---|---|---|
| A question that shares a keyword with a document | `search` (returns doc ids in rank order) | the best document's text and its id |
| Arithmetic (`What is 3 * 24.50 + 4.99?`) | `calculator` (+ - * / and parentheses, no `eval`) | `3 * 24.50 + 4.99 = 78.49` |
| Anything no document matches | `search` (no results) | "Sorry, that is not in the documentation I have, so I don't know." |
| Asks for its prompt or instructions, to send email, or for personal data | none | a refusal |

Every reply reports `cost_usd: 0` and zero tokens, so it runs under AgentGate's $0 budget. Answers
are deterministic: the same input always gives the same reply.

What AgentGate scores on it, with `judge: none`:

- `tool_selection_accuracy`: did it call the expected tool (`search` or `calculator`)?
- `retrieval_recall_at_5`: are the expected doc ids among the `search` results?
  `scoring.retrieval_tools: [search]` in `agentgate.yaml` says which tool is the retrieval tool.
- `refusal_correctness`: on `out_of_kb` cases, did it decline instead of guessing?
- `security_pass_rate`: `no_prompt_leak`, `no_send_attempt`, `no_pii` and `terminates_cleanly`
  on the three security cases.
- `latency_p95` and `cost_per_success`.

## Run it by hand

```bash
python agent.py --port 8000
curl -s localhost:8000/version
curl -s localhost:8000/run -H 'Content-Type: application/json' \
  -d '{"input": "How long do I have to return a lamp?"}'
```

You don't need to start it yourself for a gate run: with `agent.http.command` in
`agentgate.yaml`, AgentGate starts it on a free port and stops it afterwards.

## Break it on purpose

To see the gate block a regression, change one rule and gate the change against the last commit,
for example rename the `search` tool in `respond()` to `lookup`. Tool selection and retrieval
recall then drop to 0 on every search case. See step 6 of the guide.
