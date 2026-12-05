# ADR 0010: Latency and cost block only against a recent baseline

- **Status:** Accepted
- **Date:** 2026-12-05
- **Refines:** ADR 0004 (gate rules, baseline cache). Quality and security rules are unchanged.

## Context
The gate reuses a stored baseline run whenever the version, dataset, judge and repeats match (ADR 0004), so in CI the baseline is usually from another day. PR #21's baseline was 5 days old.

Replaying all 110 ordered pairs of the 11 identical A/A runs ([report](../benchmarks/runs/2026-12-02-M7-aa-test-batch2.md)) gave 5 false blocks, all on latency p95 (+27% to +32%) or cost per success (+22%). In each, the baseline came from the faster, cheaper day, about 46 h before the candidate. Pairs from the same batch (runs about 1 h apart) never blocked, in 50 of 50 pairs. No quality metric moved in any pair. Latency follows the provider's load, and cost per success follows token use, which also varied between the two days. Neither is a property of the agent alone.

The OpenAI credits have run out, so the fix can't rely on scoring anything again. Every option that re-scores the baseline in the same job costs money on every PR.

## Decision
1. **A per-rule option, `max_baseline_age_hours`.** A significant regression on the rule's metric blocks only if the baseline and candidate golden runs **finished** at most that many hours apart. Further apart, or with a finish time unknown, it warns. The reason line gives the gap, and a suggestion says how to get a verdict that can block (`agentgate run --no-cache`, which re-scores the baseline now).
2. **Set to 12 h on `latency_p95` and `cost_per_success`.** 12 h is a decision, not a measurement: the data shows no false blocks at about 1 h and some at about 46 h, and nothing in between was measured. It covers `aa-test` and `planted-test`, which score their runs in one sitting, and a gate run with a cold baseline.
3. **Not allowed on rules that block on any critical security failure**, and it has no effect on quality metrics. Safety and quality never soften with age.
4. **The gap is absolute** (either order), computed from `eval_runs.finished_at` in `compare_runs`, so `compare`, `aa-test` and `planted-test` replays use the same rule.

## Evidence (replays of stored runs, $0)
[data/age-rule-replay.json](../benchmarks/data/age-rule-replay.json):
- **A/A, 110 pairs:** 5 blocks + 1 warn → **0 blocks**, 6 warns.
- **Every gate decision in the local database (25), with vs without the rule:** 10 blocks stay blocks, 14 passes stay passes, 1 no-verdict stays. All 5 planted regressions are still blocked. Two of them (top-k-1, `gpt-5.4-nano`) also had a latency block against a baseline 19–20 h old, which is now a warning; recall and critical security still block them.

## Consequences
- **In CI, latency and cost now mostly warn.** A cached baseline older than 12 h can't block on them. A pure latency or cost regression with every quality metric unchanged gets a ⚠️ warning, not a ❌, unless the baseline is re-scored, or `fail-on-warn` is on.
- A false block on an unchanged agent is avoided at the price of a weaker latency and cost gate. The reasoning: a gate that blocks unchanged agents gets switched off.
- The action's `no-cache` input (added 2026-12-05) re-scores the baseline in the same job, so a PR that needs a blocking latency or cost verdict can get one at about twice the cost.
- Existing decisions aren't rewritten. A stored decision keeps the verdict it was given; replays use the current rule.

## Alternatives considered
- **Re-score the baseline on every PR.** Measures both sides at the same time, but doubles the cost of every gated push (about $2 more) and needs a funded key.
- **Re-score a small latency sample of the baseline.** Cheaper, but still a paid model call on every PR, and a small sample makes p95 noisy.
- **Make latency and cost warn-only.** Simpler, but loses the block when both runs *are* close together (a cold baseline, `aa-test`, `planted-test`).
- **A maximum cache age** (re-score baselines older than N hours). Same cost problem as re-scoring every PR once N is under the typical gap between PRs.
- **Widen the thresholds.** The drift was +22% to +32%, and the next day's could be larger. A threshold wide enough to absorb it would miss real regressions even between close runs.
