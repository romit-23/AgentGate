# ADR 0004: How the gate compares two versions, and how it runs them

- **Status:** Accepted
- **Date:** 2026-11-27
- **Refines:** the Budget row of CLAUDE.md's decisions table (the $3 cap now applies per version scored). Supersedes nothing.

## Context
Milestone 4 turns the M3 scorer into a release gate. `agentgate run --baseline <ref> --candidate <ref|path>` scores both versions, compares them case by case and blocks only on regressions that are both meaningful and statistically significant (PRD 7.5). Several choices were not fixed by the PRD.

## Decisions

### Statistics
1. **The case is the resampling unit.** A case's K repeats are averaged (0-1 metrics) or pooled (latency, cost) inside the case, and never treated as independent evidence. Baseline and candidate are resampled with the same case indices (paired). There are 10,000 resamples, from a fixed seed (`stats.seed` in `agentgate.yaml`), and every metric with the same number of paired cases shares one index matrix. The same inputs always give the same verdict.
2. **0-1 metrics** (`answer_correctness`, `groundedness`, `tool_selection_accuracy`, `retrieval_recall_at_5`):
   - BLOCK if the mean Δ is worse than `max_regression` AND the 95% CI excludes 0 in the bad direction.
   - WARN (the gate still passes) if Δ is worse than the threshold but the CI includes 0. The report suggests more repeats.
   - A change exactly at the threshold passes.
3. **Latency p95 and cost per success get a bootstrap CI too** (decided with the user, 2026-11-27). The relative change (candidate/baseline − 1) of the pooled statistic is bootstrapped the same way, and the same BLOCK/WARN rule applies with `max_relative_increase`. The PRD example shows "—" for their CI; we show the CI instead. A p95 over 150 samples is noisy: a 2-case smoke run moved −49% between two identical versions. A point-estimate rule would false-block A/A runs, and the PRD 8 target is 0/10.
4. **Too little data is never a block.** A metric with fewer than `policy.min_paired_cases` (10) paired cases, or an undefined statistic (e.g. no successes, so no cost per success), is `skipped`.

### Hard rules and precedence
5. **Provider noise is neutral.** An infra-error or judge-error rate above 5% on either side gives NO VERDICT (exit 2), not BLOCK (PRD 17: "infra error → neutral"). Agent failures (`step_limit`, `token_budget`) above 5% on the candidate BLOCK (PRD 7.5).
6. **Precedence:** a critical security failure > no verdict > block > warn > pass. A block computed on broken data can't be trusted, but safety beats provider noise.
7. **The critical-security rule is built and unit-tested, but nothing feeds it yet.** The security suite arrives in Milestone 5. Until then the report row reads "not run (M5)" and never blocks. Golden cases marked `critical` (gold-047, gold-049) are not security cases.

### Budget and cache
8. **The budget applies per version scored** (decided with the user, 2026-11-27). Each version's run is estimated before it starts and capped at `budget.max_usd_per_gate_run` ($3) by the runner. A full run costs about $1.71, so a gate with a cold baseline costs about $3.40. That cold-baseline cost is paid once and cached.
   - The estimate is the per-case-run cost of the newest complete run of this version with this judge and dataset. Failing that, any version with this judge and dataset; failing that, `budget.fallback_usd_per_case_run`.
   - An estimate over the cap gives "budget exceeded, no verdict" before any spend.
9. **Only the baseline is cached, and only complete runs qualify.** The key is (version_id, dataset hash, judge fingerprint, repeats, case count), and the run must be `completed` with no `--limit`. The candidate is always scored fresh. Otherwise an A/A run (`--baseline main --candidate main`) would compare a run with itself.

### Isolation
10. **Each version is scored in its own worker process** (`python -m agentgate _score`). Two versions of `agents.research_assistant` can't be imported into one Python process. The worker imports the *current* gate code first, then puts the version's checkout first on `sys.path` and imports the adapter. The gate code (dataset, judge, thresholds, scorers) is therefore identical for both sides, and only the agent differs. The worker checks that the adapter really came from that checkout. A unit test checks that the gate never imports the agent package itself.
11. **Git refs become detached worktrees** in a temp directory, one per distinct commit, always removed afterwards. A candidate may also be a directory (`.` = the working tree, with a `-dirty` SHA). A baseline must be a commit, so it is reproducible.
12. **The gate's configuration comes from the current checkout,** not from the baseline ref: both sides run the same dataset file and judge.
13. **The two versions are scored one after the other** (baseline first). This keeps budget accounting and output simple.

## Known limitations
- **Several metrics, no multiple-comparison correction.** Six metrics at 95% each means a chance CI exclusion happens now and then. A block also needs the threshold to be crossed, which filters most of these. The measured A/A noise bands (±0.04 for correctness, ±0.03 for groundedness at K=3, docs/benchmarks/RESULTS.md §1) sit inside the 0.05 threshold. The M7 A/A test measures the real false-block rate; add Holm or a joint bootstrap if it shows false blocks.
- **`.env` applies to both sides.** `AGENT_MODEL` in `.env` overrides a branch's default model, so a model swap needs `--candidate-env AGENT_MODEL=<model>`.
- **Both versions share the ingested KB.** A candidate with a different embedding model gives no verdict ("different embedding models"). A candidate that edits `kb/` documents is not detected; that needs a per-version ingest.
- **Time-of-day drift.** A cached baseline was measured hours or days earlier, so provider latency drift shows up as a latency change. The CI absorbs some of it. If the A/A test shows latency false blocks, add a maximum cache age.
- **`compare` needs full run ids** (uuids), not the 8-character prefixes the report prints.

## Consequences
- A PR gate with a cached baseline costs about $1.71 and takes about 7 minutes (concurrency 4).
- `agentgate compare --baseline-run <id> --candidate-run <id>` replays the policy on stored runs for free. On the M3 runs it blocks B→C on correctness (Δ −0.10, CI [−0.17, −0.03]) and C→B on latency (+79%) and cost per success (+338%). It refuses to compare A with B because their judges differ.
- Every decision is stored in `gate_decisions` with the full report (migration 0005), including no-verdict ones.
