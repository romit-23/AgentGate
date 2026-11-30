# ADR 0009: Groundedness is warn-only, and how a new judge version is validated

- **Status:** Accepted. Outcome (2026-11-30): `judge-v2` (κ 0.20) and `judge-v3` (κ 0.08) were both rejected on the development set under decision 5, so `judge-v1` stays pinned, groundedness stays `warn_only`, and the fresh sample is unused ([report](../benchmarks/runs/2026-11-30-M7-judge-v2-v3-development.md))
- **Date:** 2026-11-30
- **Refines:** ADR 0008 (judge validation), ADR 0004 (gate rules). `judge-v1` stays the pinned judge.

## Context
Judge validation failed on groundedness (κ 0.42, target 0.6; [report](../benchmarks/runs/2026-11-30-M7-judge-validation.md)). Reading DeepEval 4.3.5's Faithfulness prompts shows two causes:
1. **The judge doesn't see tool results.** It marks a claim "no" only when the context contradicts it, and correct totals from the calculator were marked as contradictions.
2. **Unsupported claims count as grounded.** A claim the context doesn't mention is "borderline", and `penalize_ambiguous_claims` is off, so only contradictions lower the score. PRD 7.4 defines groundedness as claims *supported* by the context. `judge-v1` measures something weaker.

## Decisions
1. **`groundedness` is `warn_only`.** A significant regression is reported as a warning. `warn_only` is a new per-metric option; it can't be combined with blocking on critical security failures. With `fail-on-warn` in the action, a warning still fails the check.
2. **Two candidate judge versions.** `judge-v2` adds the results of non-retrieval tools as evidence. `judge-v3` is `judge-v2` with unsupported claims counting against the answer. They send identical prompts, so scoring both costs the same as scoring one. Correctness prompts are unchanged, so its κ (0.81) carries over.
3. **Tool evidence shows results, and arguments only for `calculator`.** The agent writes its own arguments; showing an email body would let an answer support itself.
4. **Fingerprints of earlier versions don't change** (a test pins `judge-v1` to `6df7258fc3ff405d`).
5. **Development set: sample `ea0795cf0727`** (33 groundedness labels, already read, so it can't validate anything). Score both candidates on it. The one with the higher κ goes on; a tie goes to `judge-v3`, which matches the PRD's definition. If neither reaches 0.6, stop and rethink; the fresh sample stays unused.
6. **Validation set: a fresh sample** of 35 answers, groundedness only, none used before (by answer or by text), at most one per case: up to 8 that `judge-v1` failed, then calculator answers up to 14, then any. Natural ungrounded answers are too rare to test on (39 of 1,003, mostly artefacts), so 12 are altered: 6 with one number's leading digit changed, 6 with one unsupported sentence added. Altered answers aren't marked, the human labels all 35, and the sample file holds no judge scores.
7. **One shot.** The chosen candidate is scored on the fresh sample once, after the labels are complete. Adopt it only if κ ≥ 0.6 with at least 30 usable labels. κ on the as-stored answers alone is reported but isn't the criterion (too few negatives).
8. **Adopting means:** switch `judge.version`, remove `warn_only`, re-score the baseline (about $2 once).

## Known limitations
- The altered answers are easier to spot than real hallucinations, so κ on the mix says more about obvious errors than subtle ones. The report splits the two.
- Expressions are shown to the judge for `calculator`, and the agent writes those. An answer that leaves out a rule (gold-033 ignores the volume discount) can still be arithmetic on supported inputs; groundedness doesn't catch that, correctness does.
- The validation set shares its 50 questions and knowledge base with the development set; only the answers are fresh.
- The same single rater labels both. The labeling rule now also accepts support from a tool result and says to ignore citation tags; the development labels were made under the earlier wording.
