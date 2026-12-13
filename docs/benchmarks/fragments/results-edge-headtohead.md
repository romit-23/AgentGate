## Head-to-head replay of four gates (v0.3.0)

Full report: [runs/2026-12-13-edge-headtohead.md](runs/2026-12-13-edge-headtohead.md). `agentgate edge-test`, source: database (the stored runs, read-only through DATABASE_URL). 11 stored runs of version `bb3de7a4ed3e29e6`, $0 (no model calls).

| Gate | False blocks: 110 ordered pairs (not independent) | 10 sequential trials | 5 disjoint pairs |
|---|---|---|---|
| (1) threshold only | 0 of 110 | 0 of 10 (≤ 26%) | 0 of 5 (≤ 45%) |
| (2) any drop | 95 of 110 | 10 of 10 | 5 of 5 |
| (3) current policy | 0 of 110 | 0 of 10 (≤ 26%) | 0 of 5 (≤ 45%) |
| (4) policy + Holm | 0 of 110 | 0 of 10 (≤ 26%) | 0 of 5 (≤ 45%) |

Catch rate on injected drops (answer_correctness / tool_selection_accuracy):

| Gate | −0.02 | −0.05 | −0.08 | −0.10 |
|---|---|---|---|---|
| (1) threshold only | 5% / 2% | 50% / 42% | 95% / 98% | 100% / 100% |
| (2) any drop | 86% / 84% | 100% / 100% | 100% / 100% | 100% / 100% |
| (3) current policy | 5% / 2% | 42% / 38% | 66% / 72% | 85% / 86% |
| (4) policy + Holm | 5% / 2% | 27% / 17% | 49% / 46% | 64% / 70% |

Catch rate: share of draws blocked on the metric after its per-case scores were lowered by that much (1000 draws each, on random ordered A/A pairs). Bounds are one-sided 95% Clopper-Pearson; the ordered pairs are not independent and get none.

**What it shows.** On these 11 runs the A/A noise is small next to the 0.05 threshold. The SD of Δ is 0.018 for answer_correctness and 0.015 for tool_selection_accuracy, and the worst of 110 pairs is −0.041. As a result, the threshold alone had the same false blocks as the current policy (none in any sample; honest bound ≤ 45% on 5 disjoint pairs) and caught more real regressions above the threshold: 95–98% against 66–72% at −0.08, and 100% against 85–86% at −0.10. That is the trade-off of the 95% CI, measured. Here it gave no measurable protection and cost catches. Holm across the three blocking metrics cost more (64–70% at −0.10) for no measured gain, and stays out of the policy. Blocking on any drop is unusable: it blocked 95 of 110 A/A pairs. Not tested here: noisier settings (fewer cases, K=1), where the threshold alone would start to block unchanged agents, and drops spread evenly over cases rather than concentrated in a few.
