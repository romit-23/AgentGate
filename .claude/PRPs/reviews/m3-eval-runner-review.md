# Milestone 3 review: adapter, eval runner, scorers, `agentgate run`

**Reviewed:** 2026-11-24. `/ecc:python-review` (python-reviewer agent), then `/ecc:code-review` (local mode)
**Branch:** `feat/m3-eval-runner`
**Decision:** approve after fixes. Every HIGH and MEDIUM finding is fixed with a regression test; the LOW ones are fixed or logged in TODO.

## Findings and outcome

| Sev | Finding | Outcome |
|---|---|---|
| HIGH | Retries reused the same agent session (no attempt in the session id). The retry saw the question twice, and after a failed approval resume it hit `SessionBusyError` | Fixed: `RunContext.attempt`, session `eval-{full run_id}-{case}-r{repeat}-a{attempt}` |
| HIGH | Agent timeouts were infra errors and also dropped out of `latency_p95`, hiding slow candidates | Fixed: timeouts stay out of quality means but count in latency p95. Provider errors (`llm_error`, `internal_error`) don't. Documented in `aggregate.py` |
| HIGH | Runs were never marked `failed`, so a crash or Ctrl-C left `eval_runs` rows `running` forever | Fixed: TaskGroup failure → shielded `finish_run(status="failed")`, then re-raise |
| MEDIUM | `cost_total_usd` and `cost_per_success` ignored retried attempts | Fixed: `CaseRunResult.cost_usd` covers every attempt; agent-only spend is documented |
| MEDIUM | Failed `record_case` writes were only logged, and the run still `completed` | Fixed: counted; run finishes `failed`, CLI exits 1 |
| MEDIUM | `--limit` runs shared the cache key with full runs, and the dataset was hashed and parsed from separate reads | Fixed: migration `0004_eval_run_scope` (`eval_runs.case_count`, `case_limit`); `datasets.case_count` = full size; `read_dataset()` hashes the bytes it parses |
| MEDIUM | Duplicate case ids were accepted, so the second result overwrote the first | Fixed: `ConfigError` in `load_cases` |
| MEDIUM | Judge cache/lock dicts grew without bound; concurrent failing prompts retried N× in sequence; judge cost was cumulative across runs | Fixed: one shared future per prompt (failures dropped, waiters shielded), `clear_cache()`, runner tracks judge cost per run |
| MEDIUM | The network guard could be swallowed by `except Exception`, and DNS wasn't blocked | Fixed: `getaddrinfo` guarded; violations recorded and failed at teardown |
| MEDIUM (own) | Faithfulness extracted unbounded "truths" from up to 20 chunks, which is slow on a ~4 tokens/s judge | Fixed: `faithfulness_truths_limit=20` in `judge-v1` (part of the fingerprint) |
| MEDIUM (own) | `cli._run` was ~90 lines and mixed sync I/O into async code | Fixed: `_prepare` (sync: config, dataset, git) → `_execute` / `_score_version` |
| LOW (own) | NaN/inf judge scores would make Postgres reject the jsonb row | Fixed: stored as None and flagged as `judge_error` |
| LOW | `test_concurrency_is_bounded` relied on event-loop ticks | Fixed: waits on an event set when the limit is reached |
| LOW | Adapter re-entry leaked the first context | Fixed: re-entry raises; test covers enter/exit |
| LOW | Budget overshoot undocumented; `budget_exceeded` runs must not be baselines | Documented in `runner.py`; M4 rule in TODO |
| LOW | `-dirty` counts untracked files; git runs in the config's directory | Kept on purpose (an untracked prompt changes the agent); TODO for M4 worktrees |

## Validation after fixes
- `make lint`: clean (ruff, format, mypy strict, 95 files)
- `make test`: 352 passed (offline; the guard now fails swallowed network attempts too)
- `make test-integration`: 19 passed (migrations 0003 + 0004, store round trip with `case_count` / `case_limit`)
- `make migrate` applied `0004_eval_run_scope` to the dev DB
