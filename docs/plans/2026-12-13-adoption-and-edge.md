# Plan: adoption and a proven edge (v0.3.0)

Date: 2026-12-13. Source: the review of "AgentGate Gaps, Strengths and Roadmap" (2026-12-06), trimmed to what one maintainer can ship at $0.

## Goal

**By 2027-01-24, a developer who has never seen AgentGate can gate their own agent, in any language, over HTTP, in 30 minutes or less, for $0, and the README shows a measured head-to-head result against naive gates.**

AgentGate does not try to match Langfuse, LangSmith or DeepEval in breadth. The position is "the merge gate you can trust": use those tools for tracing and metrics, and AgentGate to decide whether the PR merges.

### Exit criteria (all must hold)

| # | Criterion | How it is checked |
|---|---|---|
| G1 | Head-to-head result published, stated plainly even if the bootstrap does not win | `docs/benchmarks/runs/…-edge-headtohead.md` + a RESULTS.md section + README table |
| G2 | `agentgate init` → `agentgate run` works on a fresh HTTP agent with no API key | Integration test from an empty temp dir, plus `make test-e2e`-style smoke |
| G3 | Deterministic-only mode gates a PR with zero LLM calls from the gate | Unit test asserting no judge client is built; example config |
| G4 | 3 testers gate their own agent in ≤30 min | Owner-run session, times recorded in `docs/benchmarks/runs/` |
| G5 | `make lint`, `make test`, `make test-integration` pass; no live tests needed | CI |

### Constraints

- **$0.** The OpenAI key is unfunded since 2026-12-03: no paid model calls, no `make test-live`. All evidence comes from stored runs, injected effects, fakes, or a local Ollama model.
- The gate never imports an agent framework (`agentgate/adapters/base.py` rule).
- mypy strict, ruff, async I/O, conventional commits, one branch per workstream, no push, no release. The owner merges and releases.
- The pinned judge (`openai/gpt-5.2`, `judge-v1`) does not change. Free/local judges are opt-in configs that must report their own κ.

## What was dropped from the PDF, and why

- **Free-tier Gemini/Groq judge as a headline feature:** M3 measured 45–66 s per call, 503 bursts and hangs (docs/TODO.md). It stays a documented, unvalidated option at most.
- **Holm/BH correction as a feature:** the observed false blocks were time drift (fixed by ADR 0010), not multiplicity. It is measured once as a variant inside A1 and adopted only if the data says so.
- **TypeScript client, GitLab, Slack, docs site, labeling UI, more agents, community benchmark:** after G4. Listed in docs/TODO.md.

## Workstreams

The streams are independent until integration. **Ownership rule:** each stream owns its own new modules. `agentgate/cli.py`, `README.md`, `pyproject.toml` and `docs/benchmarks/RESULTS.md` are shared hotspots: streams expose functions plus a small `register(app)` or a doc fragment, and the lead wires them in during integration.

### A. Prove the edge (statistics)

- **A1 Head-to-head replay.** New `agentgate/validation/headtohead.py` + command `agentgate edge-test`.
  - Data: the stored A/A runs (11 identical runs → 110 ordered pairs) from the database when `AGENTGATE_DATABASE_URL` is reachable, else the 16 runs in `agentgate/demo_bundle/runs.json.gz`. Read only; no model calls.
  - Gates compared on the same pairs: (1) fixed threshold on the mean delta, (2) mean delta with no CI, (3) the current policy (threshold AND 95% CI excludes 0), (4) the current policy + Holm across blocking metrics.
  - False blocks: A/A pairs. Report the effective sample size honestly (pairs share runs; also report the 10 disjoint pairs).
  - Catches: inject regressions of size 0.02 / 0.05 / 0.08 / 0.10 into copies of the candidate's per-case scores (answer_correctness, tool_selection_accuracy), seeded, many draws per size. Output a catch-rate curve per gate. Near-threshold effects are the real test; the 5 planted regressions are too large to separate the gates.
  - Output: a markdown report under `docs/benchmarks/runs/` and a RESULTS.md fragment.
- **A2 Power calculator.** `agentgate/stats/power.py` + `agentgate power --cases N --repeats K --effect E [--metric m]`. Variance comes from stored runs or the demo bundle; simulation reuses `agentgate/stats/bootstrap.py`.
- **A3 Minimum detectable regression in the PR comment.** One line per metric in `agentgate/reporters/markdown.py` ("this run could detect a drop of ≥ X at 80% power"), from A2.

### B. Bring your own agent

- **B1 HTTP adapter.** `agentgate/adapters/http.py` (httpx, async). Contract documented in `docs/http-adapter.md`: POST `{input, session_id, run_id, case_id}` → `{final_answer, tool_calls[], retrieved_doc_ids[], tokens_in, tokens_out, cost_usd?, error?}`; it maps onto `Trajectory`. Timeouts and 5xx map to infra errors (no verdict), not quality failures. Version identity comes from a `GET /version` endpoint or config, so the version_id stays traceable.
- **B2 Dataset schema and validator.** Move the checks from `evals/validate_golden.py` / `validate_security.py` into `agentgate/datasets/` + `agentgate dataset validate <file>`. JSONL only (CSV later). Clear error messages with line numbers.
- **B3 `agentgate init`.** Scaffolds `agentgate.yaml` (HTTP adapter, deterministic-only by default), a 5-case golden sample, a 3-case security sample, and `.github/workflows/agentgate.yml`. Refuses to overwrite existing files. Ends with a dry run against the replay engine.
- **B4 Example agent.** `examples/http-agent/`: a tiny rule-based HTTP agent (no LLM) used by G2's integration test and by the 30-minute guide.

### C. Gate at $0

- **C1 Deterministic-only mode.** `judge: none` in config: judge metrics are skipped (not scored 0), the fingerprint records judge `none`, and the gate runs on tool_selection_accuracy, retrieval recall, security checks, latency and cost. Test: no judge client is constructed.
- **C2 Local judge (Ollama), opt-in.** `examples/configs/ollama-judge.yaml`. Rescore `evals/human_labels.jsonl` offline with `agentgate/validation/rescore.py` if Ollama is installed; record κ in a run report. If κ < 0.6 the docs say so, and the config ships as warn-only.
- **C3 Fail-closed budget.** `budget.max_usd_per_gate_run: 0` blocks any paid call before it is made. Test it.

### D. Trust tooling

- **D1 `agentgate doctor`.** Checks the repo locally (and via `gh` if available, read-only): CODEOWNERS covers `.github/` and the gate config, the AgentGate check is required, pull_request_target is not used with secrets, the dataset hash is stable, and the judge is pinned. Prints gaps; exit code 0/1.

### E. Docs and positioning (after A1 and B land)

- **E1 README.** A three-line pitch + a screenshot of a blocked PR comment at the top; a "Gate your own agent in 30 minutes" section (B1–B4, C1); the free/local options next to the cost note; a "How is this different?" table vs Promptfoo, DeepEval, LangSmith **with each competitor claim checked against its current docs** (cite links); the A1 result; the paused-runs paragraph cut to one line.
- **E2 Owner steps (not automated):** repo description and topics (`gh repo edit`), recruiting the 3 testers (G4), the 0.3.0 release, the Marketplace wrapper bump.

## Order and parallelism

```
Wave 1 (parallel): A1, A2, B1, B2, C1, C3, D1
Wave 2 (parallel): A3 (needs A2), B3 + B4 (need B1, B2, C1), C2
Wave 3 (lead):     integration: cli.py wiring, RESULTS.md, E1 README, full lint + tests
Gate 1:            A1 report reviewed by the owner (G1)
Gate 2:            owner runs the 30-minute test (G4), then 0.3.0
```

## Risks

| Risk | Mitigation |
|---|---|
| A1 shows no clear advantage | Publish it anyway; reposition on self-measurement, tamper resistance and the power calculator |
| Stored A/A runs are not reachable (DB) | Fall back to the demo bundle; say which source was used |
| HTTP contract too narrow for real agents | Keep optional fields optional; testers in G4 are the check |
| Ollama judge is weak | It ships warn-only with its measured κ; the pinned judge is unchanged |
| Parallel agents collide on shared files | Ownership rule above; the lead integrates hotspots |
