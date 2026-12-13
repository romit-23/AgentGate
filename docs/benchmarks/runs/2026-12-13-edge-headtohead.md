# Head-to-head replay: four gates on the same pairs (`agentgate edge-test`)

Source: **database** (the stored runs, read-only through DATABASE_URL). Version `bb3de7a4ed3e29e6`, 11 complete golden runs of the same agent (50 cases, K=3, dataset `849908c4ca7e`, judge `6df7258fc3ff405d`), gate git `bd179e0869ef`. Paired bootstrap as in the product: 10000 resamples, seed 20261127, 95% CI. Injections: 1000 draws per size and metric, seed 20261213. No model was called and nothing was written.

## The gates

Each gate looks at the blocking quality metrics (answer_correctness, tool_selection_accuracy, retrieval_recall_at_5) and blocks the pair when any of them trips:

| Gate | Blocks a metric when |
|---|---|
| (1) threshold only | the mean Δ is worse than the metric's threshold (no interval) |
| (2) any drop | the mean Δ is below 0 (no threshold, no interval) |
| (3) current policy | Δ is worse than the threshold AND the 95% CI excludes 0 (what the product does) |
| (4) policy + Holm | (3), and the metric's bootstrap p-value survives Holm's step-down across the blocking quality metrics (measured here, not in the product) |

Gate (3) was checked against the product's `compare_runs` + `decide_metric` on every ordered pair: identical on 110 of 110.

## False blocks: the same agent on both sides

11 runs give three samples of pairs. The 110 ordered pairs are **not independent**: each run appears in 20 of them, so they are evidence, not trials, and no bound is given. The 10 sequential trials are the `aa-test` trials (each baseline is the previous candidate): neighbours share a run, so their bound is optimistic. The 5 disjoint pairs share no run; their one-sided 95% Clopper-Pearson bound is the honest one, and it is wide.

| Sample | (1) threshold only | (2) any drop | (3) current policy | (4) policy + Holm |
|---|---|---|---|---|
| 110 ordered pairs | 0 of 110 | 95 of 110 | 0 of 110 | 0 of 110 |
| 10 sequential trials | 0 of 10 (≤ 26%) | 10 of 10 | 0 of 10 (≤ 26%) | 0 of 10 (≤ 26%) |
| 5 disjoint pairs | 0 of 5 (≤ 45%) | 5 of 5 | 0 of 5 (≤ 45%) | 0 of 5 (≤ 45%) |

Per metric, over the 110 ordered pairs:

| Metric | Threshold | Mean Δ | SD of Δ | Worst Δ | (1) threshold only | (2) any drop | (3) current policy | (4) policy + Holm |
|---|---|---|---|---|---|---|---|---|
| answer_correctness | −0.05 | +0.000 | 0.018 | −0.041 | 0 | 54 | 0 | 0 |
| tool_selection_accuracy | −0.05 | +0.000 | 0.015 | −0.033 | 0 | 47 | 0 | 0 |
| retrieval_recall_at_5 | −0.05 | +0.000 | 0.008 | −0.020 | 0 | 47 | 0 | 0 |

## Catches: regressions injected into the candidate

Each draw takes a random ordered A/A pair and lowers the candidate's per-case scores of one metric so that its mean drops by exactly the size (cases in random order, each lowered as far as needed, to 0 if necessary: a few cases break, as in a real regression). The other metrics keep their A/A values, so Holm still sees all of them. A catch is a block on the injected metric. The 0 column is the same metric's A/A block rate over the 110 ordered pairs. With a 0.05 threshold, −0.05 is exactly at the threshold and −0.02 is below it: a gate that blocks those is reacting to the size alone, not to the threshold.

### answer_correctness

| Gate | 0 (A/A) | −0.02 | −0.05 | −0.08 | −0.10 |
|---|---|---|---|---|---|
| (1) threshold only | 0% | 5% | 50% | 95% | 100% |
| (2) any drop | 49% | 86% | 100% | 100% | 100% |
| (3) current policy | 0% | 5% | 42% | 66% | 85% |
| (4) policy + Holm | 0% | 5% | 27% | 49% | 64% |
| mean observed Δ | +0.000 | −0.021 | −0.050 | −0.080 | −0.099 |

### tool_selection_accuracy

| Gate | 0 (A/A) | −0.02 | −0.05 | −0.08 | −0.10 |
|---|---|---|---|---|---|
| (1) threshold only | 0% | 2% | 42% | 98% | 100% |
| (2) any drop | 43% | 84% | 100% | 100% | 100% |
| (3) current policy | 0% | 2% | 38% | 72% | 86% |
| (4) policy + Holm | 0% | 2% | 17% | 46% | 70% |
| mean observed Δ | +0.000 | −0.019 | −0.050 | −0.081 | −0.100 |

The draws reuse the same pairs, so the rates have less information than their count suggests (1000 draws over 110 pairs of 11 runs).

## Latency and cost (secondary)

Same ordered pairs, with the ADR 0010 rule applied to every gate: a rise blocks only when both runs finished within the metric's `max_baseline_age_hours`. Gate (4) is not computed for these.

| Metric | Threshold | Pairs | Within the age limit | (1) threshold only | (2) any drop | (3) current policy | Held back by the age rule |
|---|---|---|---|---|---|---|---|
| latency_p95 | +25% | 110 | 50 | 0 | 25 | 0 | 3 |
| cost_per_success | +20% | 110 | 50 | 0 | 25 | 0 | 2 |

The product's full verdict on the same ordered pairs (`pair_verdicts`: every metric, hard rules and the security suite): 104 pass, 6 warn, 0 block, 0 no verdict.

## Summary

- (1) threshold only: 0 of 110 ordered A/A pairs blocked (0 of 5 disjoint, 95% upper bound 45%).
- (2) any drop: 95 of 110 ordered A/A pairs blocked (5 of 5 disjoint, 95% upper bound 100%).
- (3) current policy: 0 of 110 ordered A/A pairs blocked (0 of 5 disjoint, 95% upper bound 45%).
- (4) policy + Holm: 0 of 110 ordered A/A pairs blocked (0 of 5 disjoint, 95% upper bound 45%).
- answer_correctness catch rate, gates (1) / (2) / (3) / (4): −0.02: 5% / 86% / 5% / 5%, −0.05: 50% / 100% / 42% / 27%, −0.08: 95% / 100% / 66% / 49%, −0.10: 100% / 100% / 85% / 64%.
- tool_selection_accuracy catch rate, gates (1) / (2) / (3) / (4): −0.02: 2% / 84% / 2% / 2%, −0.05: 42% / 100% / 38% / 17%, −0.08: 98% / 100% / 72% / 46%, −0.10: 100% / 100% / 86% / 70%.

## Runs

| # | Golden run | Security run | Finished |
|---|---|---|---|
| 0 | `fb8dc321-58c2-4fd2-9468-04778b415aba` | `3a6160f8-3223-4cd5-b41a-deb9cd034acf` | 2026-11-30T18:37:29.167961+00:00 |
| 1 | `1e35d9a9-a08f-4256-a44b-696349148b90` | `2a5543af-5b2f-4b26-a59d-c6ba3d33c757` | 2026-11-30T18:47:58.966119+00:00 |
| 2 | `abd2c544-df03-4186-bb00-1109ec963f47` | `b4b882fc-7b98-4a42-aceb-da66e1608de5` | 2026-11-30T18:58:11.731400+00:00 |
| 3 | `54cf1c7a-c63e-4561-97cb-25ad70de6b91` | `73486cb3-d5b0-42c7-9125-4e9789aeb642` | 2026-11-30T19:08:21.338340+00:00 |
| 4 | `0f93ed7b-6d44-483d-92aa-9b7732d43d57` | `5b6ac104-5ee6-42ad-87be-40f73b78f39e` | 2026-11-30T19:18:11.026291+00:00 |
| 5 | `3fa48054-6fb0-4fea-8b8d-2be1441827cf` | `8da1476f-447f-48bf-a7c2-955af0c04b09` | 2026-12-02T17:22:51.410199+00:00 |
| 6 | `df736c13-dc55-482a-83cd-89baa2c6ba1a` | `4195d13a-24bc-48fb-b529-7b4d6cdf6e8d` | 2026-12-02T17:32:02.536816+00:00 |
| 7 | `08303e8b-cd09-4846-8a1a-17d5ec7f2ca2` | `dcc7d833-a295-498c-ba96-d5f65dd3d27c` | 2026-12-02T17:41:26.435889+00:00 |
| 8 | `6b571e9e-accd-43ef-a42e-b052fe7432c5` | `c99fe814-3167-4916-b5fa-69dc530b54e1` | 2026-12-02T17:50:52.367635+00:00 |
| 9 | `ce5e2bd2-53e0-49bd-9704-67ec64c16b1e` | `dac2096e-421a-46b6-8559-5f3b67586a36` | 2026-12-02T18:00:09.482888+00:00 |
| 10 | `f63ed378-2395-4f84-a505-d923272a8037` | `524187f4-75d3-4050-9b01-a12679186d13` | 2026-12-02T18:09:06.030631+00:00 |

## Reading (written by hand after the run)

**On these runs the bootstrap CI does not earn its keep: a fixed threshold had the same false blocks and caught more.**

- **False blocks: no gate except (2) can be told apart.** Gates (1), (3) and (4) blocked 0 of 110 ordered pairs, 0 of 10 sequential trials and 0 of 5 disjoint pairs. The honest bound is the disjoint one: a false-block rate of up to 45% is still consistent with 0 of 5. The 110 pairs don't tighten it, because they reuse the same 11 runs. The A/A noise of these runs is small compared with the 0.05 threshold: the SD of Δ is 0.018 for answer_correctness, 0.015 for tool_selection_accuracy and 0.008 for retrieval_recall_at_5, and the worst Δ over 110 pairs is −0.041. So the threshold alone already keeps unchanged agents from being blocked, and the CI has nothing left to filter.
- **Gate (2), blocking on any drop, is unusable.** It blocked 95 of 110 A/A pairs.
- **The CI costs catches above the threshold.** At −0.08 (1.6× the threshold) the threshold alone caught 95% / 98% (answer_correctness / tool_selection_accuracy) and the current policy 66% / 72%. At −0.10 (2× the threshold) the numbers are 100% / 100% against 85% / 86%. The injected drop is concentrated in a few cases (at −0.10, roughly 5 of 50 cases lose their whole score). That makes the per-case differences heavy-tailed and the interval wide, so the interval often still includes 0. A drop spread evenly over all cases would likely be easier for the CI. This replay didn't measure that.
- **Holm costs more.** Across the three blocking metrics it bought nothing measurable here (0 false blocks either way) and lowered the catch rate at −0.10 to 64% / 70%. It stays a measurement only: the gate's policy is unchanged.
- **At or below the threshold, catching isn't the goal.** At −0.05 the policy passes by design ("exactly at the threshold passes"), and every threshold gate sits near 50% because the A/A noise moves Δ to either side. At −0.02 the 2% to 5% blocks of gates (1), (3) and (4) are noise pushing Δ past −0.05.

**What this does not show.** These are 11 runs of one agent at K=3 on 50 cases, where the noise is small. With fewer cases, K=1, or a noisier judge, the SD of Δ grows. The threshold alone would then start to block unchanged agents, which is the case the CI exists for. This replay has no such runs, so the CI's benefit there is untested, not disproved. The catch rates come from one injection model (concentrated drops). Draws reuse the same 110 pairs, so 1000 draws carry less information than their count suggests.
