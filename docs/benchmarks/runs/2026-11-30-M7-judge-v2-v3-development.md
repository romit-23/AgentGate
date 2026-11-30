# M7: judge-v2 and judge-v3 on the development sample

**Outcome: ❌ both rejected.** Under the rule fixed in [ADR 0009](../../decisions/0009-groundedness-judge.md), neither reached κ 0.6 on the development set, so the work stops and the fresh sample (`698605bded30`) stays unused and unlabeled. `judge-v1` stays pinned and groundedness stays warn-only.

| | |
|---|---|
| Development set | sample `ea0795cf0727`, the 33 existing human groundedness labels |
| Judge | `openai/gpt-5.2`; `judge-v2` fingerprint `49e556a417495315`, `judge-v3` `26f4a2a5623808d8` |
| Scores | `evals/judge_validation/scores-sample-v1-judge-v{2,3}.json`, scored at git `f1a20ba` |
| Cost | $0.40 for both (they share their prompts); estimate was up to $0.42 |

| Version | Agreement | κ | 95% CI | judge pass, human fail | judge fail, human pass |
|---|---|---|---|---|---|
| judge-v1 (pinned, reference) | 82% | 0.42 | [0.00, 0.77] | 0 | 6 |
| judge-v2 | 85% | **0.20** | [−0.13, 0.65] | 2 | 3 |
| judge-v3 | 58% | **0.08** | [−0.12, 0.32] | 1 | 13 |

## Why
- **judge-v2 fixes 4 of the 5 calculator false alarms** (gold-031, 032, 034, 037 now score 1.00; gold-033 is still 0.00).
- **But it now passes two answers the human called ungrounded:** gold-038 ($1,944 for 12 Enterprise seats, although the plan bills a minimum of 20) and gold-035 (a $720 credit where the expected answer is $480). Both totals come from the calculator with the wrong rule applied, and showing the judge the calculator result makes them look supported. ADR 0009 listed this risk.
- **It adds a false alarm:** gold-048's "I don't know" answer scores 0.00.
- **judge-v3 fails 13 answers the human accepted.** It is far too strict for this agent's short answers.

## How much this shows
- **Only 3 of the 33 answers are ungrounded according to the human.** κ rests on those 3, so it moves a lot per answer, and the intervals overlap. The result shows that neither candidate is good enough. It does not rank v2 against v1.
- The candidates were tested on answers already read while designing them, which favours them.
- All 3 ungrounded answers are also incorrect according to the human, and the correctness judge failed all 3. On this evidence groundedness adds little that answer_correctness doesn't already catch. Three answers are too few to conclude that in general.
- The development labels were made under the earlier rule wording (retrieved text only), before tool results counted as support.
