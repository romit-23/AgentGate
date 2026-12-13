### Power: how big a drop can the gate catch?

`agentgate power --effect E [--cases N] [--repeats K] [--metric m]` simulates the gate's own rule
(block when Δ < −t and the 95% CI excludes 0, `agentgate/gate/policy.py`) with its own seeded
paired bootstrap (`agentgate/stats/bootstrap.py`), on per-case scores measured on real runs. By
default the variance comes from the demo bundle: 5 golden runs of one agent version (bb3de7a4,
`openai/gpt-5.4-mini`, judge `openai/gpt-5.2`), 50 cases × 3 repeats each. `--run ID` with
`--database-url` reads other stored runs (read-only). No model is called. Runtime about 2 s.

On the bundle (2000 draws × 10000 resamples, seed 20261127, threshold 0.05):

| Metric | Cases × repeats | Power at a true drop of 0.05 | Smallest drop blocked with 80% power |
|---|---|---|---|
| answer_correctness | 50 × 3 | 48% | 0.062 |
| tool_selection_accuracy | 50 × 3 | 35% | 0.057 |
| retrieval_recall_at_5 | 42 × 3 | 38% | 0.054 |
| groundedness (warn-only) | 42 × 3 | 48% | 0.061 |

answer_correctness at other sizes (smallest drop blocked with 80% power):

| Cases | 1 repeat | 3 repeats | 5 repeats |
|---|---|---|---|
| 20 | 0.120 | 0.068 | 0.062 |
| 50 | | 0.062 | |
| 100 | 0.063 | 0.057 | 0.057 |

What it means: at the shipped size (50 cases × 3 repeats) the standard error of Δ is about
0.014, so the significance bar (1.96 × 0.014 ≈ 0.027) is below the 0.05 threshold. The threshold,
not the noise, decides what is caught: a true drop just over 0.05 is blocked about half the time,
one of 0.06 or more at least 80% of the time. More cases or repeats barely help here; they matter
below about 30 cases or with a single repeat. With no true change the simulated false-block rate
is 0.0–0.1% (the A/A test measured 0 of 10, RESULTS.md §8).

Limits: the variance is one agent's, on one judge and one dataset. The simulation assumes the drop
is the same on every case; a drop concentrated on a few cases varies more, so real power is lower.
Repeats are pooled across runs, so day-to-day drift of a metric is not modelled.

The PR comment can show the same figure for each metric from the comparison's own CI, with the
closed form `mde_from_interval` in `agentgate/stats/power.py`
(MDE = max(t, 1.96·se) + 0.84·se, se = CI width / 3.92); it agrees with the simulation within a
few thousandths at 50 × 3.
