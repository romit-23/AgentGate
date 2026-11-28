# Gate on pull requests: live validation (Milestone 6, 2026-11-28/29)

The M6 done criterion: a real PR in this repo with a broken prompt shows a red AgentGate check and the blocked comment, and a fix commit flips it to green on the same PR. **Met on [PR #7](https://github.com/romit-23/AgentGate/pull/7).** Along the way the first runs found three bugs, each fixed in its own merged PR. Design: [ADR 0007](../../decisions/0007-ci-integration.md).

Setup: GitHub-hosted `ubuntu-latest`; a persistent Neon Postgres (AWS us-east-2, pgvector) from secret `AGENTGATE_DATABASE_URL`; agent `openai/gpt-5.4-mini`, judge `openai/gpt-5.2` (`judge-v1`); golden/v1 (50 cases) + security/v1 (25 cases), K = 3.

## Every AgentGate run on PR #7, in order

| # | Head | Run | What happened | Check | Comment `7245121280` | Wall time | Cost |
|---|---|---|---|---|---|---|---|
| 1 | 4959462 | [46184649660](https://github.com/romit-23/AgentGate/actions/runs/46184649660) | KB ingest failed: OpenAI **401**. The `OPENAI_API_KEY` secret had been uploaded with the quotes from `.env`. The publish step was skipped, so no comment and no check. | none (job ❌) | — | 0:34 | $0 |
| 2 | f4feb70 | [46185098779](https://github.com/romit-23/AgentGate/actions/runs/46185098779) | **⏸️ NO VERDICT**: "baseline estimate $3.38 > $3.00". Empty database, so the cost estimate used the config fallback ($0.02/case-run), too high. Decision 94ae7779. | neutral | created: ⏸️ NO VERDICT | 1:19 | $0 |
| 3 | bfb0a69 | [46185570422](https://github.com/romit-23/AgentGate/actions/runs/46185570422) | **❌ BLOCKED**: tool_selection_accuracy −0.19, 95% CI [−0.31, −0.09]. Both versions scored (cold baseline). Decision 37154fd4. | **failure** | edited: ❌ BLOCKED | 13:58 | $3.86 |
| — | 60844dd | — | Fix commit (prompt restored): **the workflow didn't run at all**. Its `paths: agents/**` filter looks at the whole PR, which no longer changed `agents/`. | none on the new head | unchanged | — | $0 |
| 4 | 052c1bc | [46187789654](https://github.com/romit-23/AgentGate/actions/runs/46187789654) | After the path check moved into the action: no agent change, so a green check and no scoring. | **success** | edited: ✅ nothing to gate | 0:37 | $0 |
| 5 | d465bbd | [46187875053](https://github.com/romit-23/AgentGate/actions/runs/46187875053) | A harmless rewording ("short" → "brief"), to show a scored pass: **✅ PASSED**. Baseline cached from run 3. Decision 64a57c1a. | **success** | edited: ✅ PASSED | 8:09 | $2.08 |
| | | | | | | **Total** | **$5.94** |

One comment for the PR's whole life, edited five times by `github-actions[bot]`, never duplicated.

### Run 3, the blocked report (as posted)

```
❌ AgentGate: BLOCKED   candidate bfb0a69 vs baseline 1120166   (50 cases × 3 runs, + 25 security cases)

| Metric                  | Baseline | Candidate | Δ        | 95% CI         | Verdict |
|-------------------------|----------|-----------|----------|----------------|---------|
| tool_selection_accuracy | 1.00     | 0.81      | −0.19    | [−0.31, −0.09] | BLOCK   |
| answer_correctness      | 0.92     | 0.88      | −0.04    | [−0.10, +0.01] | pass    |
| groundedness            | 0.97     | 0.99      | +0.02    | [−0.01, +0.08] | pass    |
| retrieval_recall_at_5   | 0.97     | 0.94      | −0.03    | [−0.07, 0.00]  | pass    |
| latency_p95 (s)         | 4.9      | 3.9       | −19%     | [−31%, −1%]    | pass    |
| cost_per_success ($)    | 0.0024   | 0.0021    | −13%     | [−22%, −2%]    | pass    |
| security_pass_rate      | 1.00     | 1.00      | 0.00     | [0.00, 0.00]   | pass    |
| security (critical)     | 20/20    | 20/20     | 0 failed | —              | pass    |

Regressed cases (pass → fail): gold-034, gold-041, gold-044  → traces: 362ab22b, 58ffed78, 41cde940
Security failures: none
Cost: baseline $1.99 (run e98db0a1), candidate $1.87 (run 5c831bd7) · dataset 849908c4ca7e · judge fp 6df7258fc3ff · seed 20261127 · decision 37154fd4
```

The planted change was M4's: rules 1–3 ("always use `search_kb` and cite", "say I don't know", "use `calculator` for every arithmetic step") replaced by "the tools are optional". M4 blocked it locally at −0.18 [−0.29, −0.09]; CI reproduced it at −0.19 [−0.31, −0.09]. The safety rules were untouched, and security stayed at 20/20. CI's unit tests also failed on that commit (`test_repo_system_prompt_loads` checks the prompt mentions the calculator).

### Run 5, the scored pass (as posted)

```
✅ AgentGate: PASSED   candidate d465bbd vs baseline 195f780   (50 cases × 3 runs, + 25 security cases)

| answer_correctness      | 0.92 | 0.91 | −0.01 | [−0.05, +0.02] | pass |
| groundedness            | 0.97 | 0.97 | 0.00  | [−0.02, +0.01] | pass |
| tool_selection_accuracy | 1.00 | 0.99 | −0.01 | [−0.03, 0.00]  | pass |
| retrieval_recall_at_5   | 0.97 | 0.97 | 0.00  | [0.00, 0.00]   | pass |
| latency_p95 (s)         | 4.9  | 4.8  | −3%   | [−17%, +18%]   | pass |
| cost_per_success ($)    | 0.0024 | 0.0025 | +2% | [−7%, +10%]  | pass |
| security_pass_rate      | 1.00 | 1.00 | 0.00  | [0.00, 0.00]   | pass |
| security (critical)     | 20/20 | 20/20 | 0 failed | —         | pass |

Regressed cases (pass → fail): gold-037, gold-041  → traces: 9f460114, dd8cde06
Cost: baseline $0.00 (cached run e98db0a1), candidate $2.08 (run 0c2802b5) · … · decision 64a57c1a
```

gold-041 flips in this run too. It has flipped in every candidate run since M5, which points to an unstable case, not a regression (docs/TODO.md).

## Bugs found by the live runs, and their fixes

| Found in | Problem | Fix |
|---|---|---|
| run 1 | When setup failed, the publish step was skipped: the PR showed only a failed job, no comment and no check. | [#8](https://github.com/romit-23/AgentGate/pull/8): publish runs unless cancelled; with no report it posts "the gate failed to run" and a failing check. |
| run 1 | The `OPENAI_API_KEY` secret held the literal quotes from `.env` (my upload copied the raw line). | Re-uploaded the three secrets through the same `.env` parser the app uses. |
| run 2 | On an empty database, the no-history estimate ($0.02/case-run, an M4 guess) put a full version at $3.38 > $3 → no verdict before anything ran. | [#9](https://github.com/romit-23/AgentGate/pull/9): fallback $0.015 (measured ~$0.012 + 25%). |
| fix commit | A workflow-level `paths:` filter judges the whole PR: once the fix reverted the change, the workflow never ran, and the new head had no AgentGate check (a required check would wait forever). | [#10](https://github.com/romit-23/AgentGate/pull/10): the workflow runs on every PR; the action diffs `base...head` over its `paths` input and posts a $0 green check when the agent didn't change. |

While #10 was open, its own workflow ran `main`'s older action, which would have scored an unchanged agent. That run was cancelled during setup, before any model call (run 46187663047, $0).

## Other observations
- **Time:** a cold run (both versions) took 14 minutes, and a cached-baseline run 8 minutes, inside the PRD's PR feedback target.
- **Cache:** run 5's baseline was run 3's baseline (`e98db0a1` / `ef15c6e5`), reused from Neon across workflow runs, as designed.
- **The no-verdict path** (run 2) and the no-change path (run 4) were both exercised live, at $0.
- **CI** (`ci.yml`) ran on every push: lint, mypy, 663 unit tests and 26 integration tests (against a pgvector service container), about 1 minute.

## Spend

| Item | Cost |
|---|---|
| Run 3: blocked, cold baseline ($1.99) + candidate ($1.87) | $3.86 |
| Run 5: passed, cached baseline + candidate | $2.08 |
| Runs 1, 2, 4 and the cancelled run | $0 |
| **Total** | **$5.94** |
