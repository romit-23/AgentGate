# Implementation Report: Milestone 4, the gate

## Summary
Built the release gate:
- **`agentgate run --baseline <ref> --candidate <ref|path>`:**
  - materializes each version as a git worktree and scores it in its own worker process (`python -m agentgate _score`);
  - reuses a cached baseline run when one matches;
  - compares the two runs case by case with a seeded 10,000-resample paired bootstrap;
  - applies the BLOCK / WARN / NO-VERDICT policy and hard rules;
  - prints the PRD 7.5 markdown report (JSON too), stores a `gate_decisions` row, and exits 0/1/2.
- **`agentgate compare`:** replays the gate on two stored runs, at no cost.

Both done-criteria are met with real runs: A/A `main` vs `main` passed (exit 0), and a weaker-prompt branch was blocked (exit 1).

## Assessment vs Reality

| Metric | Predicted (Plan) | Actual |
|---|---|---|
| Complexity | XL | XL |
| Confidence | 8/10 | Single pass, with two corrections during implementation (below) |
| Files Changed | ~12 new + ~10 updated source/test/docs | 22 new, 16 updated |

## Tasks Completed

| # | Task | Status | Notes |
|---|---|---|---|
| 1 | Config: stats/policy sections, rule validation, metric map | Complete | |
| 2 | `stats/bootstrap.py` | Complete | Deviated: vectorized pooled statistics (below) |
| 3 | `gate/data.py` + store read path | Complete | |
| 4 | `gate/compare.py` | Complete | |
| 5 | `gate/policy.py` | Complete | 100% coverage |
| 6 | Reporters (markdown, JSON) | Complete | The footer labels both sides (cached/run/not scored) |
| 7 | `gate/versions.py` (worktrees) | Complete | Refs starting with `-` are rejected (option injection) |
| 8 | Worker `_score`, `cache.py`, `__main__.py` | Complete | |
| 9 | Orchestration + CLI gate mode + `compare` | Complete | |
| 10 | Migration 0005 + integration tests | Complete | |
| 11 | Real-world validation | Complete | $3.43 spent, approved by the user |
| 12 | Docs | Complete | ADR 0004, README, TODO, CLAUDE.md, Makefile, .env.example, RESULTS §5 |

## Validation Results

| Level | Status | Notes |
|---|---|---|
| Static Analysis | Pass | `make lint`: ruff + ruff format + mypy strict, 113 files |
| Unit Tests | Pass | 492 passed (139 new or updated in the gate and config files) |
| Build | Pass | `python -m agentgate --help` (tested); the package imports cleanly |
| Integration | Pass | 26 passed (7 new for the gate store) against the compose Postgres |
| Coverage (PRD 12) | Pass | stats/ + gate/ + scorers/ 96% (policy 100%, bootstrap 98%, compare 99%, data 100%, versions 95%, orchestrate 87%; the real subprocess worker is covered by the paid runs) |
| Edge Cases | Pass | Too few cases → skipped; undefined cost per success; infra/judge noise → no verdict; estimate over budget; worker crash; judge/embedding/repeats mismatch; bad env keys; option-like refs; worktree cleanup on errors |
| Real runs | Pass | Replays B→C block, C→B block, A→B no verdict; smoke test passed; A/A passed; broken prompt blocked. See docs/benchmarks/runs/2026-11-27-M4-gate-validation.md |

## Files Changed

| File | Action |
|---|---|
| `agentgate/stats/bootstrap.py` | CREATED |
| `agentgate/gate/{data,compare,policy,versions,orchestrate}.py` | CREATED |
| `agentgate/cache.py`, `agentgate/__main__.py` | CREATED |
| `agentgate/reporters/{markdown,json_report}.py` | CREATED |
| `migrations/0005_gate_decisions.sql` | CREATED |
| `docs/decisions/0004-gate-statistics-and-isolation.md` | CREATED |
| `docs/benchmarks/runs/2026-11-27-M4-gate-validation.md` | CREATED |
| `tests/unit/test_{bootstrap,gate_data,gate_compare,gate_policy,reporters,gate_versions,gate_cli}.py` | CREATED |
| `tests/integration/test_gate_store.py` | CREATED |
| `agentgate/{cli,config,store,provenance}.py` | UPDATED |
| `agents/research_assistant/adapter.py` | UPDATED (error message only) |
| `agentgate.yaml`, `.env.example`, `Makefile` | UPDATED |
| `tests/unit/{fakes,test_cli,test_config,test_research_adapter}.py` | UPDATED |
| `CLAUDE.md`, `README.md`, `docs/TODO.md`, `docs/benchmarks/RESULTS.md` | UPDATED |

## Deviations from Plan
1. **Vectorized pooled statistics.**
   - **What changed:** `pooled_p95` and `pooled_cost_per_success` now return objects with a `batch(idx)` method, computed from case-multiplicity counts and weighted cumulative sums.
   - **Why:** the planned Python loop over 10,000 resamples took about 1 s per comparison. Now it takes about 0.1 s.
   - **Check:** equivalence with numpy's per-resample `inverted_cdf` result is tested exactly, ties included.
2. **`CacheKey` and `DecisionRecord` live in `store.py`, not `cache.py`.**
   - **Why:** this avoids a store ↔ cache import cycle (the plan already anticipated this for `CacheKey`).
3. **Report footer.**
   - **What changed:** it states how each side's run was obtained: "cached run X", "run X" or "not scored".
   - **Why:** in `compare` mode the candidate's $0.00 was ambiguous.
4. **`load_run` rejects short ids** with "not a run id (use the full uuid)" instead of a database error. Prefix lookup is added to TODO.
5. **README:** the M3 section still named the Gemma judge and its 20–60 min runtime, so I corrected it in passing.

## Issues Encountered
- **The first warn test blocked correctly.** With 50 cases, a −0.07 drop under heavy noise is still significant. I replaced it with a deterministic construction (2 of 12 cases drop sharply, so the CI reaches 0).
- **CliRunner mixes stderr into `output`.** Report assertions now use `stdout`. That is also the contract CI relies on: the markdown alone on stdout.
- **ruff formats Python snippets inside markdown,** so the plan file was reformatted (whitespace only).
- **The cache picks the newest complete run of a version.** After the A/A run, the broken-prompt gate used the A/A candidate run `50bff75e` as its baseline instead of run B. That is correct by design (same version, dataset and judge), but it means the baseline changes as new runs of `main` accumulate. That is worth knowing when reading reports.

## Findings from the real runs
- **The weaker prompt was caught only by `tool_selection_accuracy`** (−0.18): `gpt-5.4-mini` mostly still answers correctly without its tools. Process metrics matter.
- **A/A latency p95 moved −18%** between a cached baseline and a fresh run 4 hours later, with the CI including 0. The latency CI is doing its job. A maximum cache age is on the TODO list for M7.

## Tests Written

| Test File | Tests | Coverage |
|---|---|---|
| `tests/unit/test_bootstrap.py` | 24 | known regression, no regression, noisy-but-equal (coverage over 200 seeds), determinism, relative p95/cost, batched == scalar, bad input, runtime |
| `tests/unit/test_gate_data.py` | 8 | aggregate.py rules on stored rows |
| `tests/unit/test_gate_compare.py` | 12 | pairing, metric map, relative metrics, flips, rates, too few cases |
| `tests/unit/test_gate_policy.py` | 26 | decision tables, reasons, hard rules, precedence |
| `tests/unit/test_reporters.py` | 10 | PRD example table, ordering/alignment, footers, JSON round-trip |
| `tests/unit/test_gate_versions.py` | 12 | worktrees in temp git repos, errors, cleanup |
| `tests/unit/test_gate_cli.py` | 37 | gate mode, compare, worker, exit codes, cache, estimate, env, import isolation, `-m` entry |
| `tests/unit/test_config.py` | +9 | new sections and rules |
| `tests/integration/test_gate_store.py` | 7 | cache rules, cost history, load_run, decisions, migration |

## Next Steps
- [ ] Code review via `/code-review`
- [ ] Commit (grouped conventional commits) and decide whether to merge `feat/m4-gate`
- [ ] Keep `demo/broken-prompt` local; it is reused in the M7 planted-regression set
- [ ] Milestone 5: security suite (feeds the `critical_security` hard rule built here)
