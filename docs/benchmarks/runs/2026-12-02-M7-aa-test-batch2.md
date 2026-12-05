# M7: A/A test, 6 more trials (10 in total)

**Result: 0 of 6 new trials blocked, 0 warned. With the first batch ([4 trials](2026-12-01-M7-aa-test.md)), 0 of 10.** The 95% upper bound on the false-block rate is **26%**. That meets the PRD's 0 of 10 target, but it isn't a measured 0%. Raw data: [data/aa-bb3de7a4-batch2.json](../data/aa-bb3de7a4-batch2.json), all pairs: [data/aa-bb3de7a4-all-pairs.json](../data/aa-bb3de7a4-all-pairs.json).

**Replaying all 110 ordered pairs of the 11 identical runs gave 104 pass, 1 warn and 5 blocks.** Every one of the 6 that didn't pass paired runs from different days, and each block was on latency or cost, never on quality. A baseline cached on a fast day can block an unchanged agent on a slow day. See [Day-to-day drift](#day-to-day-drift-the-finding-that-matters).

| | |
|---|---|
| Command | `agentgate aa-test --version main --trials 6` (run without `--report-json`; the JSON was extracted from `gate_decisions` and `eval_runs` on 2026-12-03) |
| Version | `bb3de7a4ed3e29e6`, the same as batch 1 (`openai/gpt-5.4-mini`) |
| Gate | git `780816e` with untracked files in the tree (`-dirty`; no tracked file changed, and the `version_id` hashes the agent's content, so the measurement is unaffected). K=3, dataset `849908c4ca7e`, judge `judge-v1` `6df7258fc3ff405d`, security suite `security/v1` |
| Time | 2026-12-02 about 22:45–23:42 IST, back to back, about 1 day 22 h after batch 1 |
| Cost | $11.89 for 6 golden and 6 security runs (estimate ~$12.25). Batch 1's last run (`0f93ed7b`) was reused as the first baseline |
| Data quality | 0 infra errors and 0 judge errors in 1,350 case-runs. 10 `step_limit` agent failures, under the 5% rule |

| Trial | Verdict | Baseline → candidate | correctness | groundedness | tool selection | recall@5 | latency p95 | cost/success | security |
|---|---|---|---|---|---|---|---|---|---|
| 5 | ✅ pass | 0f93ed7b → 3fa48054 | −0.009 | −0.007 | 0.000 | 0.000 | −2% | −16% | 0 |
| 6 | ✅ pass | 3fa48054 → df736c13 | +0.013 | +0.011 | −0.013 | +0.012 | −12% | −2% | 0 |
| 7 | ✅ pass | df736c13 → 08303e8b | −0.013 | −0.023 | +0.007 | −0.020 | +4% | +5% | 0 |
| 8 | ✅ pass | 08303e8b → 6b571e9e | −0.007 | +0.030 | −0.027 | +0.012 | −3% | +7% | 0 |
| 9 | ✅ pass | 6b571e9e → ce5e2bd2 | −0.007 | −0.034 | +0.027 | 0.000 | +6% | +5% | 0 |
| 10 | ✅ pass | ce5e2bd2 → f63ed378 | +0.025 | +0.017 | −0.013 | +0.004 | −3% | −1% | 0 |

Thresholds: −0.05 for the 0–1 metrics, +25% latency, +20% cost. Decisions 8fcac8c5, 39ed4a31, 7cc05b04, b14d0695, a995cd9e, 159d4754. Every critical security case passed in every repeat of the 6 new security runs (20 cases × 3 × 6).

## All pairs of the 11 runs

`pair_verdicts` (the function `aa-test` uses for its pair table) was run on every ordered pair of the 11 golden runs and their security runs. Database reads only, $0.

| Baseline from → candidate from | Pairs | Pass | Warn | Block |
|---|---|---|---|---|
| batch 1 → batch 1 | 20 | 20 | 0 | 0 |
| batch 2 → batch 2 | 30 | 30 | 0 | 0 |
| batch 1 → batch 2 | 30 | 30 | 0 | 0 |
| **batch 2 → batch 1** | 30 | 24 | **1** | **5** |
| **All** | **110** | **104** | **1** | **5** |

| Baseline → candidate | Verdict | Reason |
|---|---|---|
| df736c13 → fb8dc321 | block | latency_p95 +32% [+13%, +51%] |
| 08303e8b → fb8dc321 | block | latency_p95 +27% [+3%, +44%] |
| 6b571e9e → fb8dc321 | block | latency_p95 +31% [+3%, +48%] |
| df736c13 → abd2c544 | block | cost_per_success +22% [+10%, +35%] |
| df736c13 → 0f93ed7b | block | cost_per_success +22% [+9%, +36%] |
| f63ed378 → fb8dc321 | warn | latency_p95 +28% [−9%, +50%] |

The pairs share runs, so they aren't 110 independent trials, and 4.5% isn't a false-block rate. The batch-1 ↔ batch-1 subset is the 20 pairs in the first report.

## Day-to-day drift: the finding that matters

| Batch 1 (2026-12-01, ~00:00 IST) → batch 2 (2026-12-02, ~23:00 IST), 5 and 6 runs | Batch 1 | Batch 2 |
|---|---|---|
| answer_correctness | 0.891–0.933 | 0.901–0.929 |
| groundedness | 0.956–0.977 | 0.955–0.988 |
| latency p95 | 7.6–9.2 s | 7.0–7.9 s |
| cost per success | $0.0026–0.0027 | $0.0022–0.0026 |

- **Quality metrics didn't drift.** In all 110 pairs, no quality metric warned or blocked. Over the 11 runs, answer_correctness spans 0.042 against a threshold of 0.05, the same span as in batch 1.
- **Latency and cost did.** Batch 2 was faster and cheaper per success. When a fast batch-2 run is the baseline, the slowest batch-1 run (`fb8dc321`, the cold first baseline, p95 9.2 s) and two higher-cost runs cross the +25% and +20% thresholds with CIs that exclude 0.
- **In CI this is the normal case.** A cached baseline was scored on another day by design. The 10 sequential trials can't show this, because each trial's baseline was scored minutes before its candidate. The M4 TODO "latency drift against a cached baseline" is now observed, not hypothetical.
- **Fixed on 2026-12-05 by [ADR 0010](../../decisions/0010-time-dependent-metrics.md):** latency and cost block only when both runs finished within 12 h of each other. Replayed, the 110 pairs give 0 blocks and 6 warnings ([data](../data/age-rule-replay.json)). The tables above show the verdicts under the rule in force when the trials ran.

## Limits
- **10 trials, not independent.** Each baseline is the previous trial's candidate, as with the real cache, so the 26% bound is optimistic.
- One agent version, one provider, K=3. Two batches about two days apart is the only measure of drift.
- Groundedness is warn-only (ADR 0009) and couldn't block. It didn't warn either.
- No more trials can be run on this stack: the OpenAI credits that paid for the agent and judge ran out after this batch.
