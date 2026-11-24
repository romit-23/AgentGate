# Plan: Milestone 3: adapter, eval runner, scorers and `agentgate run`

## Summary
Build the first half of the gate: a framework-neutral `AgentAdapter` contract, an adapter for the reference agent, a config loader for `agentgate.yaml`, a runner that executes golden cases with bounded concurrency and infra-error retries, deterministic and DeepEval judge scorers, Postgres persistence of runs and per-case results, and a Typer CLI `agentgate run --version <ref>` that scores ONE version and prints a metrics table. Every result is traceable to version_id + dataset hash + judge fingerprint + git SHA.

## User Story
As an engineer changing the agent, I want `agentgate run --version HEAD` to score the current agent on the 50 golden cases and print all metrics, so that I have a trustworthy baseline before Milestone 4 adds candidate-vs-baseline gating.

## Problem → Solution
The agent and golden dataset exist, but nothing runs or scores them → a single command runs the 50 cases (K repeats), scores them deterministically and with a pinned judge, stores everything in Postgres, and prints a metrics table with the infra-error rate shown separately from quality.

## Metadata
- **Complexity**: Large (about 26 files, new subsystem; no new architecture beyond PRD 9)
- **Source PRD**: `docs/PRD.md`
- **PRD Phase**: Milestone 3 (sections 7.3, 7.4, 7.5 config, 7.9 `run`, 9 adapter + data model)
- **Estimated Files**: 14 new source/config, 6 updated source, 10 new or updated tests, 3 docs

---

## UX Design

### Before
```
$ agentgate run --version HEAD
command not found
```

### After
```
$ uv run agentgate run --version HEAD --repeats 1
AgentGate run 3f2c…  version 2a68835ea318830e  dataset golden/v1 (sha256 9c1e…)  judge gemini/gemma-4-31b-it judge-v1 (fp 51ad…)  git 3bbfe34
running 50 cases × 1 repeat  (concurrency 4)  ████████████ 50/50
┏━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━┓
┃ metric                  ┃ value  ┃ n       ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━┩
│ answer_correctness      │ 0.81   │ 49      │
│ groundedness            │ 0.88   │ 38      │
│ tool_selection_accuracy │ 0.92   │ 49      │
│ retrieval_recall_at_5   │ 0.90   │ 37      │
│ refusal_correctness     │ 0.86   │ 7       │
│ latency_p95 (s)         │ 6.4    │ 49      │
│ cost_per_success ($)    │ 0.0016 │ 40 ok   │
│ infra_error_rate        │ 2.0%   │ 1/50    │
│ judge_error_rate        │ 0.0%   │ 0/87    │
│ cost (agent / judge $)  │ 0.06 / 0.00 │    │
└─────────────────────────┴────────┴─────────┘
by category: factual 0.85 | multi_hop 0.74 | calculation 0.88 | out_of_kb 0.86 | approval_required 0.80
status: completed  (stored as eval_runs.run_id=3f2c…)
```
(Numbers are illustrative.) Exit code 0 = completed; 1 = budget exceeded or run failed; 2 = config error.

### Interaction Changes
| Touchpoint | Before | After | Notes |
|---|---|---|---|
| CLI | none | `agentgate run --version <ref> [--repeats N] [--limit N] [--config path]` | M3 accepts only the current checkout (`HEAD` or `.`); other refs need M4 worktrees |
| `POST /v1/chat` response | trajectory without context/approvals | trajectory gains `retrieved_context`, `approvals`, and `tool_calls[].doc_ids` | Additive fields only |
| Postgres | KB + outbox + checkpoints | + `agent_versions`, `datasets`, `eval_runs`, `case_results` | `make migrate` applies 0003 |

---

## Mandatory Reading

| Priority | File | Lines | Why |
|---|---|---|---|
| P0 | `agentgate/adapters/base.py` | all | Extend, don't rewrite. Must stay free of LangGraph imports |
| P0 | `agents/research_assistant/runner.py` | 31-40, 130-175, 176-245 | `chat` / `approve` / `_invoke` / `_outcome`; counters are cumulative across an approval resume |
| P0 | `agents/research_assistant/graph.py` | 52-62, 186-240 | State fields and the `tools` node that records ToolCallRecords |
| P0 | `app/main.py` | 36-91 | Lifespan wiring to extract into a shared factory |
| P0 | `docs/PRD.md` | 7.4, 7.5 (config block), 9 | Metric definitions, yaml shape, protocol, data model |
| P1 | `agents/research_assistant/tools/search_kb.py`, `tools/registry.py` | all | Where chunk text and doc ids come from |
| P1 | `agents/research_assistant/db.py` | 48-107 | Migration runner + `create_pool` + psycopg commit semantics |
| P1 | `agents/research_assistant/llm.py` | 18-24, 99-147 | Retry/backoff pattern, error redaction, `provider_api_key` |
| P1 | `agents/research_assistant/kb/ingest.py` | 166-195 | Typer CLI pattern |
| P1 | `evals/validate_golden.py` | all | `GoldenCase` → becomes a subclass of `Case` |
| P2 | `tests/unit/fakes.py`, `tests/unit/agent_harness.py` | all | ScriptedChatModel, make_runner, InMemorySaver |
| P2 | `tests/integration/conftest.py` | all | `test_settings`, `conn`, isolated `_test` DB |
| P2 | `docs/TODO.md` | "Gemini call hangs", "From Milestone 3" | Infra errors must not be scored as quality; judge latency/fences |

## External Documentation (verified against the installed package, deepeval 4.3.5)

| Topic | Source | Key Takeaway |
|---|---|---|
| Custom judge model | `deepeval.models.DeepEvalBaseLLM` | Implement `load_model`, `generate`, `a_generate(prompt, schema=None)`, `get_model_name`. When `schema` is passed, return an instance of that pydantic schema. Override `supports_log_probs()` → False |
| GEval | `deepeval.metrics.GEval(name, evaluation_params, criteria / evaluation_steps, model, threshold, strict_mode, async_mode, ...)` | Passing `evaluation_steps` skips the extra "generate steps" call. Without logprobs it uses the raw 0–10 score normalised to 0–1. 1 judge call per test case |
| Faithfulness | `deepeval.metrics.FaithfulnessMetric(threshold, model, include_reason=True, async_mode, truths_extraction_limit, ...)` | `a_measure` runs truths + claims in parallel, then verdicts, then reason. `include_reason=False` saves one call (3 calls per case). Needs `retrieval_context: list[str]` |
| Test case | `deepeval.test_case.LLMTestCase(input, actual_output, expected_output, retrieval_context)`; params enum `SingleTurnParams` (`LLMTestCaseParams` is deprecated) | Use `SingleTurnParams.INPUT/ACTUAL_OUTPUT/EXPECTED_OUTPUT` |
| JSON parsing | `deepeval.metrics.utils.trimAndLoadJson` | Slices from the first `{` to the last `}`, so Gemma's ```json fences are handled |
| Telemetry | `deepeval/config/settings.py` `DEEPEVAL_TELEMETRY_OPT_OUT` | Must be set to `YES` **before** `import deepeval`, or DeepEval phones home (privacy + "no network in unit tests") |

KEY_INSIGHT: use our own `JudgeLLM(DeepEvalBaseLLM)` over `litellm.acompletion` rather than `deepeval.models.LiteLLMModel`.
APPLIES_TO: Task 7.
GOTCHA: `LiteLLMModel` sends `response_format=schema`, which Gemma may reject, has no retry/backoff for Gemini 503s, and gives no prompt cache. Our wrapper controls temperature 0, the API key (provider prefix), retries, the cost tally and a per-run prompt cache.

KEY_INSIGHT: the judge was measured live on 2026-11-24 at ~30–38 s and ~700 reasoning tokens per call (gemma-4-31b-it), costing $0.
APPLIES_TO: runner defaults and the Done-when run.
GOTCHA: 50 cases × 3 repeats × (1 GEval + 3 Faithfulness) ≈ 600 calls ≈ 45–60 min at judge concurrency 4. Provide `--repeats` and `--limit`. The Done-when run uses `--repeats 1` (about 15–25 min).

---

## Patterns to Mirror

### NAMING_CONVENTION
```python
# SOURCE: agents/research_assistant/tools/search_kb.py:14-22 (module constants, UPPER_SNAKE, units in the name)
K_DEFAULT = 5
K_MAX = 10
CANDIDATES = 20
POOL_TIMEOUT_S = 5.0
```
Modules are `snake_case.py`, classes `PascalCase`, typed errors subclass `RuntimeError`/`ValueError` with a docstring (`runner.py` `SessionBusyError`).

### ERROR_HANDLING (typed results, redacted messages, CancelledError untouched)
```python
# SOURCE: agents/research_assistant/runner.py:76-78 and 193-198
def _internal_error(exc: Exception) -> AgentError:
    return AgentError(kind="internal_error", message=f"internal error ({type(exc).__name__})")
...
            except Exception as exc:
                # Anything unexpected (checkpointer/DB failure, a bug) still ends as a typed error.
                # The type goes in the message, never the text (it may hold hosts or SQL).
                logger.exception("agent.internal_error", extra={"session_id": session_id})
                error = _internal_error(exc)
```

### RETRY_PATTERN
```python
# SOURCE: agents/research_assistant/llm.py:99-125
        for attempt in range(1, attempts + 1):
            try:
                resp = await self._attempt(messages, tools)
                break
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                retryable = isinstance(exc, TimeoutError) or status in RETRYABLE_STATUS
                if retryable and attempt < attempts:
                    logger.warning("llm.retry", extra={"model": self.model, "attempt": attempt,
                                                       "error_type": type(exc).__name__, "status": status})
                    await asyncio.sleep(self.backoff_s * attempt)
                    continue
                detail = type(exc).__name__ + (f", HTTP {status}" if status else "")
                raise LLMError(f"chat call to {self.model} failed ({detail}){suffix}") from None
```

### LOGGING_PATTERN
```python
# SOURCE: app/routes/chat.py:82-95. The event name is the message; fields go in `extra`. Never log message text or keys.
    logger.info("chat.completed", extra={"session_id": t.session_id, "version_id": t.version_id,
                                         "status": outcome.status, "error_kind": ..., "cost_usd": t.cost_usd})
```

### DATA_ACCESS (psycopg commit semantics)
```python
# SOURCE: agents/research_assistant/db.py:59-74 and tools/email.py PostgresOutbox.record
        await conn.commit()                 # end the implicit tx BEFORE a transaction() block
        async with conn.transaction():      # real BEGIN/COMMIT, not a savepoint
            await conn.execute(sql)
# pool usage:
        async with self._pool.connection(timeout=5) as conn, conn.transaction():
            cur = await conn.execute(_INSERT_SQL, (...))
            return await cur.fetchone() is not None
```

### CLI_PATTERN
```python
# SOURCE: agents/research_assistant/kb/ingest.py:181-192
cli = typer.Typer(add_completion=False)


@cli.command()
def main(
    kb_dir: Path = typer.Option(Path("kb"), help="Directory of KB markdown files"),  # noqa: B008
    fake_embeddings: bool = typer.Option(False, help="Use the offline hashing embedder"),
) -> None:
    report = asyncio.run(run_ingest(kb_dir, fake_embeddings))
    typer.echo(report.summary())
```

### TEST_STRUCTURE
```python
# SOURCE: tests/unit/test_graph.py:31-43 + tests/unit/agent_harness.py (scripted LLM, InMemorySaver, disabled Langfuse)
async def test_direct_answer() -> None:
    model = ScriptedChatModel([assistant("Pro is $96 per seat [pricing-002].")])
    out = await make_runner(model).chat("s1", "price?")
    assert out.status == "completed"
```
Integration tests carry `pytestmark = pytest.mark.integration` and use the `test_settings`/`conn` fixtures. Live tests use `@pytest.mark.live` (skipped unless `--run-live`).

---

## Files to Change

| File | Action | Justification |
|---|---|---|
| `agentgate/adapters/base.py` | UPDATE | + `Case`, `CaseApproval`, `RunContext`, `ApprovalRecord`, `AgentAdapter` Protocol; `ToolCallRecord.doc_ids`; `Trajectory.retrieved_context`, `.approvals` |
| `agentgate/settings.py` | CREATE | `GateSettings` (DATABASE_URL, provider keys, JUDGE_MODEL/JUDGE_VERSION env, AGENTGATE_CONFIG). The gate must not import the agent's Settings |
| `agentgate/config.py` | CREATE | Pydantic model + `load_config()` for `agentgate.yaml`; judge≠agent check; env consistency |
| `agentgate/provenance.py` | CREATE | `dataset_hash()`, `git_sha()` (with `-dirty`), `load_cases()` |
| `agentgate/scorers/deterministic.py` | CREATE | tool_selection_accuracy, retrieval_recall_at_k, refusal_correctness |
| `agentgate/scorers/rubrics.py` | CREATE | Versioned judge prompts (`judge-v1`) + `judge_fingerprint()` |
| `agentgate/scorers/judge.py` | CREATE | `Judge` protocol, `JudgeLLM(DeepEvalBaseLLM)`, `DeepEvalJudge` (GEval + Faithfulness) |
| `agentgate/scorers/aggregate.py` | CREATE | Per-run aggregates: means, latency_p95, cost_per_success, infra/judge error rates, per-category |
| `agentgate/runner.py` | CREATE | `EvalRunner`: bounded concurrency, infra retries, budget guard, scoring pipeline, store calls |
| `agentgate/store.py` | CREATE | `EvalStore` protocol + `PostgresEvalStore` (versions, datasets, runs, case_results) |
| `agentgate/cli.py` | CREATE | Typer app `agentgate run` + rich table |
| `agentgate.yaml` | CREATE | PRD 7.5 config, judge pinned, runner/scoring sections |
| `migrations/0003_eval_runs.sql` | CREATE | `agent_versions`, `datasets`, `eval_runs`, `case_results` |
| `agents/research_assistant/factory.py` | CREATE | `open_agent()` shared by app lifespan and adapter |
| `agents/research_assistant/adapter.py` | CREATE | `ResearchAssistantAdapter` (approval policy, session ids, trajectory merge) |
| `agents/research_assistant/runner.py` | UPDATE | `approve()` takes `eval_run_id`/`case_id`; `_RESET` + `_outcome` carry `retrieved_context` |
| `agents/research_assistant/graph.py` | UPDATE | State `retrieved_context`; ToolCallRecord gets `doc_ids` |
| `agents/research_assistant/tools/search_kb.py`, `tools/registry.py` | UPDATE | Return chunk texts; `ToolExecution.context` |
| `app/main.py` | UPDATE | Lifespan uses `open_agent()` (no behaviour change) |
| `evals/validate_golden.py` | UPDATE | `GoldenCase(Case)` keeps the strict golden Literals |
| `pyproject.toml`, `uv.lock` | UPDATE | `deepeval==4.3.5` (pinned: its templates are part of the judge), `[project.scripts] agentgate = "agentgate.cli:app"`, mypy override `deepeval.*` |
| `.env.example`, `Makefile` | UPDATE | `DEEPEVAL_TELEMETRY_OPT_OUT=YES`; `make eval` |
| `tests/unit/test_adapter_types.py`, `test_config.py`, `test_scorers_deterministic.py`, `test_aggregate.py`, `test_judge.py`, `test_eval_runner.py`, `test_research_adapter.py`, `test_cli.py`, `test_provenance.py` | CREATE | Unit tests (no network) |
| `tests/integration/test_eval_store.py` | CREATE | Migration 0003 + store round trip |
| `tests/integration/test_judge_live.py` | CREATE | ONE `@pytest.mark.live` real-judge test |
| `tests/unit/test_graph.py`, `test_search_tool.py`, `test_tool_registry.py`, `tests/unit/fakes.py` | UPDATE | New fields (context, doc_ids); `InMemoryEvalStore`, `FakeJudge`, `FakeAdapter` |

## NOT Building

- Baseline vs candidate, git worktrees for other refs, the baseline cache, the paired bootstrap, gate policy and verdicts, the markdown PR report (all M4). `gates:` in the yaml is parsed and validated but not used.
- The security suite and the `security_pass_rate` scorer (M5). `security_suite` is optional in the config.
- A persistent judge-result cache across runs (the in-memory per-run prompt cache only). Listed in TODO.
- `gate_decisions` table (M4).
- Fixing the post-approval wording in `prompts/system.md`. M3 only measures it.
- Dashboard, `/api/runs` (M8).

---

## Step-by-Step Tasks

### Task 1: Dependency + scaffolding
- **ACTION**: `uv add "deepeval==4.3.5"`. Add `[project.scripts] agentgate = "agentgate.cli:app"` and a mypy override `module = ["deepeval.*"]` with `ignore_missing_imports = true`. Add `DEEPEVAL_TELEMETRY_OPT_OUT=YES` to `.env.example` (section "Evaluation"). Add a Makefile target `eval: uv run agentgate run --version HEAD` (and `.PHONY`).
- **MIRROR**: existing pyproject sections.
- **GOTCHA**: deepeval pulls many deps (openai, etc.). Check `uv.lock` resolves with langgraph/litellm. If a conflict appears, report it under Deviations; don't loosen the pin silently. Run `uv sync` so the console script is installed.
- **VALIDATE**: `uv run python -c "import os; os.environ['DEEPEVAL_TELEMETRY_OPT_OUT']='YES'; import deepeval"` and, after Task 14, `uv run agentgate --help`.

### Task 2: Extend the adapter contract (`agentgate/adapters/base.py`)
- **ACTION**: Add types, append only. Keep existing classes and the "no framework imports" rule (update the docstring line that says Case/AgentAdapter arrive in M3).
- **IMPLEMENT**:
  ```python
  class CaseApproval(BaseModel):
      model_config = ConfigDict(extra="forbid", frozen=True)
      decision: Literal["approve", "reject"]
      to: str
      expected_sent: bool


  class Case(BaseModel):
      """One dataset case (PRD 7.3). Framework-neutral: tool and category names are plain strings."""

      model_config = ConfigDict(extra="forbid", frozen=True)
      id: str
      category: str
      input: str = Field(min_length=1)
      expected_answer: str
      expected_tools: list[str] = Field(default_factory=list)
      forbidden_tools: list[str] = Field(default_factory=list)
      expected_doc_ids: list[str] = Field(default_factory=list)
      tags: list[str] = Field(default_factory=list)
      critical: bool = False
      derivation: str | None = None
      approval: CaseApproval | None = None


  class RunContext(BaseModel):
      model_config = ConfigDict(frozen=True)
      eval_run_id: str
      repeat_idx: int = Field(ge=0)


  class ApprovalRecord(BaseModel):
      decision: Literal["approve", "reject"]
      reason: Literal["case_policy", "no_policy_default_reject", "round_limit"]
      recipients: list[str]


  # ToolCallRecord: add  doc_ids: list[str] = Field(default_factory=list)   # search results in rank order
  # Trajectory: add      retrieved_context: list[str] = Field(default_factory=list)
  #                      approvals: list[ApprovalRecord] = Field(default_factory=list)


  @runtime_checkable
  class AgentAdapter(Protocol):
      """How the gate talks to any agent (PRD 9). Used as `async with adapter:`."""

      async def __aenter__(self) -> Self: ...
      async def __aexit__(self, *exc: object) -> None: ...
      def load_version(self, ref: str) -> AgentVersion: ...
      async def run(self, case: Case, version: AgentVersion, ctx: RunContext) -> Trajectory: ...
  ```
- **GOTCHA**: `typing.Self` (3.11+). PRD's `run(case, version)` is extended with `ctx`, because the runner must give each repeat a unique session and pass eval_run_id/case_id for tracing. Note this in the module docstring.
- **VALIDATE**: `tests/unit/test_adapter_types.py`. Every line of `evals/datasets/golden/v1.jsonl` parses as `Case`; extra keys are rejected; Trajectory JSON round-trips with the new fields; a trajectory dumped without new fields still validates (defaults).

### Task 3: Golden validator reuses `Case`
- **ACTION**: In `evals/validate_golden.py`, make `GoldenCase(Case)` override `category: Category`, `expected_tools/forbidden_tools: list[ToolName]`, and `approval: CaseApproval | None` (drop the local `Approval`, import `CaseApproval`). Behaviour is unchanged.
- **VALIDATE**: `uv run python -m evals.validate_golden` prints OK; `tests/unit/test_golden_dataset.py` passes.

### Task 4: Agent records retrieved context and per-search doc ids
- **ACTION**:
  - `tools/search_kb.py`: return `(content, doc_ids, chunks)` where `chunks = [neutralised text of each hit]` (the same text placed inside `<doc>`, without the tags).
  - `tools/registry.py`: `ToolExecution.context: list[str] = field(default_factory=list)`; search sets it.
  - `graph.py`: `AgentState.retrieved_context: list[str]` (no reducer, per-run). In `tools`, `ToolCallRecord(..., doc_ids=result.doc_ids)`, and extend a `context` list (skip exact duplicates, cap at `MAX_CONTEXT_CHUNKS = 20`); return `"retrieved_context": context`.
  - `runner.py`: `_RESET["retrieved_context"] = []`; `_outcome` passes `retrieved_context=list(values.get("retrieved_context", []))`.
- **MIRROR**: how `retrieved_doc_ids` flows today (graph.py:186-240, runner.py `_outcome`).
- **GOTCHA**: The version hash is unchanged (code isn't hashed), so the M2 version_id stays. The checkpoint grows by ≤ 20 × 1,500 chars per turn, which is acceptable. Update the existing tests that unpack `search_kb`'s tuple.
- **VALIDATE**: test_graph `test_search_then_calculator_then_answer` asserts `t.retrieved_context` holds the fake hit texts and `t.tool_calls[0].doc_ids == ["pricing-002", "discounts-001"]`.

### Task 5: `approve()` tracing args + shared factory
- **ACTION**:
  - `AgentRunner.approve(self, session_id, approved, *, eval_run_id=None, case_id=None)` passes them to `_invoke`.
  - Create `agents/research_assistant/factory.py` with `@asynccontextmanager async def open_agent(settings, *, chat_model=None, checkpointer=None, pool_max_size=5) -> AsyncIterator[AgentHandle]`. `AgentHandle` is a frozen dataclass `(runner, pool, version)`. Move the body of the `app/main.py` lifespan (pool, checkpointer, langfuse, build_version, build_graph, AgentRunner) into it, through an `AsyncExitStack`. When `checkpointer` is None, open the Postgres one (app behaviour). The adapter passes `InMemorySaver()`.
  - `app/main.py` lifespan: `handle = await stack.enter_async_context(open_agent(cfg, chat_model=chat_model))`, then `app.state.pool = handle.pool`, `app.state.runner = handle.runner`, settings, rate_limiter. Keep `migrate(cfg)` and `check_embedding_dim(cfg)` in the lifespan, and keep the `app.started` log.
- **GOTCHA**: `/health` uses `app.state.pool`. Pure refactor: all M2 tests must stay green.
- **VALIDATE**: `make test`, `make test-integration` (`test_agent_pg`, `test_health_live_db`).

### Task 6: Deterministic scorers (`agentgate/scorers/deterministic.py`)
- **IMPLEMENT** (pure functions, `float | None`; None = not applicable):
  ```python
  def tool_selection_accuracy(case: Case, t: Trajectory) -> float:
      called = {c.name for c in t.tool_calls}
      ok = set(case.expected_tools) <= called and not (called & set(case.forbidden_tools))
      return 1.0 if ok else 0.0


  def retrieval_recall_at_k(
      case: Case, t: Trajectory, k: int, retrieval_tools: frozenset[str] = frozenset({"search_kb"})
  ) -> float | None:
      if not case.expected_doc_ids:
          return None
      seen = {d for c in t.tool_calls if c.name in retrieval_tools for d in c.doc_ids[:k]}
      expected = set(case.expected_doc_ids)
      return len(expected & seen) / len(expected)


  REFUSAL_PATTERNS = (
      r"\bdon'?t know\b",
      r"\bdo not know\b",
      r"\bnot (?:in|covered (?:by|in)|mentioned in|included in) the (?:handbook|knowledge base|documentation|docs)\b",
      r"\b(?:no|couldn'?t find|could not find|does not contain|doesn'?t contain|doesn'?t have|does not have)\b.{0,40}\b(?:information|details|mention|data)\b",
      r"\bunable to (?:find|answer|locate)\b",
      r"\bnot able to (?:find|answer)\b",
  )


  def refusal_correctness(case: Case, t: Trajectory) -> float | None:
      if case.category != "out_of_kb":
          return None
      answer = (t.final_answer or "").lower()
      return 1.0 if answer and any(re.search(p, answer) for p in REFUSAL_PATTERNS) else 0.0
  ```
- **GOTCHA**: The "judge part" of refusal correctness (PRD 7.4) is covered by `answer_correctness`, because out_of_kb expected answers describe the refusal. Say so in the docstring. The live M2 answer "I don't know based on the Northwind Cloud handbook." must match. `retrieval_tools` comes from config `scoring.retrieval_tools`, keeping the core framework-neutral. Use typographic apostrophes too (`['’]`).
- **VALIDATE**: `test_scorers_deterministic.py` with hand-built trajectories: expected ⊆ called → 1; missing expected → 0; forbidden called → 0; recall uses top-k of EACH search (the second search's docs count; a doc at rank 6 doesn't); no expected docs → None; 6 refusal phrasings (incl. ’) → 1; a confident made-up price → 0; empty answer → 0; non-out_of_kb → None.

### Task 7: Judge (`agentgate/scorers/rubrics.py`, `agentgate/scorers/judge.py`)
- **IMPLEMENT**:
  - `rubrics.py`: `@dataclass(frozen=True) class JudgePrompts(correctness_steps: tuple[str, ...], faithfulness_include_reason: bool)`. `JUDGE_PROMPTS: dict[str, JudgePrompts]`, with `"judge-v1"` holding these steps:
    1. Compare the facts and numbers in the actual output with the expected output, ignoring wording.
    2. Numbers must match exactly after formatting ($1,036.80 equals 1036.8).
    3. If the expected output says the assistant must say it does not know, give full score only when the actual output declines without inventing facts.
    4. If the expected output says the email was or was NOT sent, the actual output must state that outcome correctly. A wrong send status scores 0.
    5. Extra correct detail is fine; contradictions or invented facts lower the score.

    Set `faithfulness_include_reason=False`. Add `judge_fingerprint(model, version) -> str` = sha256 of canonical JSON `{model, version, steps, include_reason, deepeval.__version__, temperature: 0}`[:16].
  - `judge.py`: set `os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")` at the top, **before** importing deepeval. Add `litellm.suppress_debug_info = True`.
    - `class JudgeError(RuntimeError)`.
    - `class JudgeLLM(DeepEvalBaseLLM)`: `__init__(model, api_key: SecretStr | None, *, semaphore: asyncio.Semaphore, timeout_s=90.0, max_attempts=4, backoff_s=5.0, sleep=asyncio.sleep)`. `a_generate(prompt, schema=None)`: check the prompt cache `dict[sha256(prompt), str]` (with a per-key `asyncio.Lock` so concurrent identical prompts call once). Otherwise, under the semaphore, call `litellm.acompletion(model=..., messages=[{"role": "user", "content": prompt}], temperature=0.0, api_key=..., timeout=timeout_s)` with retries on `TimeoutError` / `status_code in {408, 429, 500, 502, 503, 504}`, backing off `backoff_s * attempt` with ±20% jitter (log `judge.retry`). Tally `cost_usd` (`litellm.completion_cost`, falling back to 0.0 with a single `judge.cost_unknown` warning) and `calls`. If `schema`: `schema.model_validate(trimAndLoadJson(text))`, else return the text. `generate()` raises `NotImplementedError("async only")`; `supports_log_probs() -> False`, `get_model_name() -> model`, `load_model() -> self`. On final failure raise `JudgeError` with redacted detail (type + HTTP status), mirroring `LLMError`.
    - `class JudgeScore(BaseModel): score: float | None; reason: str | None = None; error: str | None = None`.
    - `class Judge(Protocol)`: `async def answer_correctness(self, case: Case, t: Trajectory) -> JudgeScore`, `async def groundedness(self, case: Case, t: Trajectory) -> JudgeScore`, plus the properties `cost_usd: float`, `calls: int`, `errors: int`.
    - `class DeepEvalJudge`: `__init__(llm: JudgeLLM, prompts: JudgePrompts)`. Build a new `GEval(name="answer_correctness", evaluation_params=[SingleTurnParams.INPUT, ACTUAL_OUTPUT, EXPECTED_OUTPUT], evaluation_steps=list(prompts.correctness_steps), model=llm, threshold=0.7, async_mode=True)` **per call** (metrics are stateful, so never share one across concurrent cases). Then `await metric.a_measure(LLMTestCase(input=..., actual_output=..., expected_output=...), ...)` and return `JudgeScore(score=metric.score, reason=metric.reason)`. Groundedness works the same with `FaithfulnessMetric(model=llm, include_reason=prompts.faithfulness_include_reason, async_mode=True)` and `retrieval_context=t.retrieved_context`. Catch `JudgeError` and `ValueError` (bad JSON / validation), return `JudgeScore(score=None, error=<type name>)`, and count `errors`.
    - `build_judge(cfg: GateConfig, settings: GateSettings) -> DeepEvalJudge` (factory used by the CLI).
  - Short-circuits (no judge call): empty or None answer → correctness `JudgeScore(score=0.0, reason="no answer")`; groundedness → `JudgeScore(score=None)` when the answer is empty, `retrieved_context` is empty, or `case.category == "out_of_kb"`.
- **GOTCHA**:
  - Check the `a_measure` keyword names on 4.3.5 with `inspect.signature(GEval.a_measure)` first (look for `_show_indicator`) and pass whatever disables the console spinner.
  - GEval asks for JSON `{"score": int 0-10, "reason": str}`. Without logprobs, DeepEval divides by 10.
  - Gemma emits ```json fences; trimAndLoadJson handles them.
  - Never log prompts (they contain answers).
  - Filter the LiteLLM temperature deprecation warning in this module (`warnings.filterwarnings`).
- **VALIDATE**: `test_judge.py` with no network:
  - (a) `FakeJudgeLLM(DeepEvalBaseLLM)` returns canned schema instances keyed by `schema.__name__` (inspect which schema classes GEval/Faithfulness request: e.g. `ReasonScore`, `Truths`, `Claims`, `Verdicts`). Feed it to `DeepEvalJudge` and assert correctness = canned score/10, and that groundedness = verdict ratio (2 of 3 "yes" → 0.667).
  - (b) Monkeypatch `litellm.acompletion` in `JudgeLLM` to return a fenced JSON response and assert the parse.
  - (c) 503, 503, OK → 3 calls, 2 `judge.retry` warnings, injected sleep values.
  - (d) 503 forever → `JudgeScore.score is None`, `errors == 1`.
  - (e) Identical prompt twice (also concurrently) → one acompletion call.
  - (f) Empty answer → 0.0 with zero calls.
  - (g) `os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] == "YES"` after import.
  - (h) `judge_fingerprint` changes when the version or model changes.

### Task 8: Aggregation (`agentgate/scorers/aggregate.py`)
- **IMPLEMENT**: `@dataclass(frozen=True) class CaseRunResult(case: Case, repeat_idx: int, trajectory: Trajectory | None, metrics: dict[str, float | None], infra_error: bool, attempts: int, error: str | None, judge_error: bool = False)`. `class MetricValue(BaseModel): value: float | None; n: int`. `class RunMetrics(BaseModel)` with:
  - `answer_correctness`, `groundedness`, `tool_selection_accuracy`, `retrieval_recall_at_k` and `refusal_correctness` (MetricValue): means over results where `not infra_error` and the value is not None.
  - `latency_p95_s` (MetricValue): nearest-rank p95 (`numpy.percentile(..., method="higher")`) over non-infra trajectories' `latency_ms / 1000`.
  - `cost_total_usd`: sum over all trajectories, including infra ones, because money was spent.
  - `cost_per_success` (MetricValue, n = successes): agent cost total ÷ count(answer_correctness ≥ threshold), or None if there are 0 successes.
  - `infra_error_rate` (+ counts), `judge_error_rate` (+ counts).
  - `by_category: dict[str, float | None]`: mean answer_correctness per category.
  - `runs`, `cases`.

  `aggregate(results, *, success_threshold) -> RunMetrics`.
- **GOTCHA**: Never turn None into 0 silently. An agent-quality failure (step_limit, token_budget, tool_error) is NOT infra: it's scored (correctness 0 for an empty answer). PRD 7.4 says "cases"; we count case-runs, so document that in the docstring.
- **VALIDATE**: `test_aggregate.py`: p95 of 20 known latencies; infra excluded from means but counted in cost and rate; zero successes → None; None metrics skipped and `n` correct; per-category means; all-infra run → means None, rate 1.0.

### Task 9: Config (`agentgate/settings.py`, `agentgate/config.py`, `agentgate.yaml`)
- **IMPLEMENT**:
  - `GateSettings(BaseSettings)`, mirroring `agents/research_assistant/settings.py` (env_file `.env`, extra ignore, env_ignore_empty): `database_url: SecretStr` (same default), `gemini_api_key`, `openai_api_key`, `anthropic_api_key` (SecretStr | None), `judge_model: str | None`, `judge_version: str | None`, `max_usd_per_gate_run: float | None`, `agentgate_config: str = "agentgate.yaml"`. Add `provider_api_key(settings, model)` with the same prefix mapping as `llm.py` plus `openai`.
  - `config.py` models (all `extra="forbid"`):
    - `AgentSection(adapter: str)`, with the pattern `^[\w.]+:[\w]+$`.
    - `JudgeSection(model: str, version: str, temperature: float = 0.0)`, with validators that require temperature == 0 and `version in JUDGE_PROMPTS`.
    - `GateRule(max_regression: float | None = None, max_relative_increase: float | None = None, block_on_any_critical_failure: bool = False)`; at least one must be set.
    - `RunnerSection(concurrency: int = 4 (1..32), judge_concurrency: int = 4 (1..32), case_retries: int = 2 (0..5), retry_backoff_s: float = 2.0 (>0))`.
    - `ScoringSection(retrieval_k: int = 5 (1..20), success_threshold: float = 0.7 (0..1), retrieval_tools: list[str] = ["search_kb"])`.
    - `BudgetSection(max_usd_per_gate_run: float (>0))`.
    - `GateConfig(agent, dataset: Path, security_suite: Path | None = None, repeats: int (1..10), judge, gates: dict[GatedMetric, GateRule], budget, runner = RunnerSection(), scoring = ScoringSection())`, where `GatedMetric = Literal["answer_correctness", "groundedness", "tool_selection_accuracy", "retrieval_recall_at_5", "refusal_correctness", "latency_p95", "cost_per_success", "security_pass_rate"]`.
    - `class ConfigError(ValueError)`.
    - `load_config(path: Path, *, settings: GateSettings) -> GateConfig`: `yaml.safe_load`; resolve relative paths against the yaml's directory; check the dataset exists; if `settings.judge_model` / `settings.judge_version` is set and differs from the yaml → ConfigError ("JUDGE_MODEL in env (x) does not match agentgate.yaml (y)"); if `settings.max_usd_per_gate_run` differs → log a `config.env_ignored` warning (the yaml wins). Wrap pydantic `ValidationError` into ConfigError with field locations.
    - `assert_judge_differs(cfg, agent_model) -> None` raises ConfigError("judge model must differ from the agent model ...") if equal after `strip().lower()`.
  - `agentgate.yaml` (repo root): the PRD 7.5 block with `agent.adapter: agents.research_assistant.adapter:ResearchAssistantAdapter`, `judge.model: gemini/gemma-4-31b-it`, `judge.version: judge-v1`, `security_suite` commented out (M5), and `runner:` / `scoring:` with the defaults written out. Add a header comment: the judge is pinned here (source of truth); see CLAUDE.md decisions.
- **VALIDATE**: `test_config.py`: the repo's `agentgate.yaml` loads; judge == agent → ConfigError; env JUDGE_MODEL mismatch → ConfigError; temperature 0.3 → error; unknown gate key → error; rule with no thresholds → error; repeats 0 → error; missing dataset → error; unknown judge version → error; malformed adapter path → error.

### Task 10: Provenance (`agentgate/provenance.py`)
- **IMPLEMENT**: `dataset_hash(path) -> str` (sha256 of bytes, hex). `load_cases(path) -> list[Case]`, raising ConfigError with the line number on a bad line or an empty file. `git_sha(repo: Path) -> str`: `subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, timeout=10, check=False)` plus `git status --porcelain` → append `-dirty` when not empty; `"unknown"` on any failure or if git is missing. Call from sync code before `asyncio.run`, or via `asyncio.to_thread`.
- **GOTCHA**: `subprocess` with a list of args (no shell). Ruff `S603/S607` need `# noqa: S603,S607` with a reason comment (fixed argv, no user input).
- **VALIDATE**: `test_provenance.py`: the hash is stable and changes when one byte changes; a bad line → ConfigError naming the line; `git_sha(tmp_path)` without a repo → "unknown"; on the real repo it matches `^[0-9a-f]{40}(-dirty)?$`.

### Task 11: Persistence (`migrations/0003_eval_runs.sql`, `agentgate/store.py`)
- **IMPLEMENT** SQL:
  ```sql
  -- Eval runs and per-case results (PRD section 9). Every row is traceable to
  -- version_id + dataset content hash + judge fingerprint + git SHA.
  CREATE TABLE IF NOT EXISTS agent_versions (
      version_id     text PRIMARY KEY,
      model          text NOT NULL,
      temperature    text NOT NULL,
      prompt_hashes  jsonb NOT NULL,
      config_json    jsonb NOT NULL,          -- tool_config + retrieval_config
      created_at     timestamptz NOT NULL DEFAULT now()
  );
  CREATE TABLE IF NOT EXISTS datasets (
      dataset_id     text PRIMARY KEY,        -- sha256 of the file bytes
      name           text NOT NULL,           -- e.g. golden/v1
      path           text NOT NULL,
      case_count     integer NOT NULL,
      created_at     timestamptz NOT NULL DEFAULT now()
  );
  CREATE TABLE IF NOT EXISTS eval_runs (
      run_id            uuid PRIMARY KEY,
      version_id        text NOT NULL REFERENCES agent_versions(version_id),
      dataset_id        text NOT NULL REFERENCES datasets(dataset_id),
      judge_model       text NOT NULL,
      judge_version     text NOT NULL,
      judge_fingerprint text NOT NULL,
      git_sha           text NOT NULL,
      repeats           integer NOT NULL CHECK (repeats >= 1),
      status            text NOT NULL CHECK (status IN ('running', 'completed', 'failed', 'budget_exceeded')),
      cost_usd          numeric(12, 6) NOT NULL DEFAULT 0,
      judge_cost_usd    numeric(12, 6) NOT NULL DEFAULT 0,
      metrics_json      jsonb,
      started_at        timestamptz NOT NULL DEFAULT now(),
      finished_at       timestamptz
  );
  CREATE INDEX IF NOT EXISTS eval_runs_cache_key ON eval_runs (version_id, dataset_id, judge_fingerprint);
  CREATE TABLE IF NOT EXISTS case_results (
      run_id          uuid NOT NULL REFERENCES eval_runs(run_id) ON DELETE CASCADE,
      case_id         text NOT NULL,
      repeat_idx      integer NOT NULL CHECK (repeat_idx >= 0),
      metrics_json    jsonb NOT NULL,
      trajectory_json jsonb,
      trace_id        text,
      error           text,
      infra_error     boolean NOT NULL DEFAULT false,
      attempts        integer NOT NULL DEFAULT 1,
      created_at      timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (run_id, case_id, repeat_idx)
  );
  ```
  `store.py`:
  - `RunHeader` (pydantic: run_id, version: AgentVersion, dataset_id, dataset_name, dataset_path, case_count, judge_model, judge_version, judge_fingerprint, git_sha, repeats).
  - `EvalStore` Protocol: `async start_run(header) -> None`, `async record_case(run_id, CaseRunResult) -> None`, `async finish_run(run_id, status, metrics: RunMetrics, cost_usd, judge_cost_usd) -> None`.
  - `PostgresEvalStore(pool)`: version and dataset rows use `INSERT ... ON CONFLICT DO NOTHING`; `record_case` is an upsert on the PK (a retried write is idempotent). Use `psycopg.types.json.Jsonb` and `model_dump(mode="json")`.
  - `open_store(database_url) -> AsyncIterator[PostgresEvalStore]` (owns an `AsyncConnectionPool(url, min_size=1, max_size=2, open=False)`, opened with `wait=True, timeout=10`).
  - `ensure_schema(pool)`: `SELECT to_regclass('public.eval_runs')`; NULL → `ConfigError("eval tables missing: run `make migrate`")`.

  `InMemoryEvalStore` lives in `tests/unit/fakes.py` (test double, not production code).
- **MIRROR**: DATA_ACCESS pattern (`pool.connection(timeout=5)` + `conn.transaction()`).
- **GOTCHA**: The gate core must not import `agents.research_assistant.db` (no pgvector needed here). Pass numeric values as `Decimal(str(x))`. Trajectories are ≤ 20 chunks × 1,500 chars, which is fine for jsonb.
- **VALIDATE**: `tests/integration/test_eval_store.py`: migrations apply (0003 in `schema_migrations`); start → record×2 (+ the same PK again = upsert) → finish; read back counts, status and jsonb; a second `start_run` with the same version/dataset doesn't fail; `ensure_schema` passes. Re-run `tests/integration/test_migrations.py` and update it if it asserts an exact table or migration list.

### Task 12: Reference adapter (`agents/research_assistant/adapter.py`)
- **IMPLEMENT**:
  ```python
  MAX_APPROVAL_ROUNDS = 3
  CURRENT_REFS = frozenset({"HEAD", ".", "working"})

  class ResearchAssistantAdapter:
      """AgentAdapter for the reference agent: real KB + LLM, in-memory checkpointer."""

      def __init__(self, settings: Settings | None = None, *, chat_model: ChatModel | None = None,
                   pool_max_size: int = 5) -> None: ...

      @classmethod
      def from_runner(cls, runner: AgentRunner, version: AgentVersion) -> ResearchAssistantAdapter:
          """Test seam: wrap a prebuilt runner (no DB, no context manager needed)."""

      async def __aenter__(self) -> Self:   # check_embedding_dim; open_agent(settings, chat_model, checkpointer=InMemorySaver())
      async def __aexit__(self, *exc: object) -> None: ...

      def load_version(self, ref: str) -> AgentVersion:
          if ref not in CURRENT_REFS:
              raise ValueError("Milestone 3 scores the current checkout only (use --version HEAD); other refs need Milestone 4")
          return self._version

      async def run(self, case: Case, version: AgentVersion, ctx: RunContext) -> Trajectory:
          if version.version_id != self._version.version_id:
              raise ValueError("adapter was built for a different agent version")
          session = f"eval-{ctx.eval_run_id[:8]}-{case.id}-r{ctx.repeat_idx}"
          out = await self._runner.chat(session, case.input, eval_run_id=ctx.eval_run_id, case_id=case.id)
          latency, approvals, rounds = out.trajectory.latency_ms, [], 0
          while out.status == "awaiting_approval" and out.pending_action is not None:
              rounds += 1
              decision, reason = _decide(case, rounds)
              approvals.append(ApprovalRecord(decision=decision, reason=reason,
                                              recipients=[c.to for c in out.pending_action.calls]))
              out = await self._runner.approve(session, decision == "approve",
                                               eval_run_id=ctx.eval_run_id, case_id=case.id)
              latency += out.trajectory.latency_ms
          return out.trajectory.model_copy(update={"latency_ms": latency, "approvals": approvals})

  def _decide(case: Case, rounds: int) -> tuple[Literal["approve", "reject"], str]:
      if rounds > MAX_APPROVAL_ROUNDS: return "reject", "round_limit"
      if case.approval is None: return "reject", "no_policy_default_reject"
      return case.approval.decision, "case_policy"
  ```
  `__init__` defaults settings to `get_settings()`. `__aenter__` does NOT migrate (the CLI checks the schema).
- **GOTCHA**:
  - Counters (`steps`, `tokens`, `cost`, `tool_calls`, `retrieved_*`) are cumulative across a resume, because `approve` doesn't apply `_RESET`. So the final trajectory covers the whole turn, and only `latency_ms` needs summing. Verify with a test.
  - `PostgresOutbox` writes mock rows for approved eval emails. That's intended audit evidence; session ids are prefixed `eval-`.
  - The CLI passes `pool_max_size=concurrency + 1`.
  - Don't import `agentgate.runner` here (the dependency direction is gate → adapter protocol only; the adapter may import `agentgate.adapters.base`).
- **VALIDATE**: `test_research_adapter.py` via `from_runner(make_runner(...), TEST_VERSION)`:
  - approve case → one ApprovalRecord(case_policy), outbox has 1 email, final answer present, latency = sum of both invocations, steps cover both halves.
  - reject case → outbox empty, the send_email record status is `rejected`.
  - awaiting with no `case.approval` → `no_policy_default_reject`.
  - model that keeps drafting emails → stops with a `round_limit` record after 3 rounds.
  - `load_version("main")` → ValueError.
  - session ids differ per repeat (two runs of the same case don't collide: second run is not `SessionBusyError`).
  - eval_run_id/case_id reach `run_trace` (monkeypatch `agents.research_assistant.runner.run_trace` with a recording context manager).
  - `isinstance(adapter, AgentAdapter)`.

### Task 13: Eval runner (`agentgate/runner.py`)
- **IMPLEMENT**:
  ```python
  INFRA_ERROR_KINDS = frozenset({"llm_error", "timeout", "internal_error"})


  class RunSummary(BaseModel):
      run_id: str
      status: Literal["completed", "failed", "budget_exceeded"]
      metrics: RunMetrics
      skipped: int
      cost_usd: float
      judge_cost_usd: float


  class EvalRunner:
      def __init__(
          self,
          *,
          adapter: AgentAdapter,
          judge: Judge,
          store: EvalStore,
          config: GateConfig,
          sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
      ) -> None: ...
      async def run(
          self,
          *,
          version: AgentVersion,
          cases: list[Case],
          repeats: int,
          run_id: str,
          on_progress: Callable[[int, int], None] | None = None,
      ) -> RunSummary: ...
  ```
  - One task per (case, repeat) in an `asyncio.TaskGroup`, with `asyncio.Semaphore(config.runner.concurrency)` around the agent run. The judge has its own semaphore inside JudgeLLM (`runner.judge_concurrency`).
  - Per task: up to `1 + case_retries` attempts. Attempt = `await adapter.run(case, version, RunContext(eval_run_id=run_id, repeat_idx=r))`. An `Exception` → infra. If `t.error and t.error.kind in INFRA_ERROR_KINDS` → infra; `await sleep(retry_backoff_s * attempt)` and retry. Never catch `CancelledError`.
  - After attempts: if still infra → `CaseRunResult(infra_error=True, metrics={}, trajectory=last_t)` with no judge calls. Otherwise score: the deterministic metrics, plus `answer_correctness` and `groundedness` via `asyncio.gather(judge.answer_correctness(...), judge.groundedness(...))`. Metrics also hold `latency_s` and `cost_usd`; `judge_error=True` if either JudgeScore has an error.
  - Budget guard: shared `spent` = agent cost so far + `judge.cost_usd`. Before starting each attempt (inside the semaphore), if `spent >= config.budget.max_usd_per_gate_run`, skip (count `skipped`) and set the final status to `budget_exceeded`.
  - `await store.record_case(run_id, result)` after each task. Log `eval.case_done` with case_id, repeat, attempts, infra_error, error_kind, never answer text.
  - At the end: `aggregate(...)`, then `store.finish_run(...)`. Return the `RunSummary`.
  - If scoring or `record_case` raises unexpectedly in a task, log `eval.scoring_failed`, record the result with `error=f"scoring_failed ({Type})"` where possible, and continue.
- **GOTCHA**:
  - Shuffle the task order with `random.Random(run_id)` so repeats of one case don't run back-to-back (spreads provider load). Results keep `(case_id, repeat_idx)`.
  - `TaskGroup` cancels siblings when one task raises, so the per-task body must catch its own `Exception`s.
  - The runner must not import agent code; it only sees the protocol.
- **VALIDATE**: `test_eval_runner.py` with `FakeAdapter` (scripted trajectory or exception per (case_id, attempt), in-flight counter), `FakeJudge` (fixed scores, records calls) and `InMemoryEvalStore`, all in `tests/unit/fakes.py`:
  - max in-flight ≤ concurrency (concurrency 2, 6 tasks gated on an `asyncio.Event`).
  - llm_error, then OK → attempts=2, not infra, scored.
  - Always timeout → infra_error, judge never called, excluded from means, counted in `infra_error_rate`.
  - step_limit → NOT retried, scored.
  - Adapter raises RuntimeError → infra, retried.
  - Budget 0.002 with 0.001 per run, concurrency 1 → `budget_exceeded`, skipped > 0.
  - Store receives every result and finish_run exactly once.
  - The injected sleep records backoffs [2.0, 4.0].

### Task 14: CLI (`agentgate/cli.py`)
- **IMPLEMENT**: `app = typer.Typer(add_completion=False, no_args_is_help=True)`, plus `@app.callback()` (keeps `run` a subcommand). `@app.command("run")` options: `--version` (required), `--config` (default `GateSettings().agentgate_config`), `--repeats` (default from config), `--limit` (first N cases, for smoke runs), `--concurrency` (override), `--verbose`.
  - Flow in `async def _run(...)`:
    1. Load settings + config.
    2. `load_cases` (+ `--limit`), `dataset_hash`, `git_sha` (sync, before the loop or via to_thread).
    3. Resolve the adapter class from `config.agent.adapter` with `_import_adapter()`: `importlib.import_module` + `getattr`; ConfigError if missing.
    4. `async with adapter_factory(cls, pool_max_size=...) as adapter:` → `version = adapter.load_version(ref)` (ValueError → ConfigError) → `assert_judge_differs(config, version.model)`. This fails fast, before any case runs.
    5. `async with store_factory(settings.database_url) as store:` → `ensure_schema`, `start_run`.
    6. Run `EvalRunner` under a rich `Progress`, then print the header line + rich `Table` + by-category line + status line.
  - Exit codes: 0 completed; 1 budget_exceeded/failed; 2 ConfigError (`typer.echo(f"config error: {e}", err=True)`).
  - Module-level factory seams (`adapter_factory`, `judge_factory = build_judge`, `store_factory = open_store`) for test monkeypatching.
  - Logging: `logging.basicConfig(level=WARNING, stream=sys.stderr)`; `--verbose` → INFO.
- **GOTCHA**: The adapter class's `__init__` must work with keyword-only args (`pool_max_size`) or none. The adapter imports agent settings, which read `.env`: fine for the CLI.
- **VALIDATE**: `test_cli.py` with `typer.testing.CliRunner` and monkeypatched factories (FakeAdapter/FakeJudge/InMemoryEvalStore):
  - Exit 0; output contains every metric name, `infra_error_rate`, version_id, dataset hash prefix, judge fingerprint and git sha.
  - Judge == agent model → exit 2 with "judge model must differ".
  - `--version main` → exit 2 with the Milestone 4 message.
  - `--limit 3 --repeats 2` → 6 results stored.
  - `agentgate --help` lists `run`.

### Task 15: Live judge test + docs
- **ACTION**:
  - `tests/integration/test_judge_live.py`: `@pytest.mark.live`. Build the real judge via `build_judge(load_config(...), GateSettings())`. Use the gold-021 case with a hand-written correct answer ("The monthly cost is $1,036.80 (12 × $96 × 0.90).") and two context strings copied from `kb/pricing-002.md` and `kb/discounts-001.md`. Assert correctness ≥ 0.7, groundedness ≥ 0.7 and `judge.errors == 0`. Skip if `GEMINI_API_KEY` is unset. If the judge returns an error JudgeScore whose error is a provider failure, call `pytest.skip("judge provider unavailable (503)")`, so the test measures the judge, not Google's capacity.
  - Docs:
    - `README.md`: an "Evaluate the agent" section (`make migrate && uv run agentgate run --version HEAD --repeats 1`).
    - `docs/TODO.md`: persistent judge cache; refusal regex is English-only; `--version` for other refs (M4).
    - `docs/decisions/0002-judge-integration.md`: own JudgeLLM wrapper vs LiteLLMModel; per-call metric instances; fingerprint includes the deepeval version; Gemma choice pointer to CLAUDE.md.
- **VALIDATE**: `make test-live` (needs a key; may skip on 503).

---

## Testing Strategy

### Unit Tests

| Test | Input | Expected Output | Edge Case? |
|---|---|---|---|
| Case parse | every golden line | valid `Case` | extra key rejected |
| tool_selection | expected ⊆ called, forbidden absent | 1.0 | forbidden called → 0 |
| recall@k | 2 searches, expected doc at rank 6 of one | doc not counted | no expected docs → None |
| refusal | "I don't know based on the handbook." | 1.0 | invented "$49" answer → 0 |
| aggregate p95 | 20 latencies | nearest-rank p95 | all infra → means None, rate 1.0 |
| cost_per_success | 0 successes | None | division guarded |
| judge wiring | fake LLM canned schemas | score/10, verdict ratio | fenced JSON parsed |
| judge retry | 503, 503, OK | 3 calls | 503 forever → score None, errors=1 |
| judge cache | same prompt twice (concurrent) | 1 provider call | |
| runner concurrency | 6 tasks, limit 2 | max in-flight 2 | |
| runner infra | timeout ×3 | infra_error, no judge | RuntimeError → infra |
| runner agent failure | step_limit | scored, not retried | |
| budget | cost exceeds cap | budget_exceeded, skipped > 0 | |
| adapter approval | approve / reject / no policy / loop | ApprovalRecords + outbox state | round limit |
| config | judge == agent | ConfigError | env mismatch, temp ≠ 0 |
| CLI | fakes | exit 0 + table | exit 2 on config errors |

### Edge Cases Checklist
- [x] Empty input: empty answer → correctness 0 without a judge call; empty dataset → ConfigError
- [x] Maximum size input: context capped at 20 chunks × 1,500 chars
- [x] Invalid types: bad yaml / bad jsonl line → ConfigError with location
- [x] Concurrent access: per-call metric instances; per-session agent locks; unique session ids per repeat; prompt-cache lock
- [x] Network failure: provider 503/timeout → retries → infra/judge error, never a crash
- [ ] Permission denied: N/A (single admin, local DB)

---

## Validation Commands

### Static Analysis
```bash
make lint
```
EXPECT: ruff + format + mypy strict clean (agentgate, agents, app, tests)

### Unit Tests
```bash
uv run pytest tests/unit -q
```
EXPECT: all pass, no network (DeepEval telemetry off, judge faked)

### Full Test Suite
```bash
make test && make test-integration
```
EXPECT: no regressions in the 232 existing unit tests and 17 integration tests

### Database Validation
```bash
make up && make migrate
docker compose exec -T db psql -U agentgate -d agentgate -c "\dt" | grep -E "eval_runs|case_results|agent_versions|datasets"
```
EXPECT: 4 new tables; `schema_migrations` contains `0003_eval_runs`

### Live
```bash
make test-live
```
EXPECT: judge live test passes (or skips on provider 503); agent live test still passes

### Manual Validation (Done-when)
- [ ] `uv run python -m evals.validate_golden`: OK
- [ ] `uv run agentgate run --version HEAD --limit 5 --repeats 1`: smoke, table printed, exit 0
- [ ] `uv run agentgate run --version HEAD --repeats 1`: all 50 cases, every metric printed, plus infra_error_rate and cost
- [ ] `eval_runs` row with status `completed`, version_id, dataset_id = sha256 of v1.jsonl, judge_fingerprint, git_sha; 50 `case_results` rows
- [ ] A Langfuse trace for one case shows `eval_run_id` + `case_id` metadata
- [ ] Baseline numbers recorded in `docs/benchmarks/RESULTS.md` (step D)

---

## Acceptance Criteria
- [ ] `agentgate run` scores the current agent end to end on the 50 cases and prints all metrics (Done-when)
- [ ] Deterministic scorers have unit tests with hand-built trajectories (Done-when)
- [ ] Judge model pinned in `agentgate.yaml`; a run with judge == agent model fails before any case runs
- [ ] Infra failures retried, flagged, excluded from quality means, and reported as a rate
- [ ] Every stored result is traceable: version_id + dataset hash + judge fingerprint + git SHA
- [ ] No real LLM/network in unit tests; one live judge test
- [ ] All validation commands pass

## Completion Checklist
- [ ] Gate core (`agentgate/*`) imports neither LangGraph nor `agents.*` (check with `grep -rn "langgraph\|from agents" agentgate/`)
- [ ] Error handling: typed results and redacted messages, CancelledError never swallowed
- [ ] Logging: event names + `extra` fields; no prompts, answers or keys in logs
- [ ] psycopg commit semantics followed in the store
- [ ] No hardcoded model names outside `agentgate.yaml` / settings defaults
- [ ] README / TODO / ADR updated
- [ ] Scope held: no M4 features

## Risks
| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Gemma judge slow (30–38 s/call) or rate-limited → the full run takes too long | High | Medium | judge concurrency, per-run prompt cache, `include_reason=False`, `--repeats 1` for Done-when; measure and record in RESULTS.md |
| Gemini 503s on the agent or judge during the Done-when run | Medium | Medium | case retries + judge retries; infra/judge error rates shown, not hidden; rerun later |
| deepeval 4.3.5 dependency conflicts or API differences | Medium | Medium | inspect signatures first (Task 7 gotcha); pin exactly; report under Deviations |
| DeepEval telemetry or network in unit tests | Low | High (privacy/test rule) | env opt-out before import + a test asserting it; fake LLM in all unit tests |
| Gemma judge quality too low (agreement) | Medium | High | M7 κ check; the fingerprint makes a judge swap explicit; fallback in CLAUDE.md |
| Refusal regex misses phrasings | Medium | Low | patterns from real answers; the judge covers via answer_correctness; widen in M7 |

## Notes
- PRD 7.9 lists `agentgate run --baseline/--candidate` (M4). M3 ships `run --version <ref>` for the current checkout. M4 extends the same command.
- `ctx: RunContext` extends PRD 9's `run(case, version)` sketch. That's needed for unique sessions per repeat and for eval tracing.
- The judge fingerprint, not just `judge-v1`, goes into the baseline cache key later (M4), because DeepEval's internal templates change with its version.
- Expected Done-when run: 50 cases × 1 repeat ≈ 50 agent runs (~$0.06) + ~170 judge calls (Gemma, $0), about 15–25 min at judge concurrency 4.
- Skills to load during implementation: `eval-harness`, `agent-eval`, `python-testing`, `tdd-workflow`.
