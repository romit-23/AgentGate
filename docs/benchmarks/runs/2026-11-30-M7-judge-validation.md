# M7: judge validation (sample `ea0795cf0727`)

**Verdict: ❌ fail.** The judge agrees with the human on answer correctness (κ = 0.81) but not well enough on groundedness (κ = 0.42, target 0.6). Method and thresholds were fixed before any label existed: [ADR 0008](../../decisions/0008-trust-layer.md). Raw report: [data/judge-validation-ea0795cf.json](../data/judge-validation-ea0795cf.json).

| | |
|---|---|
| Judge | `openai/gpt-5.2`, `judge-v1`, fingerprint `6df7258fc3ff405d` |
| Dataset | `golden/v1`, `849908c4ca7e` |
| Sample | 35 answers, one per case, from 8 stored runs (13859f54, 3dcf42e4, 50bff75e, 6cac1b6b, bf60238c, d8929da9, ebc985c0, f025ec0d), drawn at git `c0e37f7` |
| Labels | [evals/human_labels.jsonl](../../../evals/human_labels.jsonl): one human, blind, 35 of 35, 0 unsure, 18 minutes (median 29 s between answers) |
| Cost | $0 |

| Metric | Labeled | Agreement | κ | 95% CI | Verdict |
|---|---|---|---|---|---|
| answer_correctness | 35 | 91% | **0.81** | [0.55, 1.00] | pass |
| groundedness | 33 | 82% | **0.42** | [0.00, 0.77] | **fail** |

| answer_correctness | human: pass | human: fail |
|---|---|---|
| judge: pass | 22 | 1 |
| judge: fail | 2 | 10 |

| groundedness | human: pass | human: fail |
|---|---|---|
| judge: pass | 24 | 0 |
| judge: fail | 6 | 3 |

Re-weighted to the judge's own fail rates (approximate): correctness 95% agreement, κ 0.70; groundedness 97% agreement, κ 0.49. No other judge threshold from 0.5 to 1.0 brings groundedness to 0.6 (range 0.37–0.48).

Both intervals are wide. For correctness the point estimate passes, but the interval reaches below 0.6. For groundedness only 3 answers were failed by the human, so κ moves a lot with each label.

## Why groundedness fails
All 6 disagreements go one way: **the judge fails answers the human accepts.** It passed nothing the human failed (0 of 24).

Five of the six (gold-031, 032, 033, 034, 037) are calculations whose number came from the `calculator` tool. The inputs are in the retrieved text and the arithmetic follows; the judge scored them 0.00–0.50. DeepEval's Faithfulness sees the retrieved text but not the tool results.

**Corrected later the same day:** this report first said a computed total "looks unsupported" to the judge. That can't be the mechanism. Faithfulness fails a claim only when the context *contradicts* it; a claim the context merely doesn't mention is "borderline" and, as configured, counts as grounded. So the judge read the totals as contradictions (its reasons weren't stored). It also means `judge-v1` can pass fabricated claims the context never mentions ([ADR 0009](../../decisions/0009-groundedness-judge.md)).

 The sixth (gold-022) is a multi-hop answer the judge scored 0.67, just under the threshold.

Exploratory, split after seeing the result (not the pre-registered test):

| Answers | n | Agreement | κ |
|---|---|---|---|
| used the calculator | 9 | 44% | 0.15 |
| did not | 24 | 96% | 0.65 (no usable CI: 1–2 failures) |

Across all 8 stored runs (1,003 answers with a groundedness score):

| Answers | n | judge fails groundedness | mean score |
|---|---|---|---|
| used the calculator | 230 | 30 (13.0%) | 0.902 |
| did not | 773 | 9 (1.2%) | 0.994 |

30 of the 39 groundedness failures are calculator answers, and the judge itself scored 19 of those 30 as correct.

This corrects run C §7, which concluded that switching to `gpt-5.2` "largely solved" the problem. That held for the runs compared then; run 50bff75e has 5 such answers.

## What this means for the gate
- **answer_correctness:** usable, with a wide interval.
- **groundedness:** not validated. In this sample its errors are false alarms, but the sample held only 3 human failures, and by design `judge-v1` doesn't penalize claims the context never mentions. Both a false block and a missed fabrication are possible. The metric is now warn-only (ADR 0009).
- **A hidden incentive:** an agent that stops using the calculator can look better grounded. The planted regression 6cac1b6b did exactly that (5 scored calculator answers instead of 31).
- Baseline and candidate are graded the same way, so part of the bias cancels in the paired comparison. It does not cancel when a change alters how often the calculator is used.

## Limits
- One rater, who built the agent and the golden set. Human-human agreement is unknown.
- The labeling rule "arithmetic worked out from supported facts counts as supported" was chosen when the labeling helper was written; the judge's template has no such rule. The disagreement is therefore about the metric's definition as much as the judge's skill.
- 35 answers, 1 of them out-of-KB: little is known about how the judge grades refusals.

## Next step (not done)
`judge-v2`: give Faithfulness the calculator calls and results along with the retrieved text. It changes the judge fingerprint, so baselines must be re-scored. It must be validated on a **fresh** sample: this one was selected by judge-v1's failures and has now been read.
