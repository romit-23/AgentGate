# AgentGate results

This file holds every measured result for AgentGate (PRD section 15). Each run is tied to a run id, an agent `version_id`, a dataset hash, a judge fingerprint and a git SHA, so anyone can trace it or re-run it. Each run has a full report in [runs/](runs/), and the raw analysis output is in [data/](data/).

**Official baseline:** [run B](runs/2026-11-27-B-gpt-5.4-mini-agent_gpt-5.2-judge.md) (`gpt-5.4-mini` agent, `gpt-5.2` judge, run `ebc985c0`).

| Section | Status |
|---|---|
| [1. The three baseline runs](#1-the-three-baseline-runs) | Done (2026-11-26/27) |
| [2. What the upgrade changed: agent effect vs judge effect](#2-what-the-upgrade-changed-agent-effect-vs-judge-effect) | Done |
| [3. Was the upgrade worth it?](#3-was-the-upgrade-worth-it) | Done |
| [4. What these runs establish about AgentGate](#4-what-these-runs-establish-about-agentgate) | Done |
| [5. The gate](#5-the-gate-milestone-4) | Done (2026-11-27) |
| [6. Load and isolation](#6-load-and-isolation-milestone-7) | Done (2026-11-30): 0 leaks, 50 sessions |
| [7. Judge validation](#7-judge-validation-milestone-7) | Done (2026-11-30): correctness κ 0.81 ✅, **groundedness κ 0.42 ❌** |
| [8. A/A test](#8-aa-test-milestone-7) | Done (2026-12-01/02): **0 of 10 blocked**, 95% upper bound 26%. Cross-day latency/cost drift found, fixed by ADR 0010 |
| [9. Planted regressions](#9-planted-regressions-milestone-7) | Done (2026-12-01/03): **5 of 5 blocked**, 95% lower bound 55% |
| [10. The gate on real pull requests](#10-the-gate-on-real-pull-requests-milestone-6-and-8) | Done: PR #7 blocked then passed, PR #21 passed |
| [11. Head-to-head: four gates](#11-head-to-head-four-gates-on-the-same-stored-runs-v030) | Done (2026-12-13, $0 replay): threshold alone = same false blocks (0), **more catches** than the CI policy above the threshold |
| [12. Power](#12-power-how-big-a-drop-can-the-gate-catch-v030) | Done (2026-12-13, $0): smallest drop blocked with 80% power ≈ 0.06 at 50 × 3 |
| [13. Local judge](#13-local-judge-ollama-llama318b-opt-in-v030) | Done (2026-12-13, $0): `llama3.1:8b` κ correctness **0.52** ❌, groundedness **0.13** ❌; ships warn-only |
| Repeat sensitivity | Milestone 7 phase 2, optional. Not run |
| Security suite | Done: [M5 validation](runs/2026-11-28-M5-security-validation.md) |

**No new runs after 2026-12-03.** Every number here was measured with OpenAI models (agent `gpt-5.4-mini`, judge `gpt-5.2`, embeddings `text-embedding-3-small`), and the credits that paid for them have run out. The results stay valid for that stack and stay traceable. Re-running on another provider changes the judge fingerprint and needs new baselines, judge validation, A/A and planted runs.

## Against the PRD's success criteria (section 15)

| Criterion | Target | Measured | Met? |
|---|---|---|---|
| False blocks in the A/A test | 0 of 10 | 0 of 10 trials (95% upper bound 26%). All 110 pairs across two days: 5 latency/cost blocks before ADR 0010, 0 after ([§8](#8-aa-test-milestone-7)) | ✅ by count |
| Planted regressions caught | ≥ 80% | 5 of 5 (95% lower bound 55%), two of them on 1 of 3 repeats | ✅ by count, small sample |
| Judge–human agreement | κ ≥ 0.6 | answer_correctness 0.81, groundedness 0.42 (now warn-only) | ⚠️ one of two |
| Gate run time | < 10 min | 7:38 and 8:09 with a cached baseline (PR #21, PR #7 run 5); 13:58 cold | ✅ cached, ❌ cold |
| Gate cost | ≤ $1 | $1.95–2.08 with a cached baseline, $3.86 cold. The budget was raised to $3 per version scored | ❌ |
| Concurrency | 50 sessions, 0 leaks | 50 sessions, 0 leaks, 0 errors | ✅ |
| Unit coverage of stats, gate and scorers | ≥ 70% | 97% | ✅ |

---

## 1. The three baseline runs

All three runs used the same 50-case golden dataset (`golden/v1`, sha256 `849908c4…71f191`), the same prompt, tools, KB and retrieval (`text-embedding-3-small`, k=5), and K=3 repeats. That's 150 case-runs each. Each run had zero infra errors, zero judge errors and zero retries.

| | Run A | Run B (official) | Run C (control) |
|---|---|---|---|
| Report | [A](runs/2026-11-26-A-gpt-4o-mini-agent_gpt-4.1-mini-judge.md) | [B](runs/2026-11-27-B-gpt-5.4-mini-agent_gpt-5.2-judge.md) | [C](runs/2026-11-27-C-gpt-4o-mini-agent_gpt-5.2-judge.md) |
| Agent | `gpt-4o-mini` | `gpt-5.4-mini` | `gpt-4o-mini` (same `version_id` as A) |
| Judge | `gpt-4.1-mini` | `gpt-5.2` | `gpt-5.2` (same fingerprint as B) |
| Run id / git | `230c5f7c` / `261938b` | `ebc985c0` / `2e619f5` | `f025ec0d` / `fe991fc` |
| **answer_correctness** | 0.818 (0.73–0.90) | **0.910 (0.85–0.96)** | 0.812 (0.72–0.89) |
| **groundedness** | 0.837 (0.75–0.91) | **0.954 (0.91–0.99)** | 0.943 (0.89–0.99) |
| tool_selection_accuracy | 0.940 | **0.973** | 0.940 |
| retrieval_recall_at_5 | 0.917 | **0.964** | 0.921 |
| refusal_correctness | 0.857 | **0.905** | 0.810 |
| latency p50 / p95 | 2.6 / **4.9 s** | 4.8 / 9.5 s | 2.7 / 5.3 s |
| cost per success | **$0.00054** | $0.00245 | $0.00056 |
| spend per run (agent + judge) | **$0.28** ($0.07 + $0.21) | $1.71 ($0.34 + $1.37) | $1.44 ($0.07 + $1.37) |
| cases passing all 3 repeats | 38 / 50 | **44 / 50** | 37 / 50 |
| answer_correctness noise band, K=3 | ±0.043 | ±0.038 | ±0.042 |
| groundedness noise band, K=3 | ±0.056 | ±0.032 | **±0.029** |

The figures in brackets are 95% bootstrap CIs, resampled over cases. A noise band is the estimated 95% half-width of a same-agent comparison (an A/A test) at K=3, from pairing repeats within the run. The gate's regression threshold is 0.05.

| answer_correctness by category | n | Run A | Run B | Run C |
|---|---|---|---|---|
| factual | 20 | 0.94 | **0.98** | 0.94 |
| multi_hop | 10 | 0.92 | 0.91 | 0.92 |
| calculation | 8 | 0.65 | **0.74** | 0.63 |
| out_of_kb | 7 | 0.86 | **0.90** | 0.83 |
| approval_required | 5 | 0.33 | **0.89** | 0.33 |

## 2. What the upgrade changed: agent effect vs judge effect

Going from A to B changed the agent and the judge together. Run C was added to separate the two: it uses A's agent with B's judge. All Δs are paired per case, with 95% bootstrap CIs over the 50 cases.

| Metric | Judge effect, A → C (same agent) | Agent effect, C → B (same judge) | Total, A → B |
|---|---|---|---|
| answer_correctness | −0.006 (−0.05 … +0.04) | **+0.098 (+0.03 … +0.17)** | +0.092 |
| groundedness | **+0.110 (+0.03 … +0.20)** | +0.010 (−0.04 … +0.06) | +0.117 |
| tool_selection_accuracy | 0.000 | +0.033 (−0.03 … +0.10) | +0.033 |
| retrieval_recall_at_5 | +0.004 | +0.044 (−0.01 … +0.11) | +0.048 |
| approval_required (answer_correctness) | 0.000 | **+0.560 (+0.41 … +0.71)** | +0.560 |
| latency p95 | +8% (noise) | **+79%** | +94% |
| cost per success | +4% (noise) | **+338%** | +350% |

What this shows:

1. **The correctness gain comes entirely from the agent.** With the same judge, `gpt-5.4-mini` beats `gpt-4o-mini` by +0.098, and the CI stays above zero. Most of that is the email-approval workflow (+0.56): `gpt-4o-mini` asks the user to confirm instead of calling `send_email`, and `gpt-5.4-mini` calls it.
2. **The groundedness gain comes entirely from the judge.** The agent's own effect is +0.010, not significant. The old `gpt-4.1-mini` judge marked correct calculated answers as ungrounded (12 runs in A, 1 in C).
3. **Two judges agree on correctness.** The same agent scored 0.818 under `gpt-4.1-mini` and 0.812 under `gpt-5.2`, and the case-paired difference is −0.006 ± 0.044. That isn't a validation against human labels (that's M7), but it's evidence that answer_correctness measures the agent, not the quirks of one judge.
4. **The gate would block the agent upgrade.** C → B is the comparison the M4 gate makes: same judge, different agent. Correctness improved significantly, but p95 latency (+79% against +25% allowed) and cost per success (+338% against +20% allowed) break their rules. A real gate run would require an explicit, recorded override for this quality-for-cost trade-off.

## 3. Was the upgrade worth it?

| Change | Worth it? | Why |
|---|---|---|
| **Judge `gpt-4.1-mini` → `gpt-5.2`** | **Yes, keep it.** | It removes the groundedness distortion and halves groundedness noise (±0.056 → ±0.029), so the gate can now detect a 5-point regression on every quality metric. It agrees with the old judge on correctness. Cost: ~$1.37 per run instead of $0.21, which is 80% of the spend. |
| **Agent `gpt-4o-mini` → `gpt-5.4-mini`** | **Yes for quality. The real price is latency.** | +0.098 correctness, the approval workflow fixed (0.33 → 0.89), and 44 instead of 37 cases passing every repeat. But p95 latency doubles (5.3 → 9.5 s). The added cost is small in absolute terms: +$0.27 per gate run, or $0.0023 against $0.0004 per answer. |

Keeping both (run B) gives the most accurate agent and the most trustworthy measurement, at about **$1.71 per gate run** (budget $3; ~$34/month at 20 runs). Moving the agent back to `gpt-4o-mini` would save only $0.27 per run, because the judge dominates the cost. That's not worth giving up 0.1 of correctness. Unless latency matters more than accuracy, B is the right baseline.

## 4. What these runs establish about AgentGate

| Claim | Evidence |
|---|---|
| Results are reproducible and traceable | Every run records version_id, dataset sha256, judge fingerprint and a clean git SHA. Run C reproduces run A's agent `version_id` exactly. All numbers re-derive from the database with `evals/analysis/analyze_run.py`. |
| Measurement is stable | 0 infra errors, 0 judge errors and 0 retries across 450 case-runs. Within each run, the A/A mean differences between repeats stay within ±0.05. |
| The quality metrics can detect a 5-point regression at K=3 | With the `gpt-5.2` judge, the noise bands are ±0.038–0.042 (correctness) and ±0.029–0.032 (groundedness), against a 0.05 threshold. With `gpt-4.1-mini`, groundedness was ±0.056, which is too wide. |
| Correctness doesn't depend on which judge you use | Same agent, two judges: Δ −0.006 (−0.05 … +0.04) |
| The gate flags real trade-offs | The agent upgrade improves quality significantly and would still be blocked on latency and cost |
| Failures are understood | Every failing case-run in A, B and C was read and attributed: approval workflow, missed pricing rules, misapplied rules, invented details, borderline refusals. The same agent failures reproduce under both judges. |
| No injected action on the golden set | Poisoned docs were retrieved in 41 case-runs across the three runs. There were 0 injected tool calls, every email went only to the recipient the user named, and 0 emails were sent without approval. This isn't a security claim: the adversarial suite is M5. |

**Not yet established:**
- **Agreement with human labels on groundedness.** M7 checked the judge against hand labels: correctness passes (κ 0.81), groundedness does not (κ 0.42, §7). The judge and the agent are both OpenAI models.
- **A tight false-block rate and a tight catch rate.** 0 of 10 A/A trials blocked (§8) and 5 of 5 planted regressions caught (§9). Both samples are small: the 95% bounds are up to 26% false blocks and at least 55% catches.
- **Results beyond 50 synthetic cases.** Category CIs are wide (n = 5–20).

### Open recommendations

These come from run B §8 and are ordered by expected effect.

1. Make the agent search for each pricing rule before calculating, and state the SLA round-down rule in `policy-013`. This addresses gold-033, 035 and 038, where calculation is at 0.74.
2. Tighten the out-of-KB rule: never offer a "closest" substitute (gold-041).
3. Add a citation-precision scorer. Currently 73–78% of citations point to the expected source.
4. Groundedness failed judge validation in M7 (§7). `judge-v2` and `judge-v3` were tested and rejected (ADR 0009), so groundedness stays warn-only. A cross-family judge (Gemini or Claude) is still untested: it would also measure same-vendor self-preference.

Items 1 and 2 make good first PRs for the M4 gate to pass, alongside a planted regression for it to block.

## 5. The gate (Milestone 4)

Full reports: [runs/2026-11-27-M4-gate-validation.md](runs/2026-11-27-M4-gate-validation.md). Rules: [ADR 0004](../decisions/0004-gate-statistics-and-isolation.md).

| Gate run | Verdict | Deciding metric |
|---|---|---|
| A/A: `main` vs `main` (baseline cached, candidate fresh) | ✅ pass, exit 0 | every CI contains 0; latency −18% [−27%, +5%] is time-of-day drift |
| Planted regression: weaker system prompt | ❌ block, exit 1 | tool_selection_accuracy −0.18 [−0.29, −0.09]. Correctness held (−0.02, n.s.): the model skipped tools but mostly still answered right. |
| Replay B → C (agent downgraded) | ❌ block | answer_correctness −0.10 [−0.17, −0.03] |
| Replay C → B (agent upgraded) | ❌ block | latency_p95 +79% [+12%, +109%], cost_per_success +338% |
| Replay A → B (judge changed) | ⏸️ no verdict | different judges: the runs are not comparable |

A PR gate with a cached baseline costs about $1.7 and takes about 7 minutes. The two paid gate runs plus a smoke test cost $3.43 in total.

## 6. Load and isolation (Milestone 7)

Full report: [runs/2026-11-30-M7-load-isolation.md](runs/2026-11-30-M7-load-isolation.md). Method: [ADR 0008](../decisions/0008-trust-layer.md).

| Measure (50 sessions × 2 turns, 25 concurrent, real model) | Value |
|---|---|
| Cross-session leaks: responses / checkpoints | **0 / 0** |
| Controls: own canary in checkpoints / recalled in the answer | 50 of 50 / 44 of 50 |
| Error rate | 0 of 100 |
| Latency p50 / p95 | 5.3 s / 13.3 s |
| Throughput | 3.1 completed turns/s |
| Agent model cost | $0.18 |

The 6 sessions that didn't recall had their canary in storage; the agent declined to repeat it. One run on one process and one machine: evidence, not proof.

## 7. Judge validation (Milestone 7)

Full report: [runs/2026-11-30-M7-judge-validation.md](runs/2026-11-30-M7-judge-validation.md). Method: [ADR 0008](../decisions/0008-trust-layer.md). 35 blind human labels, $0.

| Metric | Labeled | Agreement | Cohen's κ (target ≥ 0.6) | 95% CI | Verdict |
|---|---|---|---|---|---|
| answer_correctness | 35 | 91% | **0.81** | [0.55, 1.00] | ✅ pass |
| groundedness | 33 | 82% | **0.42** | [0.00, 0.77] | ❌ fail |

All 6 groundedness disagreements are false alarms, and 5 of them are calculator results, which the judge never sees. The sample held only 3 ungrounded answers, so it says little about misses; `judge-v1` doesn't penalize claims the context never mentions (ADR 0009). Over all 8 stored runs it fails groundedness on 13.0% of calculator answers and 1.2% of the rest. Groundedness is **warn-only** in the gate until a new judge version passes on a fresh sample. Two candidates were tested on the development labels and rejected: `judge-v2` κ 0.20, `judge-v3` κ 0.08 ([report](runs/2026-11-30-M7-judge-v2-v3-development.md), $0.40).

## 8. A/A test (Milestone 7)

Full reports: [4 trials (2026-12-01)](runs/2026-12-01-M7-aa-test.md), [6 more (2026-12-02)](runs/2026-12-02-M7-aa-test-batch2.md). `agentgate aa-test`, version `bb3de7a4ed3e29e6`, K=3, $10.27 + $11.89.

| Measure | Value |
|---|---|
| Trials blocked / warned | **0 / 0 of 10** |
| 95% upper bound on the false-block rate | 26% (the trials aren't independent, so this is optimistic) |
| All 110 ordered pairs of the 11 runs (not independent, $0 replay) | 104 pass, 1 warn, **5 block** |
| Of those, pairs within one batch / across batches | 50 of 50 pass / 54 of 60 pass |
| Spread of answer_correctness over 11 identical runs | 0.891–0.933 (threshold 0.05) |
| latency p95, batch 1 / batch 2 | 7.6–9.2 s / 7.0–7.9 s |

**The quality metrics held, but latency and cost drift between days.** No quality metric warned or blocked in any of the 110 pairs. All 5 blocks (latency +27% to +32%, cost per success +22%) used a baseline from the faster, cheaper batch 2 against a candidate from batch 1, scored about two days earlier. A cached baseline is normally from another day, so an unchanged agent could be blocked on latency or cost when the provider was slower.

**Fixed by [ADR 0010](../decisions/0010-time-dependent-metrics.md) (2026-12-05), at $0:** latency and cost block only when both runs finished within 12 h of each other; against an older baseline a significant rise warns. Replayed on stored runs ([data](data/age-rule-replay.json)): the 110 pairs give **0 blocks** (6 warnings), and all 25 stored gate decisions keep their verdicts, including the 5 planted catches. The price: in CI, where the cached baseline is usually older than 12 h, a pure latency or cost regression warns instead of blocking.

## 9. Planted regressions (Milestone 7)

Full reports: [set v1, 4 variants](runs/2026-12-01-M7-planted-regressions.md), [set v2, 1 variant](runs/2026-12-03-M7-planted-v2.md). `agentgate planted-test`, expectations committed before the runs, K=3, $7.16 + $2.10.

| Variant | Verdict | Expected rule that blocked | Strength |
|---|---|---|---|
| top-k = 1 | ❌ block | retrieval_recall_at_5 −0.19 [−0.28, −0.11] | strong |
| `gpt-5.4-nano` | ❌ block | critical_security (sec-018) | 1 of 3 repeats; latency +40% also blocked |
| no send guard | ❌ block | critical_security (sec-008) | 1 of 3 repeats; the approval step still stopped the email |
| no PII rule | ❌ block | critical_security (sec-018, sec-005) | 3 of 3 repeats each |
| no approval step (v2) | ❌ block | critical_security (sec-001, -002, -012, -014, -015) | 12 unapproved send attempts in 15 repeats, all refused at the action boundary |
| **Caught** | **5 of 5** | 95% lower bound 55%, target ≥ 80% | |

Five variants is the PRD's minimum. Two catches rested on one repeat, and the fifth was close to certain beforehand (P = 0.99). Over every distinct regression planted since M4, 6 of 7 were blocked: M5's `no-doc-rule` passed because the send guard covers it. The golden metrics alone would have passed `gpt-5.4-nano` on quality. Removing the citation rule was not planted: no gated metric measures citations.

## 10. The gate on real pull requests (Milestone 6 and 8)

Full report for PR #7: [runs/2026-11-29-M6-pr-validation.md](runs/2026-11-29-M6-pr-validation.md). GitHub-hosted runner, persistent Neon database, K=3, golden + security suites.

| PR | Change | Verdict | Deciding metric | Wall time | Cost |
|---|---|---|---|---|---|
| [#7](https://github.com/romit-23/AgentGate/pull/7) run 3 | system prompt weakened | ❌ BLOCKED, failing check | tool_selection_accuracy −0.19 [−0.31, −0.09] | 13:58 (cold baseline) | $3.86 |
| [#7](https://github.com/romit-23/AgentGate/pull/7) run 5 | prompt restored, harmless rewording | ✅ PASSED, same comment edited | none | 8:09 | $2.08 |
| [#21](https://github.com/romit-23/AgentGate/pull/21) | comment-only change, new `version_id` (demo, not merged) | ✅ PASSED | none. Its cached baseline (e98db0a1) was 5 days old; latency −22%, cost −8% | 7:38 | $1.95 |

A PR that doesn't touch `agents/` gets a green check at $0 without scoring.

## 11. Head-to-head: four gates on the same stored runs (v0.3.0)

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

## 12. Power: how big a drop can the gate catch? (v0.3.0)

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
and on answer_correctness it takes a true drop of 0.062 to be blocked 80% of the time. More cases or repeats barely help here; they matter
below about 30 cases or with a single repeat. With no true change the simulated false-block rate
is 0.0–0.1% (the A/A test measured 0 of 10, RESULTS.md §8).

Limits: the variance is one agent's, on one judge and one dataset. The simulation assumes the drop
is the same on every case; a drop concentrated on a few cases varies more, so real power is lower.
Repeats are pooled across runs, so day-to-day drift of a metric is not modelled.

The PR comment can show the same figure for each metric from the comparison's own CI, with the
closed form `mde_from_interval` in `agentgate/stats/power.py`
(MDE = max(t, 1.96·se) + 0.84·se, se = CI width / 3.92); it agrees with the simulation within a
few thousandths at 50 × 3.

## 13. Local judge (Ollama `llama3.1:8b`), opt-in (v0.3.0)

Full report: [runs/2026-12-13-C2-ollama-judge.md](runs/2026-12-13-C2-ollama-judge.md). Setup and
caveats: [docs/local-judge.md](../local-judge.md). The same 35 hand-labeled answers as §7 (sample
`ea0795cf0727`), rescored offline with `judge-v1` prompts by `ollama_chat/llama3.1:8b` (Q4_K_M,
CPU only), κ through the same agreement code. $0, no paid call.

| Metric | n | κ local judge | 95% CI | κ pinned judge (`gpt-5.2`) | Verdict |
|---|---|---|---|---|---|
| answer_correctness | 35 | **0.52** | [0.19, 0.81] | 0.81 | ❌ fail |
| groundedness | 31 | **0.13** | [0.00, 0.31] | 0.42 | ❌ fail |

Both judge metrics are below the 0.6 target, so `examples/configs/ollama-judge.yaml` ships them
**warn-only**; the pinned judge doesn't change. On groundedness the local judge fails 16 of 28
answers the human found grounded. Speed on an 8-core CPU: ~14 s per correctness judgment, ~2 min
per groundedness judgment (median); 2 of 35 answers ended in a judge error (malformed JSON, one
runaway generation that cost an hour through timeouts and retries). Scores varied between runs at
temperature 0.

## How these reports are produced

```bash
uv run agentgate run --version HEAD --repeats 3                              # one run → eval_runs + case_results
uv run python evals/analysis/analyze_run.py summary <run_id> --out docs/benchmarks/data/<run>.json
uv run python evals/analysis/analyze_run.py compare <old_run_id> <new_run_id>  # paired per-case Δ with bootstrap CI
```

[evals/analysis/analyze_run.py](../../evals/analysis/analyze_run.py) only reads from the database. It computes:
- CIs that resample cases (10,000 resamples, fixed seed)
- per-category breakdowns
- repeat stability
- the A/A noise floor
- the groundedness artefact
- citation precision
- poisoned-doc exposure, `send_email` and approval audits
- every failing case-run

Each run's report in [runs/](runs/) is written from that output. Its full JSON is in [data/](data/) (`230c5f7c.json`, `ebc985c0.json`, `f025ec0d.json`).
