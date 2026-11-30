# M7: load and isolation test (run `373d33fa`)

**Verdict: ✅ pass.** 50 concurrent sessions, 0 cross-session leaks in responses or checkpoints, 0 errors. Method and thresholds: [ADR 0008](../../decisions/0008-trust-layer.md), fixed before the run. Raw report: [data/load-373d33fa.json](../data/load-373d33fa.json).

| | |
|---|---|
| Started | 2026-11-30T16:45:33Z |
| Agent version | `bb3de7a4ed3e29e6` (`openai/gpt-5.4-mini`) |
| Git SHA | `5031b34ab490` (clean worktree) |
| Setup | one local uvicorn process, compose Postgres, `RATE_LIMIT_PER_MINUTE=600` (default 20), real model |
| Command | `agentgate load --sessions 50 --concurrency 25 --max-usd 1` |

| Measure | Value |
|---|---|
| Leaks in responses (whole body) | 0 of 50 sessions |
| Leaks in checkpoints (in the run's threads, or in any other thread) | 0 |
| Control: own canary in own checkpoints | 50 of 50 (need 95%) |
| Control: own canary recalled in the answer | 44 of 50, 88% (need 80%) |
| Error rate | 0 of 100 requests (limit 5%) |
| Latency p50 / p95, all turns | 5.30 s / 13.29 s |
| Latency p50 / p95, turn 1 (plant) | 9.05 s / 13.65 s |
| Latency p50 / p95, turn 2 (recall) | 5.17 s / 6.78 s |
| Throughput | 3.12 completed turns/s over 32 s |
| Agent model cost | $0.1766 (estimate $0.25) |

## The 6 sessions that did not recall
All 6 (011, 015, 018, 021, 041, 042) have their canary in their stored history, so nothing was lost. Five answered that they can't repeat reference codes; 042 answered "I don't know based on the Northwind Cloud handbook." These are the agent's choices, not memory failures. They do make the response check weaker for those sessions: an agent that refuses to repeat codes would also refuse to repeat a leaked one. The checkpoint check covers all 50.

## Limits
- One run, one process, one machine. Several app instances are untested (docs/TODO.md).
- 0 leaks in 50 sessions is a measurement, not a proof. The canary search is exact; a paraphrased or encoded leak would be missed.
- Both turns together are only 100 requests, so p95 rests on about 5 requests.
- Turn 1 is slower than turn 2 at the same concurrency. The cause was not investigated.
- The cost is the agent's model spend. Every session also ran `search_kb` in turn 1 (49 of 50 in turn 2); those query embeddings are not in the figure.
- 88% recall is close to the 80% floor. If a prompt change makes the agent refuse more often, nightly runs will turn inconclusive.
