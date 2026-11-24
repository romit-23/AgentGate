# Implementation Report: Milestone 3: adapter, eval runner, scorers and `agentgate run`

## Summary
Built the scoring half of the gate:
- **Adapter contract:** the framework-neutral `AgentAdapter` contract (`Case`, `RunContext`, `ApprovalRecord`), plus `ResearchAssistantAdapter` for the reference agent. It applies each case's approval policy, gives every repeat its own session and passes eval ids to tracing.
- **Config:** a strict loader for `agentgate.yaml`, which pins the judge.
- **Runner:** `EvalRunner` runs cases with bounded concurrency. Provider failures are retried and flagged as infra errors, kept separate from agent failures. A budget guard stops new work at the cap.
- **Scorers:** deterministic scorers, DeepEval judge scorers through our own `JudgeLLM`, and run-level aggregation.
- **Storage and CLI:** Postgres persistence (`migrations/0003_eval_runs.sql`, `agentgate/store.py`) and the `agentgate run` Typer CLI with a metrics table.
- **Agent change:** the agent now records retrieved chunk text (for groundedness) and per-search doc ids (for recall@k).

## Assessment vs Reality

| Metric | Predicted (Plan) | Actual |
|---|---|---|
| Complexity | Large | Large |
| Confidence | 7/10 | All 15 tasks done; judge-provider throughput is the open risk |
| Files Changed | ~26 | 19 modified + 32 new (incl. tests, docs, plan, dataset) |

## Tasks Completed

| # | Task | Status | Notes |
|---|---|---|---|
| 1 | Dependency + scaffolding | Complete | `deepeval==4.3.5`, `agentgate` console script, `make eval` |
| 2 | Adapter contract | Complete | |
| 3 | Validator reuses `Case` | Complete | |
| 4 | Retrieved context + per-search doc ids | Complete | |
| 5 | `approve()` eval ids + `open_agent` factory | Complete | App lifespan refactored onto it |
| 6 | Deterministic scorers | Complete | |
| 7 | Judge (rubrics, JudgeLLM, DeepEvalJudge) | Complete | Deviated: timeout and retry defaults raised (see below) |
| 8 | Aggregation | Complete | p95 uses nearest-rank (`inverted_cdf`), caught by the test |
| 9 | Config + settings + yaml | Complete | Deviated: `judge.timeout_s` added |
| 10 | Provenance | Complete | |
| 11 | Persistence | Complete | |
| 12 | Reference adapter | Complete | |
| 13 | Eval runner | Complete | |
| 14 | CLI | Complete | |
| 15 | Live judge test + docs | Complete | README, TODO, ADR 0002 |

## Validation Results

| Level | Status | Notes |
|---|---|---|
| Static Analysis | Pass | `make lint`: ruff, format, mypy strict on 95 files |
| Unit Tests | Pass | 337 passed (232 before M3), offline, enforced by a socket guard |
| Build | Pass | `uv sync`; `uv run agentgate --help` |
| Integration | Pass | 19 passed (+2: migration 0003 and the store round trip) |
| Live | Partial | Agent live test passes. Judge live test skipped once: Gemini 503s exhausted the retries |
| End-to-end smoke | Pass (wiring) | `agentgate run --version HEAD --limit 2 --repeats 1` against the real agent, judge and Postgres: correctness 1.00, recall 1.00, stored as an eval run. Groundedness hit 503s on that run. A direct re-check scored groundedness 1.0 after 4 retries over 117 s |

## Deviations from Plan
1. **Pytest plugin disabled (`-p no:deepeval` in `addopts`).** DeepEval auto-registers a pytest plugin that opens a telemetry scope for every session. It isn't needed and it conflicts with the no-network rule.
2. **LiteLLM price-map download turned off.** LiteLLM fetches `model_prices_and_context_window.json` from GitHub on every import. This was found with a socket spy, and it had silently broken the "no network in unit tests" rule since M1.
   - Fix: `LITELLM_LOCAL_MODEL_COST_MAP=True` in `tests/conftest.py` and `agentgate/cli.py`. The CLI uses the price map bundled with the pinned LiteLLM version, so costs are reproducible.
   - New autouse guard in `tests/unit/conftest.py` fails any non-loopback connection, with tests in `test_network_guard.py`. It's a fixture rather than an import-time patch, so `make test-live` still works.
3. **`judge.timeout_s` in `agentgate.yaml` (default 180 s) and judge retries raised to 6 attempts with 10 s × attempt backoff.**
   - Measured on 2026-11-24: Gemma 4 31B ran at ~4 tokens/s (45–66 s per call), with bursts of 503s. The planned 90 s timeout and 4 attempts failed real calls.
   - Gemma rejects `reasoning_effort` ("Thinking budget is not supported"), so its latency can't be tuned down.
4. **The adapter's `__init__` takes `pool_max_size`, and the `from_runner()` test seam was added.** The plan anticipated both. The CLI passes `concurrency + 1`.
5. **Dependency changes from DeepEval:** `click` 8.5.1→8.3.3, `huggingface-hub` 2.4→1.16, `rich` 15→14. All existing tests still pass.
6. **The CLI reads settings through a `settings_factory` seam**, so unit tests don't depend on the developer's `.env`.

## Issues Encountered
- Gemini capacity was poor for the whole session: every Flash model returned 503, and Gemma 4 31B was slow with intermittent 503s. This affects the step D full run, not correctness. Infra and judge error rates make it visible.
- The p95 definition was wrong at first (`method="higher"`). The test with known values caught it, and it's now nearest-rank.

## Tests Written

| Test File | Tests | Coverage |
|---|---|---|
| `tests/unit/test_adapter_types.py` | 6 | Case parsing, Trajectory additions, protocol |
| `tests/unit/test_scorers_deterministic.py` | 22 | tool selection, recall@k, refusal patterns |
| `tests/unit/test_judge.py` | 17 | DeepEval wiring, JudgeLLM retries, fences, cache, redaction, telemetry, fingerprint |
| `tests/unit/test_aggregate.py` | 8 | means/n, p95, infra exclusion, cost per success, error rates |
| `tests/unit/test_config.py` | 16 | yaml loading and validation, env cross-checks, provider keys |
| `tests/unit/test_provenance.py` | 6 | dataset hash, case loading, git SHA |
| `tests/unit/test_research_adapter.py` | 9 | approval policy, merge, sessions, tracing ids |
| `tests/unit/test_eval_runner.py` | 9 | concurrency, retries, infra vs agent failures, budget, store failure |
| `tests/unit/test_cli.py` | 7 | end-to-end CLI with fakes, exit codes |
| `tests/unit/test_network_guard.py` | 3 | offline guarantee |
| `tests/unit/test_graph.py`, `test_tracing.py`, `test_search_tool.py`, `test_tool_registry.py` | +4 / updated | context capture, approve eval ids |
| `tests/integration/test_eval_store.py` | 2 | migration 0003, store round trip |
| `tests/integration/test_judge_live.py` | 1 (live) | real judge grades a correct, grounded answer |

## Next Steps
- [ ] Step C: `/ecc:python-review`, then `/ecc:code-review`
- [ ] Step D: full `agentgate run --version HEAD --repeats 1` on 50 cases; record baseline numbers in `docs/benchmarks/RESULTS.md`
- [ ] Commit (grouped conventional commits), then merge
