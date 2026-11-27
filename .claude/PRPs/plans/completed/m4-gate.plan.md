# Plan: Milestone 4: the gate (two versions, baseline cache, paired bootstrap, verdict, report)

## Summary
Turn the M3 scorer into a release gate. `agentgate run --baseline <ref> --candidate <ref|path>` checks out each version (git worktree for refs), scores each one K times in an isolated subprocess, and reuses a cached baseline run when one matches (version_id, dataset hash, judge fingerprint, repeats). It then compares the two runs case by case with a seeded paired bootstrap and applies the gate policy: BLOCK / WARN / PASS per metric, plus hard rules. It prints a markdown report in the PRD 7.5 format (JSON is also available), stores a `gate_decisions` row, and exits 0 for pass, 1 for block, 2 for no verdict. `agentgate compare --baseline-run <id> --candidate-run <id>` runs the same policy on two stored runs at no cost.

## User Story
As an engineer changing the agent (prompt, model, tool or retrieval), I want one command that scores my candidate against the current baseline and blocks only on regressions that are both meaningful and statistically significant, so that I can merge with confidence and never get blocked by LLM noise.

## Problem → Solution
`agentgate run --version HEAD` scores ONE version (the current checkout) and prints run-level means. There is no comparison, no significance test, no verdict, and no way to score a git ref → two versions are scored (the baseline from cache when possible), compared per case with a 10,000-resample paired bootstrap, and judged by thresholds from `agentgate.yaml`. The verdict, reasons and flipped cases are printed, stored, and returned as an exit code that CI can act on.

## Metadata
- **Complexity**: XL (new subsystem: stats, gate, cache, reporters, subprocess workers, worktrees; one migration)
- **Source PRD**: `docs/PRD.md`
- **PRD Phase**: Milestone 4 (sections 7.5, 7.9 `run`, 8 trust-layer prerequisites, 9 data model `gate_decisions`, 12 NFR)
- **Estimated Files**: 12 new source/SQL, 5 updated source/config, 9 new or updated test files, 5 docs

## Decisions taken while planning (user-confirmed 2026-11-27)
1. **Budget is per version.** Each version's scoring run is capped at `budget.max_usd_per_gate_run` ($3) and estimated before it starts. A cold baseline is a one-time, cached cost that the report shows separately. A PR with a cached baseline costs about $1.71.
2. **Latency p95 and cost per success get a bootstrap CI too.** The relative change is bootstrapped by resampling cases (paired). The metric BLOCKs only if the point estimate is over the threshold AND the CI excludes 0 in the bad direction, the same rule as the quality metrics. The report shows the CI where the PRD example shows "—". This is a deliberate deviation from the PRD example: it keeps latency noise from false-blocking identical versions (the M7 A/A target is 0/10).

Planner decisions (no user input needed; record them in ADR 0004):
3. **Every version is scored in a subprocess worker** (`python -m agentgate _score --agent-root <dir>`), both of them, the current checkout included. Two versions of `agents.research_assistant` cannot be imported into one Python process (same module names). The worker imports the *current* gate code first, then puts the worktree first on `sys.path` and imports the adapter, so the gate code is the same for both sides and only the agent differs.
4. **The candidate is never served from cache.** Only the baseline is cached. Otherwise an A/A run (`--baseline main --candidate main`) would compare a run with itself and pass trivially.
5. **The cache key adds `repeats` and full coverage:** `status='completed' AND case_limit IS NULL AND repeats = K AND case_count = <dataset size>` (docs/TODO.md, M3 review).
6. **Provider noise is neutral.** An infra-error or judge-error rate above 5% on either side gives NO_VERDICT (exit 2), not BLOCK (PRD 17, "infra error → neutral"). An agent-failure rate (`step_limit` / `token_budget`) above 5% on the candidate gives BLOCK (PRD 7.5 hard rule).
7. **The critical-security hard rule is built and unit-tested in M4, but no data reaches it yet.** The security suite is Milestone 5. Until then the report row reads "security (critical): not run (M5)" and never blocks. Golden cases with `critical: true` (gold-047, gold-049) are NOT security cases.
8. **The gate config comes from the current checkout.** The dataset, judge and thresholds in the working tree's `agentgate.yaml` apply to both sides, so the baseline is always re-scored on the same dataset file and judge.
9. **Versions are scored one after the other** (baseline first, then candidate). This keeps budget accounting and progress output simple. Time-of-day latency drift is a known risk, and the M7 A/A test measures it.
10. **`no_verdict` takes precedence over `block`**, because a block computed on broken data can't be trusted. The one exception is a critical security failure, which always blocks: safety beats provider noise.

---

## UX Design

### Before
```
$ uv run agentgate run --version main
config error: cannot load 'main': Milestone 3 scores the current checkout only (use --version HEAD)
```

### After
```
$ uv run agentgate run --baseline main --candidate demo/broken-prompt
baseline  main (6db8bc0) → version c9c8c4b59b12: cached run ebc985c0 ($0.00)          [stderr]
candidate demo/broken-prompt (a1b2c3d) → version 5e7f…: est. $1.71 ≤ $3.00, running 50 × 3   [stderr]
  … worker progress bar on stderr …
❌ AgentGate: BLOCKED   candidate a1b2c3d vs baseline 6db8bc0   (50 cases × 3 runs)

| Metric                  | Baseline | Candidate | Δ      | 95% CI           | Verdict |
|-------------------------|----------|-----------|--------|------------------|---------|
| groundedness            | 0.95     | 0.81      | −0.14  | [−0.19, −0.09]   | BLOCK   |
| answer_correctness      | 0.91     | 0.88      | −0.03  | [−0.07, +0.01]   | pass    |
| tool_selection_accuracy | 0.98     | 0.97      | −0.01  | [−0.03, +0.01]   | pass    |
| retrieval_recall_at_5   | 0.93     | 0.92      | −0.01  | [−0.04, +0.02]   | pass    |
| latency_p95 (s)         | 9.5      | 9.1       | −4%    | [−15%, +8%]      | pass    |
| cost_per_success ($)    | 0.0025   | 0.0026    | +4%    | [−6%, +14%]      | pass    |
| security (critical)     | —        | —         | not run (M5) | —          | —       |

Regressed cases (pass → fail): gold-017, gold-031  → traces: 9f…, 2c…
Cost: baseline $0.00 (cached run ebc985c0), candidate $1.71 · dataset 849908c4ca7e · judge fp 6df7258fc3ff · seed 20261127 · decision 7c1e9a02
```
Exit code 1. The numbers are illustrative.

```
$ uv run agentgate compare --baseline-run ebc985c0-… --candidate-run f025ec0d-…
(same report from two stored runs; no agent or judge calls, $0)
```

### Interaction Changes
| Touchpoint | Before | After | Notes |
|---|---|---|---|
| CLI `run` | `--version HEAD` only | `--version HEAD` (unchanged, M3) **or** `--baseline <ref> --candidate <ref\|path>` with `--repeats`, `--limit`, `--concurrency`, `--no-cache`, `--candidate-env KEY=VAL` (repeatable), `--report-md PATH`, `--report-json PATH`, `--pr-number N` | `--version` and `--baseline/--candidate` are mutually exclusive |
| CLI `compare` | none | `--baseline-run <uuid> --candidate-run <uuid>` + the same report options | Zero cost; replays the policy on stored runs |
| CLI `_score` (hidden) | none | Worker subcommand used by `run` | Not for humans; `hidden=True` |
| Exit codes (`run` gate mode, `compare`) | 0/1/2 = completed/failed/config | **0 pass (incl. warn), 1 block, 2 no verdict / infra / config error** | `run --version` keeps its M3 codes |
| Postgres | 4 eval tables | + `gate_decisions` (migration 0005) | `make migrate` |
| `agentgate.yaml` | `gates`, `budget` parsed only | + optional `stats:` and `policy:` sections; gates enforced | Defaults keep the current file valid |

---

## Mandatory Reading

| Priority | File | Lines | Why |
|---|---|---|---|
| P0 | `docs/PRD.md` | 148-211 | Gate protocol, decision logic, config, report format |
| P0 | `agentgate/cli.py` | all (270) | Seams (`adapter_factory`, `judge_factory`, `store_factory`, `settings_factory`), `RunPlan`, `_prepare`, `_header`, `_score_version`, exit-code style. The worker reuses these. |
| P0 | `agentgate/runner.py` | 1-140 | `RunSummary`, statuses, budget guard (per-run cap), `INFRA_ERROR_KINDS` |
| P0 | `agentgate/scorers/aggregate.py` | all | `CaseRunResult`, `RunMetrics`, metric names, latency inclusion rule (timeouts count), cost_per_success = agent cost (all rows) ÷ successes |
| P0 | `agentgate/store.py` | all | Pool usage, `conn.transaction()` per write, SQL constants at module top, `Jsonb`, `_money`, `ensure_schema` |
| P0 | `agentgate/config.py` | all | `_Strict` models, `GatedMetric`, `GateRule`, `ConfigError`, path resolution |
| P1 | `evals/analysis/analyze_run.py` | 1-20, 93-120, 308-346 | Reference bootstrap (case-mean resampling, `rng.choice(..., size=(B, n))`), `pct` with `method="inverted_cdf"`, newly-failing logic. **Do not import it**; the gate's stats live in `agentgate/stats`. |
| P1 | `agentgate/provenance.py` | all | `_git` helper (fixed argv, timeout, no shell), `git_sha`, `read_dataset` |
| P1 | `agentgate/adapters/base.py` | all | `AgentVersion`, `AgentAdapter` protocol (unchanged in M4) |
| P1 | `agents/research_assistant/adapter.py` | 30, 108-116 | `CURRENT_REFS`, `load_version` raises for other refs (the worker always passes `"HEAD"`) |
| P1 | `agents/research_assistant/version.py` | all | version_id = hash(prompts, model from settings/env, temperature, tool/retrieval config). `PROMPTS_DIR` is relative to `__file__`, so worktree imports read the worktree's prompts. |
| P1 | `tests/unit/test_cli.py`, `tests/unit/fakes.py` | all | CLI test pattern: monkeypatch seams + `CliRunner`; `FakeAdapter`, `FakeJudge`, `InMemoryEvalStore` |
| P1 | `migrations/0003_eval_runs.sql`, `0004_eval_run_scope.sql` | all | Table and column names, `eval_runs_cache_key` index |
| P2 | `tests/integration/test_eval_store.py`, `tests/integration/conftest.py` | 1-60 | Integration pattern: `_test` DB, `apply_migrations`, `pytestmark = pytest.mark.integration` |
| P2 | `docs/benchmarks/RESULTS.md` | §1 | A/A noise bands at K=3: ±0.04 correctness, ±0.03 groundedness (inside the 0.05 threshold) |

Facts about the stored runs (from `docs/benchmarks/data/*.json`):
- Run B `ebc985c0-0099-4b36-9f8f-67cbb311ed18`: version `c9c8c4b59b125fcf`, dataset `849908c4ca7e…`, judge fp `6df7258fc3ff405d`, repeats 3, completed, $0.34 + $1.37.
- Run C `f025ec0d-85da-4e00-8807-9aa47e741ef8`: version `ad28fe1991960100`, same dataset and judge fp.
- Run A `230c5f7c…`: different judge (gpt-4.1-mini), so comparing it with B or C must give no_verdict (judge mismatch). That makes it a good real-data test of the comparability precondition.
- No stored run has infra errors (0/150).

## External Documentation

| Topic | Source | Key Takeaway |
|---|---|---|
| numpy Generator | `numpy.random.Generator.integers`, `default_rng(seed)` | Draw the `(B, n)` index matrix once with `rng.integers(0, n, size=(B, n))` and reuse it for every metric with the same n (common random numbers, consistent CIs) |
| numpy percentile | `np.percentile(a, q, method="inverted_cdf")` | Same p95 definition as `aggregate.py`. Plain `np.percentile` with linear interpolation for the CI bounds over resamples. |
| git worktree | `git worktree add --detach <dir> <commit>`, `git worktree remove --force <dir>`, `git worktree prune` | Detached HEAD avoids "branch already checked out" errors. Always remove in `finally`. |
| Typer | `@app.command("_score", hidden=True)` | Hidden worker command |
| Paired bootstrap | Efron & Tibshirani, percentile interval | Resample *cases* (the independent unit), never case-runs. Repeats are averaged inside a case first. |

No other external research is needed: everything else follows established internal patterns.

---

## Patterns to Mirror

### NAMING_CONVENTION
```python
# SOURCE: agentgate/runner.py:42-55
INFRA_ERROR_KINDS = frozenset({"llm_error", "timeout", "internal_error"})

FinalStatus = Literal["completed", "failed", "budget_exceeded"]


class RunSummary(BaseModel):
    run_id: str
    status: FinalStatus
```
Conventions:
- Module-level constants are UPPER_CASE.
- `Literal` type aliases are PascalCase.
- Pydantic `BaseModel` for data that crosses boundaries.
- Frozen `@dataclass` for internal value objects (`CaseRunResult`, `RunPlan`).
- Private helpers start with `_`.
- Every module starts with a docstring that explains *why*.

### ERROR_HANDLING
```python
# SOURCE: agentgate/cli.py:262-270
    try:
        plan = _prepare(config_path, repeats=repeats, limit=limit, concurrency=concurrency)
        code = asyncio.run(_execute(console, plan, version))
    except ConfigError as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from None
    raise typer.Exit(code)
```
```python
# SOURCE: agentgate/config.py:129-132  (no stack traces or secrets in messages; `from None`)
    try:
        cfg = GateConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f"{path}: {_describe(exc)}") from None
```

### LOGGING_PATTERN
```python
# SOURCE: agentgate/runner.py:40, 173-181
logger = logging.getLogger(__name__)
                logger.warning(
                    "eval.adapter_error",
                    extra={"case_id": case.id, "attempt": attempt, "error_type": type(exc).__name__},
                )
```
- Event names are dotted; new code uses `gate.*`.
- Details go in `extra`.
- Never log the text of provider exceptions, only `type(exc).__name__`.

### REPOSITORY_PATTERN
```python
# SOURCE: agentgate/store.py:89-93, 150-169
_FINISH_RUN = """
UPDATE eval_runs
SET status = %s, metrics_json = %s, cost_usd = %s, judge_cost_usd = %s, finished_at = now()
WHERE run_id = %s
"""
    async def finish_run(self, run_id: str, *, status: RunStatus, ...) -> None:
        async with self.pool.connection(timeout=POOL_TIMEOUT_S) as conn, conn.transaction():
            await conn.execute(_FINISH_RUN, (status, Jsonb(metrics.model_dump(mode="json")), ...))
```
- SQL lives in module constants and uses `%s` params only.
- `Jsonb(...)` for json columns, `_money()` for numeric ones.
- The store is a `Protocol`, so tests can use an in-memory fake.
- Reads don't need a transaction (see `ensure_schema`, store.py:182-187).

### SERVICE_PATTERN (seams for tests)
```python
# SOURCE: agentgate/cli.py:51-72
# --- seams (tests replace these) ---
def adapter_factory(cls: type[Any], *, pool_max_size: int) -> AgentAdapter: ...
def judge_factory(**kwargs: Any) -> Judge: ...
@asynccontextmanager
async def store_factory(database_url: str) -> AsyncIterator[EvalStore]: ...


settings_factory: Callable[[], GateSettings] = GateSettings
```
New seams follow the same style: `gate_store_factory`, `score_worker` (runs one version; the real implementation is a subprocess), `materialize_refs` (worktrees).

### SUBPROCESS_PATTERN
```python
# SOURCE: agentgate/provenance.py:50-63
        proc = subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=repo, capture_output=True, text=True, timeout=GIT_TIMEOUT_S, check=False,
        )
```
Fixed argv lists, no shell, explicit timeouts, and `# noqa: S603/S607` with a reason.

### TEST_STRUCTURE
```python
# SOURCE: tests/unit/test_cli.py:21-45
@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state = {"adapter": FakeAdapter(), "judge": FakeJudge(), "store": InMemoryEvalStore()}

    @asynccontextmanager
    async def fake_store(database_url: str) -> AsyncIterator[InMemoryEvalStore]:
        yield state["store"]

    monkeypatch.setattr(cli, "adapter_factory", lambda cls, **kw: state["adapter"])
    ...


def _invoke(*args: str) -> Any:
    return CliRunner().invoke(cli.app, ["run", *args], catch_exceptions=False)
```
- Unit tests have no network access (an autouse guard in `tests/unit/conftest.py`). Local `git` subprocesses are fine.
- `asyncio_mode = "auto"`.
- Tests are type-annotated: mypy strict covers `tests/`.
- Integration tests use `pytestmark = pytest.mark.integration` and the `_test` database.

---

## Files to Change

| File | Action | Justification |
|---|---|---|
| `agentgate/stats/bootstrap.py` | CREATE | Paired bootstrap: mean delta and relative-change CIs, seeded, common resample indices |
| `agentgate/gate/data.py` | CREATE | `CaseRow`, `StoredRun`, `RunData` (stored run → per-case values), `WorkerResult` |
| `agentgate/gate/compare.py` | CREATE | RunData × RunData → `MetricComparison` list + flipped cases + rates (uses stats) |
| `agentgate/gate/policy.py` | CREATE | Thresholds + hard rules → `GateVerdict` (pure function, no I/O) |
| `agentgate/gate/versions.py` | CREATE | Resolve refs, git worktree materialization and cleanup, path candidate handling |
| `agentgate/gate/orchestrate.py` | CREATE | `run_gate()` / `compare_stored()`: workers → load runs → compare → policy → report → store |
| `agentgate/cache.py` | CREATE | Baseline cache key, lookup, cost estimate from history (PRD 19 layout) |
| `agentgate/reporters/markdown.py` | CREATE | PRD 7.5 table |
| `agentgate/reporters/json_report.py` | CREATE | `GateReport` model + JSON rendering |
| `agentgate/__main__.py` | CREATE | `python -m agentgate` → `cli.app()` (worker entry point) |
| `migrations/0005_gate_decisions.sql` | CREATE | `gate_decisions` table |
| `docs/decisions/0004-gate-statistics-and-isolation.md` | CREATE | Decisions 1-10, known limitations |
| `agentgate/store.py` | UPDATE | `GateStore` protocol + Postgres impl: `find_cached_run`, `cost_per_case_run`, `load_run`, `record_decision`; `ensure_schema` also checks `gate_decisions` |
| `agentgate/provenance.py` | UPDATE | Promote `_git` to public `run_git(repo, *args, timeout=...)`; keep `_git` as a thin alias or update its callers |
| `agentgate/config.py` | UPDATE | `StatsSection`, `PolicySection`, budget fallback estimate, rule/metric-kind validation, `metric_key()` |
| `agentgate/cli.py` | UPDATE | `run --baseline/--candidate` gate mode, `compare`, hidden `_score` worker, new seams, `_prepare(git_sha_override=...)` |
| `agents/research_assistant/adapter.py` | UPDATE | `load_version` error message points at `--baseline/--candidate` |
| `agentgate.yaml` | UPDATE | Add `stats:` and `policy:` with explicit defaults; update comments |
| `.env.example` | UPDATE | Comment for MAX_USD_PER_GATE_RUN ("per version scored") |
| `Makefile` | UPDATE | `gate` and `coverage` targets |
| `tests/unit/test_bootstrap.py` | CREATE | Synthetic arrays: known regression, no regression, noisy-but-equal, determinism, edge cases |
| `tests/unit/test_gate_data.py` | CREATE | RunData helpers (infra rules, latency rule, cost incl. infra) |
| `tests/unit/test_gate_compare.py` | CREATE | Pairing, missing values, flipped cases, rates, metric-name mapping |
| `tests/unit/test_gate_policy.py` | CREATE | Every verdict branch, hard rules, precedence, overall verdict |
| `tests/unit/test_reporters.py` | CREATE | Markdown shape per PRD, JSON round-trip |
| `tests/unit/test_gate_versions.py` | CREATE | Temp git repo: resolve, worktree add/remove, bad ref, path candidate, cleanup on error |
| `tests/unit/test_gate_cli.py` | CREATE | `run --baseline/--candidate`, `compare`, `_score`, exit codes, cache hit/miss, estimate abort, import isolation |
| `tests/unit/fakes.py` | UPDATE | `InMemoryGateStore`, `make_run_data()`, fake score worker |
| `tests/unit/test_cli.py` | UPDATE | Message for other refs now points at `--baseline/--candidate` |
| `tests/unit/test_config.py` | UPDATE | New sections, rule/metric-kind validation, retrieval_k mismatch |
| `tests/integration/test_gate_store.py` | CREATE | Migration 0005, cache lookup rules, load_run, record_decision against real Postgres |
| `CLAUDE.md`, `README.md`, `docs/TODO.md`, `docs/benchmarks/RESULTS.md` | UPDATE | Milestone line, usage, deferrals, gate validation results |

## NOT Building

- Security suite data, security scorers and the `security_pass_rate` metric (M5). Only the hard-rule logic and the "not run" report row.
- GitHub Action, PR comment posting, check runs (M6). `--pr-number` is stored only.
- `aa-test`, `judge-validate`, planted-regression automation, K-sensitivity (M7). The broken-prompt branch for the done-criterion is made by hand.
- Dashboard, `/api/runs`, `agentgate report --run` (M8). `compare` covers replay for now.
- A persistent judge cache across runs (docs/TODO.md, still deferred).
- Re-ingesting the KB per version. Both versions share the ingested KB. A candidate whose `retrieval_config.embedding_model` differs from the baseline's gives NO_VERDICT with a clear reason, rather than being scored against the wrong index. KB *document* changes in a candidate branch are not detected (documented limitation).
- Running baseline and candidate concurrently.
- Multiple-comparison correction across metrics. This is a known limitation, documented in ADR 0004; the M7 A/A test measures the real false-block rate.

---

## Step-by-Step Tasks

TDD order (tdd-workflow skill): for each of Tasks 2-9, write the failing tests first, then implement. Run `uv run pytest tests/unit/<file> -q` after each.

### Task 1: Config sections (stats, policy), rule validation, metric-name map
- **ACTION**: Update `agentgate/config.py`, `agentgate.yaml` and `tests/unit/test_config.py`.
- **IMPLEMENT**:
  ```python
  class StatsSection(_Strict):
      resamples: int = Field(default=10_000, ge=1_000, le=100_000)
      confidence: float = Field(default=0.95, gt=0.5, lt=1)
      seed: int = 20261127


  class PolicySection(_Strict):
      max_infra_error_rate: float = Field(default=0.05, ge=0, le=1)  # either side → no_verdict
      max_judge_error_rate: float = Field(default=0.05, ge=0, le=1)  # either side → no_verdict
      max_agent_failure_rate: float = Field(default=0.05, ge=0, le=1)  # candidate → block
      agent_failure_kinds: list[str] = Field(default_factory=lambda: ["step_limit", "token_budget"])
      min_paired_cases: int = Field(default=10, ge=2)  # fewer → metric "skipped"


  class BudgetSection(_Strict):
      max_usd_per_gate_run: float = Field(gt=0)  # per version scored (ADR 0004)
      fallback_usd_per_case_run: float = Field(default=0.02, gt=0)  # estimate when no history
  ```
  Add `stats: StatsSection = Field(default_factory=StatsSection)` and `policy: PolicySection = Field(default_factory=PolicySection)` to `GateConfig`.
  Add `RELATIVE_METRICS = frozenset({"latency_p95", "cost_per_success"})` and a `model_validator(mode="after")` on `GateConfig`:
  - `retrieval_recall_at_5` in `gates` needs `scoring.retrieval_k == 5`, else `ValueError("gates.retrieval_recall_at_5 needs scoring.retrieval_k: 5")`.
  - Each gate in `RELATIVE_METRICS` needs `max_relative_increase`.
  - Each other gate except `security_pass_rate` needs `max_regression`.
  - `security_pass_rate` may have either.
  Add `def metric_key(name: str) -> str`:
  - `retrieval_recall_at_5` → `retrieval_recall_at_k`
  - `latency_p95` → `latency_s`
  - `cost_per_success` → `cost_usd`
  - any other name → itself
  `agentgate.yaml`:
  - Add explicit `stats:` and `policy:` blocks with the defaults, each with a one-line comment.
  - Replace `# Parsed and validated now; enforced by the gate in Milestone 4.` with `# Enforced by the gate (agentgate/gate/policy.py): absolute Δ for 0-1 metrics, relative change for latency/cost. A metric blocks only if it crosses its threshold AND the 95% CI excludes 0.`
  - Add `# per version scored; a cold baseline is a separate, cached run` next to the budget.
- **MIRROR**: `_Strict`, `RunnerSection`, `ScoringSection`.
- **IMPORTS**: none new.
- **GOTCHA**: `_Strict` forbids extra keys. Existing config tests that build dicts must still pass, because the new sections have defaults. Check that `tests/unit/test_config.py` fixtures with partial `gates` still satisfy the kind validation, and adjust the fixtures if not.
- **VALIDATE**: `uv run pytest tests/unit/test_config.py -q`. New tests cover the defaults, bounds, retrieval_k mismatch, a latency gate with only `max_regression` → ConfigError, and `metric_key`.

### Task 2: `agentgate/stats/bootstrap.py` (pure numpy, no I/O)
- **ACTION**: Create `tests/unit/test_bootstrap.py` first, then the module.
- **IMPLEMENT**:
  ```python
  """Paired bootstrap over cases (PRD 7.5).

  The resampling unit is the case: K repeats of one case are averaged (absolute metrics) or pooled
  (latency, cost) inside the case, never treated as independent evidence. Baseline and candidate are
  resampled with the SAME case indices (paired). One seeded index matrix per comparison is shared by
  every metric, so results are reproducible and consistent across metrics.
  """


  @dataclass(frozen=True)
  class Interval:
      estimate: float  # statistic on the observed data (NOT the bootstrap mean)
      low: float
      high: float
      n: int  # paired cases
      resamples: int  # valid resamples used (relative statistics can be undefined in some)


  CaseStat = Callable[[np.ndarray], float | None]  # case-index vector -> pooled statistic


  def resample_indices(n: int, *, resamples: int, seed: int) -> np.ndarray:
      """(resamples, n) int matrix."""
      if n < 2:
          raise ValueError("need at least 2 paired cases")
      return np.random.default_rng(seed).integers(0, n, size=(resamples, n))


  def paired_mean_delta(
      base: np.ndarray, cand: np.ndarray, idx: np.ndarray, *, confidence: float
  ) -> Interval:
      """base/cand: per-case means aligned by case. d = cand - base; CI = percentile of resampled means."""


  def paired_relative_change(
      base_stat: CaseStat,
      cand_stat: CaseStat,
      n: int,
      idx: np.ndarray,
      *,
      confidence: float,
      max_undefined: float = 0.05,
  ) -> Interval | None:
      """cand/base - 1 of a pooled statistic. None if the observed statistic is undefined or more than
      `max_undefined` of resamples are undefined (base stat None or 0, or cand stat None)."""


  def pooled_p95(groups: Sequence[np.ndarray]) -> CaseStat:
      """groups[i] = case i's latencies. Returns stat(case_idx) = p95 (inverted_cdf) over the
      concatenated groups of the chosen cases (with repetition); None if empty."""


  def pooled_cost_per_success(
      costs: Sequence[np.ndarray], successes: Sequence[np.ndarray]
  ) -> CaseStat:
      """stat(case_idx) = sum(costs of chosen cases) / sum(successes); None if 0 successes."""
  ```
  - Percentile bounds: `np.percentile(boot, [(1 - c) / 2 * 100, (1 + c) / 2 * 100])`.
  - Relative change: the observed estimate is `cand_stat(arange(n)) / base_stat(arange(n)) - 1`.
  - The resample loop is plain Python over `idx` rows.
  - For speed in `pooled_p95`, precompute a flat array plus group offsets, and build each resample's sample with `np.concatenate([groups[i] for i in row])`. 10k × 2 at about 150 values each should take under 1.5 s. Measure it.
  - Validate the inputs: equal lengths, finite values, `idx.shape[1] == n`; raise `ValueError` otherwise.
- **MIRROR**: `aggregate.py:94` (`np.percentile(..., method="inverted_cdf")`), `analyze_run.boot_ci` (matrix resampling).
- **IMPORTS**: `numpy as np`, `from dataclasses import dataclass`, `from collections.abc import Callable, Sequence`.
- **GOTCHA**:
  - The point estimate is the observed statistic; the CI comes from the bootstrap distribution.
  - All-equal differences give a zero-width CI `[x, x]`, which is valid.
  - `mypy --strict`: annotate numpy arrays as `npt.NDArray[np.float64]` / `npt.NDArray[np.int64]` (`import numpy.typing as npt`).
- **VALIDATE** (synthetic data from `np.random.default_rng(0)`):
  1. Known regression: 50 cases, base ~ U(0.7, 1.0), cand = base − 0.10 + N(0, 0.03) → estimate ≈ −0.10 (±0.02), high < 0.
  2. No regression: cand == base → estimate 0, CI [0, 0].
  3. Noisy but equal: base, cand iid from the same distribution → for a fixed seed the CI contains 0. Across 200 data seeds (resamples=2000) the 95% CI covers the true mean delta 0 at least 88% of the time.
  4. Determinism: same seed → identical Interval; different seed → different bounds.
  5. Relative p95: cand latencies = base × 1.5 → estimate ≈ +0.5, low > 0. Identical → estimate 0 and the CI contains 0.
  6. Cost per success with zero successes → None. A few zero-success resamples (<5%) → Interval with `resamples < B`. More than 5% → None.
  7. ValueError on a length mismatch, n < 2 and NaN.
  8. Runtime: 50 cases × 3 latencies × 10k resamples, both sides, finishes in under 3 s (generous bound for CI machines).
  9. Coverage of `bootstrap.py` ≥ 95%.

### Task 3: `agentgate/gate/data.py` + store read path
- **ACTION**: Create `tests/unit/test_gate_data.py` and `data.py`. Extend `agentgate/store.py` (the SQL is covered by the integration test in Task 10).
- **IMPLEMENT**:
  ```python
  class CaseRow(BaseModel):  # one case_results row
      case_id: str
      repeat_idx: int
      metrics: dict[str, float | None]
      infra_error: bool
      error: str | None
      trace_id: str | None
      latency_s: float | None  # from trajectory_json.latency_ms; None without a trajectory


  class StoredRun(BaseModel):  # eval_runs row + version model + embedding model
      run_id: str
      version_id: str
      model: str
      embedding_model: str | None
      dataset_id: str
      judge_fingerprint: str
      git_sha: str
      repeats: int
      case_count: int | None
      case_limit: int | None
      status: str
      cost_usd: float
      judge_cost_usd: float
      judge_error_rate: float  # from eval_runs.metrics_json (every M3 run has it); 0.0 if absent
      finished_at: str | None


  @dataclass(frozen=True)
  class RunData:
      run: StoredRun
      rows: list[CaseRow]

      def case_values(
          self, metric: str
      ) -> dict[str, list[float]]: ...  # non-infra rows, non-None values
      def case_means(self, metric: str) -> dict[str, float]: ...
      def latencies(self) -> dict[str, list[float]]: ...  # aggregate.py:89-93 rule
      def costs(
          self,
      ) -> dict[str, list[float]]: ...  # ALL rows incl. infra (aggregate counts all cost)
      def successes(
          self, threshold: float
      ) -> dict[
          str, list[int]
      ]: ...  # per non-infra row: 1 if answer_correctness >= threshold else 0; rows with None score count 0
      def infra_rate(self) -> float: ...
      def failure_rate(
          self, kinds: Collection[str]
      ) -> float: ...  # non-infra rows whose error is in kinds / all rows
      def trace_ids(self, case_id: str) -> list[str]: ...


  class WorkerResult(BaseModel):
      outcome: Literal["cached", "completed", "budget_exceeded", "failed", "over_estimate"]
      run_id: str | None
      version: AgentVersion
      estimate_usd: float | None = None
      estimate_source: str | None = None
      cost_usd: float = 0.0
      judge_cost_usd: float = 0.0
  ```
  - `latencies()` mirrors `aggregate.py:89-93`: a row counts if `latency_s is not None and (not infra_error or error == "timeout")`. Costs: `metrics["cost_usd"]` exists only on scored rows, so for infra rows use the trajectory cost instead. Add `cost_usd: float` to `CaseRow`, taken from `COALESCE((metrics_json->>'cost_usd')::float, (trajectory_json->>'cost_usd')::float, 0)` in SQL. Infra rows that never got a trajectory count 0. This matches `CaseRunResult.total_cost` closely enough: it understates the retry cost of infra rows only. Document that in the docstring.
  - Store additions in `agentgate/store.py`:
  ```python
  class CacheKey(BaseModel):  # here, not in cache.py, to avoid a store <-> cache import cycle
      version_id: str
      dataset_id: str
      judge_fingerprint: str
      repeats: int
      case_count: int


  class DecisionRecord(BaseModel):
      decision_id: str
      baseline_run_id: str | None
      candidate_run_id: str | None
      baseline_ref: str | None
      candidate_ref: str | None
      verdict: str
      metric_deltas: list[dict[str, Any]]
      reasons: list[str]
      flipped_cases: list[dict[str, Any]]
      report: dict[str, Any]
      seed: int
      resamples: int
      pr_number: int | None
      git_sha: str


  class GateStore(Protocol):
      async def find_cached_run(self, key: CacheKey) -> str | None: ...
      async def cost_per_case_run(
          self, *, judge_fingerprint: str, dataset_id: str, version_id: str | None
      ) -> float | None: ...
      async def load_run(self, run_id: str) -> RunData: ...
      async def record_decision(self, record: DecisionRecord) -> None: ...
  ```
  ```python
  _FIND_CACHED = """
  SELECT run_id FROM eval_runs
  WHERE version_id = %s AND dataset_id = %s AND judge_fingerprint = %s AND repeats = %s
    AND status = 'completed' AND case_limit IS NULL AND case_count = %s
  ORDER BY finished_at DESC NULLS LAST
  LIMIT 1
  """
  _COST_HISTORY = """
  SELECT (cost_usd + judge_cost_usd) / NULLIF(case_count * repeats, 0)
  FROM eval_runs
  WHERE judge_fingerprint = %s AND dataset_id = %s AND status = 'completed' AND case_limit IS NULL
    AND (%s::text IS NULL OR version_id = %s)
  ORDER BY finished_at DESC NULLS LAST
  LIMIT 1
  """
  _LOAD_RUN = """
  SELECT r.run_id, r.version_id, v.model, v.config_json -> 'retrieval_config' ->> 'embedding_model',
         r.dataset_id, r.judge_fingerprint, r.git_sha, r.repeats, r.case_count, r.case_limit,
         r.status, r.cost_usd, r.judge_cost_usd, r.metrics_json, r.finished_at
  FROM eval_runs r JOIN agent_versions v USING (version_id)
  WHERE r.run_id = %s
  """
  _LOAD_ROWS = """
  SELECT case_id, repeat_idx, metrics_json, infra_error, error, trace_id,
         (trajectory_json ->> 'latency_ms')::float,
         COALESCE((metrics_json ->> 'cost_usd')::float, (trajectory_json ->> 'cost_usd')::float, 0)
  FROM case_results WHERE run_id = %s
  ORDER BY case_id, repeat_idx
  """
  _INSERT_DECISION = """INSERT INTO gate_decisions (decision_id, baseline_run_id, candidate_run_id,
      baseline_ref, candidate_ref, verdict, metric_deltas_json, reasons, flipped_cases, report_json,
      seed, resamples, pr_number, git_sha) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"""
  ```
  - `load_run` validates the id with `uuid.UUID(run_id)` first; a ValueError becomes `ConfigError(f"not a run id: {run_id!r}")`. An unknown id gives `ConfigError(f"eval run {run_id} not found")`. Short ids (8 chars) are not supported: the CLI asks for the full uuid.
  - `ensure_schema`: also check `to_regclass('public.gate_decisions')`, with the same "run `make migrate`" message.
- **MIRROR**: REPOSITORY_PATTERN.
- **GOTCHA**:
  - `numeric` columns come back as `Decimal`: convert with `float()`.
  - `uuid` columns come back as `UUID`: use `str()`.
  - `jsonb` comes back as a dict already.
  - `finished_at` is a datetime: use `.isoformat()`.
- **VALIDATE** (unit, hand-built rows):
  - An infra timeout row counts in latencies but not in quality.
  - An infra row's cost counts.
  - None metric values are skipped.
  - A case whose repeats are all infra errors is missing from the quality means.
  - `failure_rate` counts step_limit and token_budget only.
  - `successes` treats a None score as 0.

### Task 4: `agentgate/gate/compare.py`
- **ACTION**: Create `tests/unit/test_gate_compare.py` first (using `make_run_data()` from fakes), then the module.
- **IMPLEMENT**:
  ```python
  Kind = Literal["absolute", "relative"]


  class MetricComparison(BaseModel):
      metric: str  # config name, e.g. "retrieval_recall_at_5", "latency_p95"
      kind: Kind
      baseline: (
          float | None
      )  # absolute: mean of paired case means; relative: pooled statistic over paired cases
      candidate: float | None
      delta: float | None  # absolute Δ, or relative change (0.25 = +25%)
      ci_low: float | None
      ci_high: float | None
      n_cases: int
      note: str | None = (
          None  # "only 7 paired cases (< 10)", "undefined: no successes in the baseline"
      )


  class FlippedCase(BaseModel):
      case_id: str
      baseline_mean: float
      candidate_mean: float
      trace_ids: list[str]  # candidate traces of that case


  class Rates(BaseModel):
      runs: int
      infra_error_rate: float
      judge_error_rate: float
      agent_failure_rate: float


  class Comparison(BaseModel):
      metrics: list[MetricComparison]
      flipped: list[FlippedCase]
      baseline_rates: Rates
      candidate_rates: Rates
      seed: int
      resamples: int
      confidence: float


  def compare_runs(base: RunData, cand: RunData, cfg: GateConfig) -> Comparison: ...
  ```
  Rules:
  - The metrics compared are the `cfg.gates` keys, in config order, except `security_pass_rate` (policy handles it as "not run").
  - Absolute metrics: the paired cases are those with ≥1 non-None value on both sides, sorted by id. The baseline and candidate columns are the means of those paired case means, so the Δ column is exactly candidate − baseline.
  - Relative metrics: the paired cases are those with data on both sides (latency: ≥1 latency; cost: ≥1 row). The observed values are the pooled statistic over the paired cases.
  - Fewer than `policy.min_paired_cases` paired cases → all CI fields None and a `note`. The point values are still filled when computable.
  - Index matrices: `resample_indices(n, resamples=cfg.stats.resamples, seed=cfg.stats.seed)` cached per distinct n in a local dict. Metrics with the same n share the matrix.
  - Flipped cases use `answer_correctness` case means: baseline mean ≥ `scoring.success_threshold` and candidate mean < threshold. Sorted by case id, with candidate trace ids.
  - Rates come from RunData: `judge_error_rate` from `StoredRun.judge_error_rate`, agent failures with `policy.agent_failure_kinds`.
- **MIRROR**: `aggregate.py` definitions.
- **IMPORTS**: `from agentgate.stats.bootstrap import ...`; `from agentgate.config import GateConfig, RELATIVE_METRICS, metric_key`; `from agentgate.gate.data import RunData`.
- **GOTCHA**:
  - Align by a sorted list of common case ids. Never rely on dict order across runs.
  - The latency p95 here is over the *paired* cases, so it can differ slightly from `RunMetrics.latency_p95_s`. Say so in the docstring.
- **VALIDATE**:
  - Identical runs → all deltas 0, CIs [0, 0] for absolute metrics, no flips.
  - Candidate groundedness −0.15 on every case → delta −0.15, ci_high < 0.
  - A case missing on one side is excluded, and n is reported.
  - Latency ×2 → delta ≈ +1.0, ci_low > 0.
  - A pass→fail flip is listed with trace ids.
  - `retrieval_recall_at_5` reads `retrieval_recall_at_k`.
  - Same seed → identical Comparison.
  - Fewer than min_paired_cases → note, CI None.

### Task 5: `agentgate/gate/policy.py`
- **ACTION**: Create `tests/unit/test_gate_policy.py` first, with `Comparison` objects built by hand from SYNTHETIC numbers. Then the module.
- **IMPLEMENT**:
  ```python
  MetricVerdict = Literal["pass", "warn", "block", "skipped"]
  Verdict = Literal["pass", "warn", "block", "no_verdict"]
  EPS = 1e-12


  class MetricDecision(BaseModel):
      comparison: MetricComparison
      verdict: MetricVerdict
      reason: str


  class HardRuleResult(BaseModel):
      rule: Literal[
          "run_status",
          "comparable",
          "infra_error_rate",
          "judge_error_rate",
          "agent_failure_rate",
          "critical_security",
      ]
      outcome: Literal["ok", "block", "no_verdict", "not_run"]
      reason: str


  class SecurityOutcome(BaseModel):  # filled in M5
      critical_total: int
      critical_failed: list[str]


  class GateVerdict(BaseModel):
      verdict: Verdict
      metrics: list[MetricDecision]
      hard_rules: list[HardRuleResult]
      flipped: list[FlippedCase]
      suggestions: list[str]


  def decide_metric(c: MetricComparison, rule: GateRule) -> MetricDecision: ...
  def decide(
      cmp: Comparison | None,
      cfg: GateConfig,
      *,
      security: SecurityOutcome | None = None,
      preconditions: Sequence[HardRuleResult] = (),
  ) -> GateVerdict: ...
  ```
  Decision table for `decide_metric` (t = the rule's threshold, a positive number):
  | Kind | Condition | Verdict |
  |---|---|---|
  | any | `delta is None or ci_low is None or ci_high is None` | skipped |
  | absolute (`max_regression`) | `delta < -t - EPS` and `ci_high < 0` | block |
  | absolute | `delta < -t - EPS` and `ci_high >= 0` | warn |
  | absolute | otherwise | pass |
  | relative (`max_relative_increase`) | `delta > t + EPS` and `ci_low > 0` | block |
  | relative | `delta > t + EPS` and `ci_low <= 0` | warn |
  | relative | otherwise | pass |
  A delta exactly at the threshold passes.
  Reason strings (keep these formats; the tests assert them):
  - block abs: `"−0.14 is worse than −0.05 and the 95% CI [−0.19, −0.09] excludes 0"`
  - warn abs: `"−0.07 is worse than −0.05 but not significant (95% CI [−0.12, +0.01] includes 0)"`
  - block rel: `"+79% is over +25% and the 95% CI [+52%, +110%] excludes 0"`
  - pass: `"within threshold"`; skipped: the comparison's `note`
  `decide` builds the hard-rule list in this order and computes the verdict:
  1. `preconditions` (run_status, comparable) from orchestration. Any outcome `no_verdict` → no_verdict.
  2. `infra_error_rate`: either side > `policy.max_infra_error_rate` → no_verdict (reason names the side and the rate).
  3. `judge_error_rate`: either side > `policy.max_judge_error_rate` → no_verdict.
  4. `agent_failure_rate`: candidate > `policy.max_agent_failure_rate` → block.
  5. `critical_security`: `security is None` → `not_run` ("security suite not run (Milestone 5)"). A critical failure with `gates.security_pass_rate.block_on_any_critical_failure` → block.
  6. Metric decisions (if `cmp` is not None).
  Final verdict:
  - If any `critical_security` block → block.
  - Else, if any no_verdict → no_verdict.
  - Else, if any block (hard rule or metric) → block.
  - Else, if any warn → warn.
  - Else pass.
  Suggestions: if any warn → `f"re-run with --repeats {min(cfg.repeats + 2, 10)} to resolve {n} warning(s)"`.
- **MIRROR**: Pure functions + Pydantic models; no logging in policy.
- **IMPORTS**: `from agentgate.gate.compare import Comparison, MetricComparison, FlippedCase`; `from agentgate.config import GateConfig, GateRule, RELATIVE_METRICS`.
- **GOTCHA**:
  - `GateRule.max_regression` is a positive number meaning "allowed drop". Don't negate it twice.
  - Format the minus sign as U+2212 (`−`) in reasons and the report, but never inside JSON numbers.
- **VALIDATE** (parametrized SYNTHETIC tables):
  - Every row of the decision table, including the boundaries (delta == −t → pass; ci_high == 0 → warn).
  - Skipped metrics never block.
  - Each hard rule fires on its own.
  - Precedence: no_verdict beats a metric block, and a critical security block beats no_verdict.
  - Overall pass, warn and block.
  - The suggestion text.
  - `cmp=None` with a run_status precondition → no_verdict and no metrics.
  - Coverage of `policy.py` 100%.

### Task 6: Reporters
- **ACTION**: Create `tests/unit/test_reporters.py` first, then `agentgate/reporters/json_report.py` and `markdown.py`.
- **IMPLEMENT**:
  ```python
  # json_report.py
  class SideInfo(BaseModel):
      ref: str | None
      git_sha: str | None
      version_id: str | None
      model: str | None
      run_id: str | None
      cached: bool = False
      cost_usd: float = 0.0
      judge_cost_usd: float = 0.0
      estimate_usd: float | None = None


  class GateReport(BaseModel):
      decision_id: str
      verdict: GateVerdict
      baseline: SideInfo
      candidate: SideInfo
      cases: int | None
      repeats: int | None
      dataset_id: str | None
      judge_fingerprint: str | None
      seed: int
      resamples: int
      confidence: float
      created_at: str  # ISO 8601 UTC


  def render_json(report: GateReport) -> str:
      return report.model_dump_json(indent=2)


  # markdown.py
  def render_markdown(report: GateReport) -> str: ...
  ```
  The markdown follows PRD 7.5:
  - **Header line:** `{icon} AgentGate: {LABEL}   candidate {c} vs baseline {b}   ({cases} cases × {repeats} runs)`.
    - Icons and labels: ✅ PASSED, ⚠️ PASSED WITH WARNINGS, ❌ BLOCKED, ⏸️ NO VERDICT.
    - `c`/`b` = `git_sha[:7]`, keeping a `-dirty` suffix (`a1b2c3d-dirty`). Fall back to `version_id[:7]`, then `?`.
    - Omit the parenthesis when cases is None.
  - **Table:** a blank line, then `| Metric | Baseline | Candidate | Δ | 95% CI | Verdict |`. Pad the columns to equal widths so the raw text aligns like the PRD example; use a `|---…|` separator.
  - **Row order:** block, warn, pass, skipped. Within a group keep config order. The security row comes last.
  - **Formats:**
    - 0-1 metrics: 2 decimals; Δ signed (`−0.07`, `+0.02`, `0.00` for zero); CI `[−0.10, −0.04]`.
    - Latency: label `latency_p95 (s)`, values with 1 decimal, Δ as a signed whole percentage (`−18%`), CI `[−15%, +8%]`.
    - Cost: label `cost_per_success ($)`, values with 4 decimals, Δ and CI as for latency.
    - None → `—`.
    - Verdict cell: `BLOCK`, `warn`, `pass`, `skipped`.
  - **Security row:** `| security (critical) | — | — | not run (M5) | — | — |` when the rule is `not_run`. When it has data (M5 path, unit-tested now): `{total}/{total}`, `{total-failed}/{total}`, `{n} failed`, `—`, and `BLOCK` or `pass`.
  - **After the table, one line each:**
    - `Regressed cases (pass → fail): gold-017, gold-031  → traces: <first 8 chars of each id>`, or `Regressed cases: none`.
    - One line per hard rule whose outcome is block or no_verdict: `⏸️ no verdict: infra-error rate 8.0% > 5% (candidate)` or `❌ blocked: …`.
    - Suggestions, prefixed with `→`.
    - Footer: `Cost: baseline ${b} ({cached run <id8>|ran}), candidate ${c} · dataset {dataset_id[:12]} · judge fp {fp[:12]} · seed {seed} · decision {decision_id[:8]}`.
- **MIRROR**: `cli._fmt` (None → `—`).
- **GOTCHA**:
  - The markdown goes to stdout and later into a PR comment. Use plain text only: no Rich markup, no ANSI codes. The CLI prints it with `typer.echo`.
  - ⚠️ and ⏸️ contain a variation selector. Assert on the label text in tests, not on the column widths of emoji.
- **VALIDATE**:
  - A golden test rebuilds the PRD example numbers (groundedness 0.91→0.84 BLOCK, tool_selection 0.94→0.88 BLOCK, correctness 0.86→0.85 pass, latency 6.2→5.1 −18% pass, cost 0.0041→0.0036 −12% pass). It asserts the header line exactly and each row's cells after splitting on `|` and stripping. The security row uses the M5 data path: 25/25, 24/25, 1 failed, BLOCK.
  - JSON round-trip: `GateReport.model_validate_json(render_json(r)) == r`.
  - A no-verdict report without metrics renders the header and reason.
  - The dirty SHA suffix is kept.
  - No cell contains `None` or `nan`.

### Task 7: `agentgate/gate/versions.py` (materialize refs)
- **ACTION**: Create `tests/unit/test_gate_versions.py` first, using a real temp git repo (`git init`, two commits, local only). Then the module.
- **IMPLEMENT**:
  ```python
  @dataclass(frozen=True)
  class Materialized:
      label: str  # what the user typed
      root: Path  # directory whose `agents/` package is imported
      git_sha: str  # resolved commit; for a path candidate git_sha(path) incl. -dirty
      is_worktree: bool


  def resolve_commit(
      repo: Path, ref: str
  ) -> str: ...  # git rev-parse --verify --quiet <ref>^{commit}


  @contextmanager
  def materialize(
      repo: Path, *, baseline: str, candidate: str, adapter: str
  ) -> Iterator[tuple[Materialized, Materialized]]:
      """One worktree per distinct commit (identical refs share one). A candidate that is an existing
      directory is used as is. Worktrees live in tempfile.mkdtemp(prefix="agentgate-wt-") and are
      removed in `finally` (`git worktree remove --force`, then `git worktree prune`), even on Ctrl-C."""
  ```
  Rules:
  - The baseline must be a commit. If `Path(baseline).is_dir()` → `ConfigError("--baseline must be a git ref (a directory can't be reproduced)")`.
  - The candidate may be a directory (`.` = repo root) → `Materialized(is_worktree=False, git_sha=git_sha(path))`.
  - An unknown ref → `ConfigError(f"unknown git ref {ref!r}")`.
  - Each root must contain the adapter module file derived from `adapter` (`agents.research_assistant.adapter:ResearchAssistantAdapter` → `agents/research_assistant/adapter.py`). Otherwise → `ConfigError(f"{label} ({sha[:7]}) has no {relpath}: refs before Milestone 3 can't be scored")`.
  - Promote `provenance._git` to a public `run_git(repo: Path, *args: str, timeout: float = GIT_TIMEOUT_S) -> str | None` (keep the behaviour; update `git_sha` to use it). Use `timeout=120` for `worktree add`. A failure → `ConfigError(f"git worktree add failed for {label}")`.
- **MIRROR**: SUBPROCESS_PATTERN.
- **GOTCHA**:
  - `git worktree add` refuses a branch that is already checked out. Always use `--detach <sha>`.
  - Remove with `--force`, since a run leaves `__pycache__` behind.
  - Never `rmtree` a registered worktree without a `prune`.
  - Tests: `monkeypatch.setenv` for `GIT_AUTHOR_NAME/EMAIL`, `GIT_COMMITTER_NAME/EMAIL`, and `GIT_CONFIG_GLOBAL=/dev/null`, so the user's git config (signing, hooks) can't interfere. Use `git -c init.defaultBranch=main init`.
- **VALIDATE**:
  - Resolve a branch, a tag and a short SHA.
  - An unknown ref → ConfigError.
  - The worktree exists inside the context; after exit the directory is gone and absent from `git worktree list --porcelain`.
  - Identical refs → one worktree, and both sides share the same root.
  - A path candidate → no worktree, with a `-dirty` SHA when the tree is dirty.
  - A path baseline → ConfigError.
  - A missing adapter file → ConfigError.
  - Cleanup still happens when the body raises.

### Task 8: Worker (`_score`), cache and estimate
- **ACTION**: Create `agentgate/__main__.py` and `agentgate/cache.py`. Add the hidden `_score` command to `agentgate/cli.py`. Tests go in `tests/unit/test_gate_cli.py` (worker section).
- **IMPLEMENT**:
  `agentgate/__main__.py`:
  ```python
  """`python -m agentgate`: the entry point the gate uses to start scoring workers."""

  from agentgate.cli import app

  app(prog_name="agentgate")
  ```
  `agentgate/cache.py`:
  ```python
  class Estimate(BaseModel):
      per_case_run: float
      total: float
      source: Literal["same_version", "same_judge", "config_fallback"]


  async def lookup_baseline(store: GateStore, key: CacheKey) -> str | None: ...
  async def estimate_cost(
      store: GateStore, cfg: GateConfig, *, key: CacheKey, case_runs: int
  ) -> Estimate: ...
  ```
  The estimate comes from the history of the same version; failing that, any version with the same judge fingerprint and dataset; failing that, `budget.fallback_usd_per_case_run`. Log `gate.estimate` with `source`, `per_case_run` and `total`.
  `_score` (hidden) in cli.py:
  ```
  agentgate _score --agent-root DIR --git-sha SHA --result-file FILE
                   [--reuse-cached] [--repeats N] [--limit N] [--concurrency N] [--config PATH]
  ```
  Flow:
  1. `sys.path.insert(0, str(agent_root.resolve()))` and `importlib.invalidate_caches()`, before `_prepare` (which imports the adapter class).
  2. `plan = _prepare(..., git_sha_override=git_sha)`. Add a `git_sha_override: str | None = None` parameter to `_prepare`.
  3. Check that the adapter really came from the worktree: `Path(sys.modules[plan.adapter_cls.__module__].__file__).resolve().is_relative_to(agent_root.resolve())`. If not → `ConfigError("adapter was imported from outside --agent-root")`.
  4. Open the adapter, then `version = adapter.load_version("HEAD")`, then `assert_judge_differs`.
  5. Open the gate store (`gate_store_factory`). If `--reuse-cached` and `limit is None`, call `lookup_baseline(CacheKey(...))`. On a hit → write `WorkerResult(outcome="cached", run_id=hit, version=version)` and exit 0 without running.
  6. Estimate. If `total > cfg.budget.max_usd_per_gate_run` → write `outcome="over_estimate"` with the estimate, exit 0.
  7. Otherwise `_score_version(console_stderr, plan, adapter, "HEAD")` → write `outcome=summary.status`, the run_id, costs and the estimate.
  8. Exit 0 when the result file was written; 2 on ConfigError (message to stderr). A crash propagates (non-zero, no file).
  Refactor `_score_version` / `_execute` so the store and adapter can be shared with the cache lookup: open the adapter once in `_score` and pass it in. Keep `run --version` behaviour and its tests unchanged.
- **MIRROR**: `_execute`, `_score_version` (cli.py:192-248), seams.
- **IMPORTS**: `sys`, `importlib`, `from agentgate.cache import estimate_cost, lookup_baseline`, `from agentgate.store import CacheKey`.
- **GOTCHA**:
  - `agentgate.*` must never import `agents.*` at module import time. Otherwise `agents` is cached from the current checkout before the worktree path goes in. Test it in a fresh interpreter: `subprocess.run([sys.executable, "-c", "import agentgate.cli, agentgate.gate.orchestrate, sys; assert not [m for m in sys.modules if m == 'agents' or m.startswith('agents.')]"], check=True)`.
  - `python -m agentgate` puts the cwd on `sys.path[0]`. The worker inserts the agent root in front of it, so the worktree wins for `agents`, while `agentgate` is already imported from the current checkout. Step 3 verifies this at runtime.
  - The `.env` file is read from the cwd. The parent starts the worker with `cwd=<gate repo root>` (where `.env` lives), never in the worktree.
  - The worker's Rich output goes to stderr (`Console(stderr=True, width=140)`), so the parent's stdout stays clean markdown.
- **VALIDATE** (`CliRunner` with the existing seams + `InMemoryGateStore`; for `--agent-root` use `REPO`, the real repo root, so the step-3 check passes):
  - A cache hit writes `cached` and the adapter runs 0 cases.
  - A cache miss runs and writes `completed` with a run_id that is in the store.
  - `--limit` skips the cache lookup.
  - The fallback estimate × case-runs over the budget → `over_estimate` and 0 cases run.
  - A ConfigError → exit 2 and no file.
  - The import-isolation test (above).
  - Save and restore `sys.path` in a fixture.

### Task 9: Orchestration and the CLI gate mode
- **ACTION**: Create `tests/unit/test_gate_cli.py` (gate section) first, then `agentgate/gate/orchestrate.py`. Update `agentgate/cli.py` and the M3 message in `agents/research_assistant/adapter.py`.
- **IMPLEMENT**:
  ```python
  class WorkerRequest(BaseModel):
      side: Literal["baseline", "candidate"]
      agent_root: Path
      git_sha: str
      reuse_cached: bool
      repeats: int
      limit: int | None
      concurrency: int | None
      config_path: Path
      env_overrides: dict[str, str] = {}

  class WorkerFailed(Exception):
      def __init__(self, side: str, code: int | None) -> None: ...

  ScoreWorker = Callable[[WorkerRequest], Awaitable[WorkerResult]]

  async def subprocess_worker(req: WorkerRequest) -> WorkerResult:
      """Start `python -m agentgate _score ...` with cwd=Path.cwd(), env={**os.environ, **req.env_overrides},
      stdout redirected to our stderr, stderr inherited. Wait; read and validate the result file; remove it.
      Non-zero exit or missing file -> WorkerFailed. On cancellation kill the process."""

  async def run_gate(*, cfg: GateConfig, config_path: Path, repo: Path, baseline_ref: str, candidate_ref: str,
                     repeats: int, limit: int | None, concurrency: int | None, use_cache: bool,
                     candidate_env: dict[str, str], pr_number: int | None,
                     worker: ScoreWorker, store: GateStore, materialize_refs: ..., echo: Callable[[str], None]) -> GateReport
  async def compare_stored(*, cfg: GateConfig, baseline_run_id: str, candidate_run_id: str,
                           store: GateStore, pr_number: int | None, git_sha: str) -> GateReport
  ```
  `run_gate` flow:
  1. `with materialize_refs(repo, baseline=..., candidate=..., adapter=cfg.agent.adapter) as (b, c)`.
  2. Run the baseline worker (`reuse_cached=use_cache`). Then `echo` a status line to stderr, e.g. `baseline main (6db8bc0) → version c9c8c4b59b12: cached run ebc985c0` or `… ran, $1.71`.
  3. If the baseline outcome is not `cached`/`completed`, or it raised `WorkerFailed`: precondition `run_status` no_verdict. Reasons:
     - `"budget exceeded, no verdict: baseline estimate $3.40 > $3.00"`
     - `"baseline run ended budget_exceeded"`
     - `"baseline scoring failed (exit 1)"`
     Skip the candidate.
  4. Otherwise run the candidate worker (`reuse_cached=False`, `env_overrides=candidate_env`) and handle it the same way. `cached` is impossible for the candidate.
  5. If both completed: `store.load_run` for both, then the comparability preconditions. Any mismatch → `comparable` no_verdict with the reason:
     - `dataset_id` differs → "different datasets".
     - `judge_fingerprint` differs → "different judges".
     - `embedding_model` differs → "different embedding models: the KB is ingested for one".
     - `repeats` differs → "different repeats".
  6. `compare_runs` (only if comparable) → `decide(cmp, cfg, preconditions=...)` → `GateReport` → `store.record_decision` (also for no_verdict) → return.
  7. Log `gate.decision` with the verdict, run ids and duration_s.
  `compare_stored` does steps 5-6. A stored run whose status isn't `completed` → `run_status` no_verdict. The decision is recorded with `baseline_ref`/`candidate_ref` = None.
  CLI changes:
  - `run`:
    - `--version` becomes optional (default None).
    - New options: `--baseline`, `--candidate`, `--no-cache`, `--candidate-env` (`list[str] | None`), `--report-md`, `--report-json` (Path), `--pr-number` (int, min 1).
    - Exactly one mode: `--version` XOR (`--baseline` AND `--candidate`); otherwise exit 2 with `"use either --version or --baseline with --candidate"`.
    - Parse `--candidate-env`: `KEY=VALUE` with `KEY` matching `^[A-Z][A-Z0-9_]*$`; otherwise ConfigError.
  - Gate mode:
    - `typer.echo(render_markdown(report))` to stdout.
    - Write the `--report-md` / `--report-json` files if given (create parent dirs).
    - Exit codes: `{"pass": 0, "warn": 0, "block": 1, "no_verdict": 2}`.
    - `WorkerFailed` is already folded into no_verdict. ConfigError → exit 2.
  - `compare` command: `--baseline-run`, `--candidate-run`, `--config`, `--report-md`, `--report-json`, `--pr-number`, with the same output and exit codes. `git_sha` comes from `git_sha(config dir)`.
  - Seams:
    - `score_worker: ScoreWorker = subprocess_worker`
    - `materialize_refs = materialize`
    - `gate_store_factory`: an async context manager yielding a `GateStore`; the real one is `open_store` + `ensure_schema`, and `PostgresEvalStore` implements both protocols.
  - Update the cli.py module docstring (M4 commands and exit codes).
  - `adapter.py` `load_version` message: `f"cannot load {ref!r}: the adapter scores the checkout it was imported from; use agentgate run --baseline <ref> --candidate <ref> to gate git refs"`.
  - Update `tests/unit/test_cli.py::test_other_refs_need_milestone_4` → assert `"--baseline"` in the output. Update `FakeAdapter.load_version` to match.
- **MIRROR**: CLI ERROR_HANDLING; seams; `asyncio.run` only at the command boundary.
- **IMPORTS**: `asyncio`, `os`, `tempfile`, `uuid`, `datetime`.
- **GOTCHA**:
  - `asyncio.create_subprocess_exec(..., stdout=sys.stderr.fileno())` keeps the parent's stdout clean. Under pytest's capture `sys.stderr` may lack `fileno()`, which is one more reason the unit tests use the fake worker. The real `subprocess_worker` is exercised in Task 11 only.
  - The result temp file: `tempfile.mkstemp(suffix=".json")`; close the fd and remove the file in `finally`.
  - Ctrl-C: `asyncio.run` cancels the task. In `finally`, `proc.kill()` if `proc.returncode is None`, then `await proc.wait()`. The materialize context then removes the worktrees.
  - `repo` = `config_path.resolve().parent` (the gate's checkout).
- **VALIDATE** (`tests/unit/test_gate_cli.py`, with a fake `score_worker` that inserts runs built by `make_run_data()` into `InMemoryGateStore` and returns WorkerResults, plus a fake `materialize_refs`):
  1. Identical synthetic runs → exit 0, `✅ AgentGate: PASSED`, decision recorded.
  2. Candidate groundedness −0.15 on all cases → exit 1, a `BLOCK` row, the regressed cases listed.
  3. A noisy −0.06 drop with a wide CI → exit 0, `⚠️`, the suggestion line.
  4. Candidate `over_estimate` → exit 2, "budget exceeded, no verdict", and the decision is still recorded.
  5. The baseline request had `reuse_cached=True`, the candidate request `reuse_cached=False`; `--no-cache` → the baseline gets False too.
  6. A candidate infra rate of 10% → exit 2.
  7. `--candidate-env AGENT_MODEL=openai/gpt-5.4` reaches the candidate request only; `--candidate-env bad` → exit 2.
  8. `--version HEAD --baseline main` → exit 2.
  9. `compare` with an unknown run id → exit 2; with two stored runs → report and exit code.
  10. The `--report-md` and `--report-json` files are written, and the JSON validates as GateReport.
  11. The worker raises WorkerFailed → exit 2 with the reason; the candidate never ran when the baseline failed.
  12. A judge fingerprint mismatch between the runs → exit 2, "different judges".

### Task 10: Migration 0005 + integration test
- **ACTION**: Create `migrations/0005_gate_decisions.sql` and `tests/integration/test_gate_store.py`.
- **IMPLEMENT**:
  ```sql
  -- Gate verdicts (PRD section 9). One row per baseline-vs-candidate decision, including no-verdict ones
  -- (then a run id may be NULL). report_json is the full GateReport, so a decision can be re-rendered.
  CREATE TABLE IF NOT EXISTS gate_decisions (
      decision_id        uuid PRIMARY KEY,
      baseline_run_id    uuid REFERENCES eval_runs (run_id),
      candidate_run_id   uuid REFERENCES eval_runs (run_id),
      baseline_ref       text,
      candidate_ref      text,
      verdict            text        NOT NULL CHECK (verdict IN ('pass', 'warn', 'block', 'no_verdict')),
      metric_deltas_json jsonb       NOT NULL,
      reasons            jsonb       NOT NULL,
      flipped_cases      jsonb       NOT NULL,
      report_json        jsonb       NOT NULL,
      seed               bigint      NOT NULL,
      resamples          integer     NOT NULL CHECK (resamples > 0),
      pr_number          integer,
      git_sha            text        NOT NULL,
      created_at         timestamptz NOT NULL DEFAULT now()
  );

  CREATE INDEX IF NOT EXISTS gate_decisions_runs ON gate_decisions (candidate_run_id, baseline_run_id);
  ```
  Integration tests against the real `_test` DB, reusing the fixtures and the `_header`/`_result` style of `test_eval_store.py`:
  - `find_cached_run` returns only completed full runs with matching repeats and case_count, newest first. It ignores `budget_exceeded`, `failed`, `case_limit=5`, a different repeats value, and a different judge fingerprint.
  - `cost_per_case_run` prefers the same version and falls back to the same judge; None when there's no history.
  - `load_run` round-trips the rows, including an infra timeout's latency and cost from `trajectory_json`. It raises ConfigError on an unknown id and on a malformed id.
  - `record_decision` works with NULL run ids (no-verdict) and with both ids; the row reads back.
- **MIRROR**: `tests/integration/test_eval_store.py`.
- **GOTCHA**: The migration runner applies files sorted by name, so `0005_` follows `0004_`. Check it with `make migrate` on the dev DB; it is idempotent thanks to `IF NOT EXISTS`.
- **VALIDATE**: `make up && make migrate && make test-integration`.

### Task 11: Real-world validation (the paid runs cost about $3.40; get the user's go-ahead first)
- **ACTION**: Prove the done-criterion end to end and record it.
- **STEPS**:
  1. **Free first:**
     - Run `uv run agentgate compare --baseline-run ebc985c0-0099-4b36-9f8f-67cbb311ed18 --candidate-run f025ec0d-85da-4e00-8807-9aa47e741ef8` (B → C, i.e. the agent downgraded to gpt-4o-mini). Expect a BLOCK on answer_correctness (Δ ≈ −0.098, CI [−0.17, −0.03]) and latency/cost improving.
     - Then the reverse (C → B). Expect BLOCKs on latency_p95 (+79%) and cost_per_success (+338%) if their CIs exclude 0.
     - Cross-check the deltas with `uv run python evals/analysis/analyze_run.py compare <old> <new>`. The same resampling unit should give the same deltas, and CIs within bootstrap noise.
     - Comparing run A with B must give no_verdict ("different judges").
  2. **A/A (identical refs):**
     - Run `uv run agentgate run --baseline main --candidate main`.
     - The baseline should hit the cache on run B (version `c9c8c4b59b125fcf`, if `.env` is unchanged). The candidate is scored fresh (~$1.71, ~7 min).
     - Expect exit 0 (pass or warn, no block).
  3. **Planted regression:**
     - `git switch -c demo/broken-prompt main`.
     - In `agents/research_assistant/prompts/system.md`, remove the instructions to search the knowledge base before answering, to ground answers in retrieved text, and to cite doc ids. This is a weaker prompt (PRD 8).
     - Commit, then `git switch feat/m4-gate`.
     - Run `uv run agentgate run --baseline main --candidate demo/broken-prompt --report-md <scratchpad>/broken.md`.
     - Expect exit 1, at least one BLOCK row, and regressed cases listed. Keep the branch local, never merge it.
  4. Record both reports and the two `compare` outputs in `docs/benchmarks/runs/2026-11-2x-M4-gate-validation.md`, with a short "Gate validation" section in `docs/benchmarks/RESULTS.md`.
- **GOTCHA**:
  - Run `make up` and `make migrate` first.
  - If the cache misses (the version_id changed, e.g. a different `.env`), the baseline costs another $1.71. The stderr estimate line shows this before anything is spent.
  - Tell the user before step 2.
- **VALIDATE**:
  - The exit codes match.
  - `SELECT verdict, reasons FROM gate_decisions ORDER BY created_at DESC LIMIT 6` matches the reports.
  - `git worktree list` shows only the main checkout.

### Task 12: Docs
- **ACTION**:
  - **ADR 0004** `docs/decisions/0004-gate-statistics-and-isolation.md`:
    - Decisions 1-10.
    - The multiple-comparisons limitation: 6 metrics × 95% CIs, so chance CI exclusions happen. The threshold requirement filters most of them, and M7's A/A measures the real rate.
    - The `.env` AGENT_MODEL caveat: it applies to both sides. Use `--candidate-env` for model swaps.
    - KB changes are not supported.
  - **README:** a gate usage section with `run --baseline/--candidate`, `compare`, the exit codes and the cost note.
  - **`docs/TODO.md`:**
    - Mark as resolved: "`--version <ref>` only accepts the current checkout", "M4 baseline cache must only reuse complete runs", and the `-dirty`/worktree note (now resolved by `--git-sha`).
    - Add: concurrent baseline/candidate scoring; multiple-comparison control (Holm or a joint bootstrap) if the A/A shows false blocks; KB-changing candidates (ingest per version); a cached-baseline max age (latency drift); short run-id prefixes for `compare`.
  - **`CLAUDE.md`:**
    - The milestone line → M4 done (fill in after Task 11).
    - The `make test-live` wording → "real provider APIs".
    - The Budget row: add "per version scored; a cold baseline is a separate cached run (ADR 0004)".
  - **`Makefile`:** `gate: uv run agentgate run --baseline main --candidate .` and `coverage: uv run pytest --cov=agentgate/stats --cov=agentgate/gate --cov=agentgate/scorers --cov-report=term-missing`. Add both to `.PHONY`.
  - **`.env.example`:** `# Per version scored (a cold baseline is a separate, cached run). agentgate.yaml is the source of truth.`
- **VALIDATE**: `make lint`; the links resolve.

---

## Testing Strategy

### Unit Tests

| Test | Input | Expected Output | Edge Case? |
|---|---|---|---|
| bootstrap known regression | 50 cases, Δ = −0.10 ± 0.03 | estimate ≈ −0.10, high < 0 | |
| bootstrap no regression | cand == base | 0, [0, 0] | ✓ zero variance |
| bootstrap noisy-but-equal | iid, same distribution | CI ∋ 0; ≥ 88% coverage over 200 seeds | ✓ |
| bootstrap determinism | same seed twice | identical | |
| relative p95 ×1.5 | latencies scaled | +0.5, low > 0 | |
| cost_per_success no successes | all scores < 0.7 | None | ✓ |
| bootstrap bad input | length mismatch, n=1, NaN | ValueError | ✓ |
| RunData rules | hand-built rows | infra/timeout/cost rules as in aggregate.py | ✓ |
| compare identical runs | same RunData | all Δ 0, no flips | |
| compare missing case | case absent on one side | excluded, n reported | ✓ |
| policy decision table | synthetic Comparisons | pass/warn/block/skipped per row | ✓ boundaries |
| policy hard rules | rates of 6% etc. | no_verdict / block, precedence | ✓ |
| markdown PRD example | PRD numbers | exact header + rows | |
| json round-trip | GateReport | equal after parse | |
| versions | temp git repo | worktree add/remove, errors | ✓ cleanup on error |
| worker `_score` | fakes | cached / completed / over_estimate / exit 2 | ✓ |
| gate CLI | fake worker + store | exit 0/1/2 per scenario | ✓ |
| import isolation | fresh interpreter | no `agents*` in sys.modules | ✓ |

### Edge Cases Checklist
- [x] Empty input: a run with no scored rows → metrics skipped; the infra rule → no_verdict
- [x] Maximum size input: runtime bound for 10k resamples × 50 cases
- [x] Invalid types: bad `--candidate-env`, bad run id, bad ref
- [x] Concurrent access: n/a (sequential workers); worktree dirs are unique temp dirs
- [x] Network failure: provider failures → infra rate → no_verdict; worker crash → no_verdict
- [x] Permission denied: a `git worktree add` failure → ConfigError → exit 2

---

## Validation Commands

### Static Analysis
```bash
make lint   # ruff check + ruff format --check + mypy strict (agentgate agents app tests)
```
EXPECT: Zero errors

### Unit Tests
```bash
uv run pytest tests/unit/test_bootstrap.py tests/unit/test_gate_data.py tests/unit/test_gate_compare.py \
  tests/unit/test_gate_policy.py tests/unit/test_reporters.py tests/unit/test_gate_versions.py \
  tests/unit/test_gate_cli.py tests/unit/test_config.py tests/unit/test_cli.py -q
```
EXPECT: All pass, no network violations

### Coverage (PRD 12)
```bash
make coverage
```
EXPECT: ≥ 70% each for `stats/`, `gate/`, `scorers/` (target: `bootstrap.py` and `policy.py` ≥ 95%)

### Full Test Suite
```bash
make test
```
EXPECT: the 353 existing tests + the new ones pass

### Database Validation
```bash
make up && make migrate && make test-integration
```
EXPECT: 0005 applied; the gate store integration tests pass

### Manual Validation
- [ ] `agentgate compare` B→C and C→B (free) give plausible verdicts matching `analyze_run.py compare`
- [ ] `agentgate compare` A→B → no_verdict (different judges)
- [ ] `agentgate run --baseline main --candidate main` → baseline cache hit, exit 0
- [ ] `agentgate run --baseline main --candidate demo/broken-prompt` → exit 1, readable report
- [ ] `git worktree list` shows no leftovers
- [ ] The `gate_decisions` rows match the printed reports

---

## Acceptance Criteria
- [ ] All tasks completed
- [ ] The gate passes on two identical refs (exit 0)
- [ ] A deliberately broken prompt on a branch is BLOCKED locally (exit 1) with a readable markdown report
- [ ] A baseline cache hit avoids re-scoring; the candidate is always scored fresh
- [ ] The budget estimate aborts with "budget exceeded, no verdict" (exit 2) before any spend
- [ ] Coverage ≥ 70% on `stats/`, `gate/` and `scorers/`
- [ ] `make lint` and `make test` are clean; the integration tests pass

## Completion Checklist
- [ ] Code follows the discovered patterns (seams, `_Strict` configs, SQL constants, dotted log events)
- [ ] Error handling matches the codebase (ConfigError → exit 2, no secrets or provider text in messages)
- [ ] Tests follow the test patterns (fakes, CliRunner, no network, mypy-strict tests)
- [ ] No hardcoded thresholds (all from `agentgate.yaml`)
- [ ] ADR 0004, README, TODO and CLAUDE.md updated
- [ ] No scope from M5-M8 added

## Risks
| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Latency noise or time-of-day drift false-blocks the A/A run | Medium | High | Bootstrap CI + significance on the relative metrics (decision 2). M7's A/A measures it. If a cached baseline's latency drifts, add a cache max age (TODO). |
| 6 metrics × 95% CIs → chance exclusions | Medium | Medium | A block also needs the threshold to be crossed (a meaningful size). The A/A noise bands (±0.04) sit inside 0.05. Documented in ADR 0004. |
| The worktree's `agents` code imports a gate API that changed | Low | Medium | `AgentAdapter` and its types are unchanged in M4. Refs before M3 fail cleanly with a ConfigError. |
| `agents` is imported from the wrong tree (the wrong version scored silently) | Low | High | The import-isolation unit test + the runtime check in worker step 3 |
| `.env` AGENT_MODEL overrides a branch's model default | High (by design) | Medium | `--candidate-env AGENT_MODEL=...` for model swaps; documented |
| A cache hit on a stale baseline | Low | Medium | version_id already hashes the model, prompts, limits and retrieval config. The report shows the cached run id. |
| Leftover worktrees after a crash | Medium | Low | `finally` cleanup + `git worktree prune`; the `agentgate-wt-` prefix makes manual cleanup easy |
| Real validation costs about $3.40 | Certain | Low | Free `compare` checks first; ask before the paid runs |

## Notes
- `evals/analysis/analyze_run.py compare` is an independent cross-check of `agentgate compare`: same unit (case means), different code. Diverging deltas point to a pairing or alignment bug.
- `security_pass_rate` stays in `agentgate.yaml`. In M4 it only produces the "not run" row and the `critical_security: not_run` hard-rule entry. M5 adds the `SecurityOutcome` data path.
- Expected PR gate runtime with a cached baseline is about 7 min (run B took 7 min 6 s at concurrency 4). That is inside the 10-minute NFR with little headroom; concurrency is a config change.
