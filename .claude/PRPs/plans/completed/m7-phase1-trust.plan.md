# Plan: Milestone 7, phase 1 — judge validation + load/isolation test

## Summary
Measure two claims the gate rests on: that the LLM judge agrees with a human (Cohen's κ ≥ 0.6, PRD 8), and that concurrent sessions never see each other's data (PRD 7.7). Adds `agentgate judge-sample`, `judge-label`, `judge-validate` and `load`, a nightly workflow, ADR 0008, and two sections in RESULTS.md. Phase 2 (A/A, planted regressions, repeat sensitivity) is a separate, later decision.

## User Story
As the owner of the gate, I want measured evidence about the judge and about session isolation, so that a ❌ from AgentGate can be trusted and "0 leaks" is a tested claim.

## Problem → Solution
Judge quality is asserted and isolation is assumed → a blind 35-answer human label set with agreement and κ per metric, and a 50-session canary test over the real API and checkpoint tables.

## Metadata
- **Complexity**: Large (about 10 new modules, 2 workflows/docs, tests)
- **Source PRD**: `docs/PRD.md` §7.7, §8; `docs/PLAYBOOK.md` Milestone 7
- **PRD Phase**: Milestone 7, phase 1 of 2 (agreed 2026-11-29)
- **Estimated cost**: judge validation $0; load ~$0.20–0.30 (100 turns × ~$0.0024 measured per case-run). Nightly: ~$6–9/month once on main.

## Findings the design depends on (measured 2026-11-30, local DB)
- 8 complete golden runs share the production judge fingerprint `6df7258fc3ff405d` and dataset `849908c4…`: 1,200 rows, 107 with correctness < 0.7 (15 distinct cases), 39 with groundedness < 0.7 (10 distinct cases), 197 with no groundedness (out-of-KB or no context).
- A simple random 35 would hold ~3 correctness failures, so κ would be dominated by chance. The sample must be enriched.
- Checkpoints are uncompressed msgpack in `checkpoint_blobs.blob` / `checkpoint_writes.blob` (bytea); `checkpoints` holds jsonb. Plain byte search works.
- `RATE_LIMIT_PER_MINUTE` defaults to 20, max 600. 100 requests from one IP need it raised for the run.

## Decisions fixed BEFORE any label or load run exists (ADR 0008)
1. **Sample:** 35 answers, at most one per case. Up to 8 cases with a judge-failed groundedness row (the scarcer class, drawn first), then cases with a judge-failed correctness row until 12 are included, then judge-passed answers stratified by category. At least 33 must have a groundedness score (30 is the minimum usable, so "unsure" needs room). Seeded; presentation order shuffled.
2. **Blind:** the sample file holds judge scores, the labeling screen never shows them, the run, or the version.
3. **Binarization:** judge passes at ≥ 0.7 on both metrics (the config's `success_threshold`). The human answers yes/no/unsure. Unsure is excluded and counted.
4. **Headline:** κ per metric on the labeled sample with a bootstrap 95% CI. Target κ ≥ 0.6. Secondary: agreement, confusion matrix, prevalence-weighted agreement and κ, a threshold sweep.
5. **Fewer than 30 usable labels on a metric → incomplete (exit 2)**, never a pass.
6. **Load:** unique 48-bit random canary per session. All turn 1s finish before any turn 2 starts, so every canary is in the database when recall is asked for. Any foreign canary anywhere in a response body or checkpoint is a leak → fail.
7. **Positive controls:** recall of the session's own canary ≥ 0.8 and own canary present in own checkpoints; otherwise the result is *inconclusive*, not a pass. Error rate > 5% → fail.

## Patterns to Mirror
- **Errors:** `raise ConfigError(...)`; the command prints `config error: …` to stderr and exits 2 (`agentgate/cli.py`, `compare`). Messages never hold secrets, URLs' credentials or response bodies (`agentgate/ci/github.py`).
- **Logging:** `logger.warning("judge.retry", extra={...})`.
- **DB:** small psycopg pool, parameterized SQL constants at module top (`agentgate/store.py`).
- **Seams:** module-level factories that tests monkeypatch (`cli.settings_factory`, `github_client_factory`).
- **HTTP in tests:** `httpx.MockTransport` / `httpx.ASGITransport`; unit tests may not open sockets.
- **Async tests:** plain `async def test_*` (asyncio_mode=auto).

## Files to Change
| File | Action | Why |
|---|---|---|
| `agentgate/validation/sample.py` | CREATE | stratified blind sample, models, read/write |
| `agentgate/validation/labels.py` | CREATE | label rows, resumable store |
| `agentgate/validation/labeler.py` | CREATE | one-answer-at-a-time terminal helper |
| `agentgate/validation/agreement.py` | CREATE | κ, agreement, bootstrap CI, weighting, sweep, report |
| `agentgate/validation/commands.py` | CREATE | `judge-sample`, `judge-label`, `judge-validate` |
| `agentgate/load/canary.py` | CREATE | canaries and leak matching |
| `agentgate/load/runner.py` | CREATE | two-phase concurrent HTTP driver |
| `agentgate/load/checkpoints.py` | CREATE | checkpoint scan (psycopg only, no LangGraph import) |
| `agentgate/load/report.py` | CREATE | verdict, percentiles, markdown/JSON |
| `agentgate/load/commands.py` | CREATE | `agentgate load` |
| `agentgate/store.py` | UPDATE | `load_answers` |
| `agentgate/settings.py` | UPDATE | `agentgate_api_key` |
| `agentgate/cli.py` | UPDATE | register the commands |
| `.github/workflows/nightly-load.yml`, `Makefile` | CREATE/UPDATE | nightly run, shortcuts |
| `tests/unit/test_judge_*.py`, `test_load_*.py`, `tests/integration/test_load_pg.py` | CREATE | see below |
| `docs/decisions/0008-trust-layer.md`, `RESULTS.md`, `TODO.md`, `README.md`, `CLAUDE.md` | CREATE/UPDATE | record |

## NOT Building
- `aa-test`, planted regressions, repeat sensitivity (phase 2).
- Re-judging anything (validation reads stored scores: $0).
- Labels by Claude or any model. Only the user labels.
- Load from several machines, or a load test against a deployed host (M8).

## Step-by-Step Tasks
1. **Sample + store read.** VALIDATE: unit tests for quotas, one-per-case, ≥ 30 groundedness, determinism, and refusal to mix judge fingerprints or datasets.
2. **Agreement statistics.** VALIDATE: κ against hand-computed tables, undefined κ, weighting, sweep.
3. **Labeler.** VALIDATE: scripted input; resume; back; quit; no judge score, run id or version in the output.
4. **Commands.** VALIDATE: exit codes 0/1/2; refuses to overwrite a sample; labels from another sample are rejected.
5. **Load driver + report.** VALIDATE: a correct fake API passes; a leaking one fails; a forgetful one is inconclusive; 429/500/timeouts count as errors; the budget stops it.
6. **Checkpoint scan.** VALIDATE (integration): the real app with a scripted echo model at 50/25 passes; a planted foreign canary is found.
7. **Nightly workflow.** VALIDATE: static tests (no expressions in run scripts, minimal permissions, no pull_request trigger).
8. **Docs, full checks, code review, commit.** Then STOP: cost estimate for the paid load run, wait for the user's OK; the user labels.

## Validation Commands
```bash
make lint && make test && make test-integration
```
EXPECT: all pass, no regressions on the 600+ existing tests.

## Acceptance Criteria
- [ ] RESULTS.md has real numbers for judge validation and load (after the user labels and OKs the run)
- [ ] The gate core still imports no LangGraph and no agent code
- [ ] A planted leak is caught by the load test

## Risks
| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Few negatives → wide κ CI | High | Medium | enriched sample, report CI and confusion matrix honestly |
| The agent refuses to repeat the canary (rules 1–2) | Medium | Load inconclusive | positive control reports it instead of passing vacuously |
| App pool (max 5) times out at 25 concurrent | Medium | High error rate | that's a real finding: report it, then fix |
| The same person wrote the agent and labels | Certain | Bias | blind helper, limitation stated in RESULTS.md |
