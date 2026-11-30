# ADR 0008: How the judge is validated and how isolation is tested

- **Status:** Accepted
- **Date:** 2026-11-30
- **Scope:** Milestone 7, phase 1 (PRD 7.7 and 8). A/A trials, planted regressions and repeat sensitivity are phase 2.

## Context
The gate's quality metrics come from an LLM judge of the same vendor as the agent (ADR 0003), and the API's sessions share one process, one pool and one checkpoint store. Both are assumptions until measured. Every threshold below was fixed before any label or load run existed.

## Decisions: judge validation
1. **Stored answers only.** The judge's scores come from complete golden runs under the production judge fingerprint. Validation calls no model, so it costs nothing and measures the scores the gate really used.
2. **An enriched sample of 35, at most one answer per case.** The judge fails about 9% of answers on correctness (107 of 1,200 rows), so a random 35 would hold about three failures and kappa would be dominated by chance. The draw takes up to 8 cases with a judge-failed groundedness row (the scarcer class), then cases with a judge-failed correctness row until up to 12 are in, then judge-passed answers by category mix. At least 33 have a groundedness score, so a few unsure labels still leave the 30 that decision 6 requires. Presentation order is shuffled; the draw is seeded.
3. **Blind.** The labeling screen never shows the judge's score, the run, the version or the case id, and `judge-sample` doesn't print the mix. The scores are in the sample file (so validation needs no database): the labeler must not open it before finishing.
4. **Binary decisions.** The judge passes an answer at ≥ 0.7, the config's `success_threshold`, on both metrics. The human answers yes, no or unsure, with the judge's own correctness rubric on screen. Unsure answers are left out and counted.
5. **Headline: Cohen's κ per metric on the labeled sample, target ≥ 0.6,** with a bootstrap 95% CI over answers. Also reported: agreement, the confusion matrix, κ at other thresholds, and agreement and κ re-weighted to the judge's population fail rate.
6. **Fewer than 30 usable labels, or an undefined κ, is `incomplete`, never a pass.**
7. **Labels belong to one sample,** by the content hash of its file. A sample file is never overwritten.

## Decisions: load and isolation
1. **Black box over HTTP.** `agentgate load` knows only `POST /v1/chat`; the gate still imports no agent code. The checkpoint scan reads the checkpoint tables over plain SQL.
2. **Two turns with a barrier.** All sessions plant a canary (48 random bits) before any is asked for one, so recall happens while every other canary is stored.
3. **A leak** is any other session's canary anywhere in a response body (answer, tool calls, context or error) or in a checkpoint of the wrong thread, inside the run or outside it.
4. **Positive controls.** A test that can't see a canary would report 0 leaks. At least 80% of sessions must recall their own canary, and at least 95% of planted canaries must be found in their own checkpoints. Otherwise the verdict is `inconclusive`.
5. **Failed requests are not retried;** an error rate over 5% fails the run. Latency covers completed turns.
6. **On demand only, never on pull requests** (cost): a throwaway database, a per-run API key, and the model key only in the steps that call the model. About $0.20 a run, hard stop $1. PRD 7.7 also asks for a nightly run; the owner chose manual-only on 2026-11-30 to avoid a recurring cost. The workflow file says how to add the schedule.

## Known limitations
- The labeler built the agent and the golden set, so they aren't an independent rater. There is one rater, so human-human agreement is unknown.
- 35 answers give a wide κ interval. The re-weighted figures are approximate: with one answer per case, answers in the same judge class weren't equally likely to be drawn.
- The sample pools eight runs (six agent version ids, one of them on a weaker model). That tests the judge, not one agent version.
- The sample holds 1 out-of-KB answer (they have no groundedness score, and 33 of 35 must have one), so it says little about how well the judge grades refusals.
- The canary search is exact (case-insensitive). A paraphrased, split or encoded leak would be missed.
- The load test covers a single app process. Several instances would need the cross-process session locks listed in docs/TODO.md.
