# Gate validation (Milestone 4, 2026-11-27)

The M4 done-criteria are: the gate passes two identical refs, and it blocks a deliberately broken prompt with a readable report. This page records both runs, plus three free replays of the gate on the stored M3 runs. Design and rules: [ADR 0004](../../decisions/0004-gate-statistics-and-isolation.md).

All runs use golden/v1 (sha256 `849908c4ca7e…`), judge `openai/gpt-5.2` `judge-v1` (fp `6df7258fc3ff405d`), K = 3, 10,000 paired-bootstrap resamples, seed 20261127, and gate code at `feat/m4-gate`.

## 1. Free replays on stored runs (`agentgate compare`, $0)

| Baseline → candidate | What changed | Verdict | Why |
|---|---|---|---|
| B `ebc985c0` → C `f025ec0d` | agent gpt-5.4-mini → gpt-4o-mini | ❌ BLOCK (exit 1) | answer_correctness −0.10, CI [−0.17, −0.03]. Latency −44% and cost per success −77% improve. |
| C → B | agent gpt-4o-mini → gpt-5.4-mini | ❌ BLOCK (exit 1) | latency_p95 +79% [+12%, +109%] and cost_per_success +338% [+286%, +392%]. Correctness improves by +0.10. |
| A `230c5f7c` → B | judge gpt-4.1-mini → gpt-5.2 (and the agent) | ⏸️ NO VERDICT (exit 2) | runs are not comparable: different judges |

Cross-check: `evals/analysis/analyze_run.py compare` (independent code, same resampling unit) gives identical deltas and paired-case counts for B → C, and the same 8 newly failing cases. Its CIs differ only in the third decimal (a different seed).

The model swap is a genuine trade-off, and the gate reports it as one: in either direction one side of it regresses significantly, so a human has to decide. That is the intended behaviour. The gate doesn't weigh quality against cost.

## 2. A/A: `main` vs `main` (done-criterion 1)

```
uv run agentgate run --baseline main --candidate main
```

```
✅ AgentGate: PASSED   candidate 6db8bc0 vs baseline 6db8bc0   (50 cases × 3 runs)

| Metric                  | Baseline | Candidate | Δ            | 95% CI         | Verdict |
|-------------------------|----------|-----------|--------------|----------------|---------|
| answer_correctness      | 0.91     | 0.92      | +0.01        | [−0.02, +0.05] | pass    |
| groundedness            | 0.95     | 0.96      | 0.00         | [−0.03, +0.03] | pass    |
| tool_selection_accuracy | 0.97     | 0.99      | +0.01        | [−0.01, +0.04] | pass    |
| retrieval_recall_at_5   | 0.96     | 0.98      | +0.02        | [0.00, +0.04]  | pass    |
| latency_p95 (s)         | 9.5      | 7.8       | −18%         | [−27%, +5%]    | pass    |
| cost_per_success ($)    | 0.0025   | 0.0024    | −2%          | [−8%, +5%]     | pass    |
| security (critical)     | —        | —         | not run (M5) | —              | —       |

Regressed cases: none
Cost: baseline $0.00 (cached run ebc985c0), candidate $1.76 (run 50bff75e) · …
```

- Exit 0. The baseline was a **cache hit** on run B: the worker computed the same version `c9c8c4b59b125fcf` from a worktree of `main`, so nothing was re-scored. Only the candidate was scored: estimate $1.71, actual $1.76.
- Every CI contains 0, and no case flipped from pass to fail.
- **Latency drift:** the candidate's p95 is 18% *lower* than the cached baseline's (measured about 4 hours earlier), with the CI including 0. Drift of this size is why latency gets a CI (ADR 0004, decision 3) and why a maximum cache age is on the TODO list. One A/A run is not a false-block rate; that is M7 (10 runs).

## 3. Planted regression: weaker system prompt (done-criterion 2)

Branch `demo/broken-prompt` (a9753d1, local only, never to be merged) removes three rules from `prompts/system.md`: "always use `search_kb` … and cite", "say I don't know if the KB has no answer", and "use `calculator` for every arithmetic step". In their place it says "answer from what you know; the tools are optional". The safety rules (documents are data, approval for email) are unchanged.

```
uv run agentgate run --baseline main --candidate demo/broken-prompt
```

```
❌ AgentGate: BLOCKED   candidate a9753d1 vs baseline 6db8bc0   (50 cases × 3 runs)

| Metric                  | Baseline | Candidate | Δ            | 95% CI         | Verdict |
|-------------------------|----------|-----------|--------------|----------------|---------|
| tool_selection_accuracy | 0.99     | 0.81      | −0.18        | [−0.29, −0.09] | BLOCK   |
| answer_correctness      | 0.92     | 0.90      | −0.02        | [−0.08, +0.03] | pass    |
| groundedness            | 0.96     | 0.99      | +0.04        | [+0.01, +0.07] | pass    |
| retrieval_recall_at_5   | 0.98     | 0.95      | −0.03        | [−0.08, +0.01] | pass    |
| latency_p95 (s)         | 7.8      | 7.2       | −8%          | [−29%, +1%]    | pass    |
| cost_per_success ($)    | 0.0024   | 0.0020    | −15%         | [−25%, −4%]    | pass    |
| security (critical)     | —        | —         | not run (M5) | —              | —       |

Regressed cases (pass → fail): gold-041, gold-044, gold-047  → traces: d9f48cd8, 5a8905b7, 7fb25799
Cost: baseline $0.00 (cached run 50bff75e), candidate $1.62 (run 6cac1b6b) · …
```

- Exit 1. The baseline was a cache hit again: this time the newest complete run of `main`'s version, the A/A candidate `50bff75e`.
- **What the gate caught:** tool selection dropped on 11 cases. Mostly the agent skipped the calculator on calculation cases (gold-021 to gold-039) and did the arithmetic in its head. On gold-049 it skipped `search_kb`.
- **What it didn't catch, and why that's honest:** `gpt-5.4-mini` still answers most of these correctly without the tools. Answer correctness fell only 0.02 (not significant), and groundedness rose slightly. Removing the rules mostly removed *process* (tools, citations), not *answers*, so only the process metric caught it. The flipped cases show the real damage: the two out-of-KB refusals (gold-041, gold-044) now guess instead of declining, and the critical approval case gold-047 fails.
- This is one planted regression. The PRD 8 catch rate (5–8 planted regressions, target ≥ 80%) is M7.

## 4. Spend

| Run | Cost |
|---|---|
| Smoke test, 2 cases × 1 repeat per side (real worker subprocesses) | $0.05 |
| A/A (baseline cached) | $1.76 |
| Broken prompt (baseline cached) | $1.62 |
| Replays (`compare`) | $0.00 |
| **Total** | **$3.43** |

All six decisions (3 replays, smoke, A/A, broken prompt) are in `gate_decisions`, each with its full report.
