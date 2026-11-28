# ADR 0007: Running the gate on pull requests

- **Status:** Accepted
- **Date:** 2026-11-29
- **Refines:** ADR 0004 decision 12 (the gate's configuration comes from the current checkout: in CI that checkout is the PR's base). Supersedes nothing.

## Context
Milestone 6 puts the gate on pull requests (PRD 7.8): `action/action.yml` (composite), `.github/workflows/agentgate.yml` (the gate) and `.github/workflows/ci.yml` (lint, types, unit and integration tests on every push).

## Decisions
1. **The gate runs from the PR's base commit; the candidate is a worktree of the head SHA.** The gate's config, datasets, scorers, thresholds and the action itself come from the checkout it runs in. If CI checked out the head, a PR could loosen `agentgate.yaml`, edit a security case or change the action, and pass its own gate. Gate changes take effect after they merge.
2. **Verdict → check:** pass and warn → success (warn → failure with `fail-on-warn`); block → failure; no verdict → **neutral** (PRD 17: provider noise isn't the PR's fault); no report (the gate crashed) → failure. A job can only succeed or fail, so the verdict is a separate `AgentGate` check run created through the Checks API. The job fails on block, fail-on-warn, a crash, or a failure to post the verdict.
3. **One comment per PR,** identified by `<!-- agentgate:report -->` on its first line. It is edited in place on every push; a quote of the marker in a human's comment doesn't match. Bodies are truncated under GitHub's 65,536-character limit.
4. **Forked PRs are skipped, without a comment.** They get no secrets and a read-only token, so neither the gate nor a comment is possible. `pull_request_target` would make both possible by running the fork's code with the repo's secrets, which is the exact hole to avoid. The action writes the reason to the job summary and a notice, and exits 0. (This deviates from the playbook's "explanatory comment", which is impossible safely.)
5. **The candidate's code runs with the LLM key** (it has to call the model). Exposure is limited: only same-repo branches are gated; the checkout's git token is removed from `.git/config` before the candidate runs; `GITHUB_TOKEN` is passed only to the publish step.
6. **Database:** a persistent Postgres from secret `AGENTGATE_DATABASE_URL` (Neon, per CLAUDE.md) when set, so baselines are cached and a push costs ~$2.10. Otherwise a fresh pgvector service container per run, which re-scores the baseline every time (~$4.40). The KB is migrated and ingested on every run; ingestion is idempotent and costs < $0.01.
7. **Trigger: every pull request; the action decides whether to gate.** It diffs the PR against its base (`base...head`, as GitHub does) over the `paths` input (default `agents/`). No agent changes: a green check "no changes to the agent since the base", an existing report comment is updated to say so, nothing is installed for scoring and nothing is spent. Agent changes: the gate runs. *Changed 2026-11-29 after the live check:* a workflow-level `paths:` filter looks at the whole PR, so when a fix commit reverted the change the workflow never ran again and the new head had no AgentGate check at all, which a required check would wait on forever. Because of decision 1, gating a PR that only touches `agentgate.yaml`, `evals/` or `agentgate/` would be an A/A run at full cost; CI's tests cover those PRs.
8. **Cost controls:** `concurrency` cancels a superseded push's run; each version stays capped by `budget.max_usd_per_gate_run`; the job times out after 60 minutes.
9. **CI fails loudly on a missing database:** integration fixtures skip when Postgres is unreachable locally, but fail when `CI=true`, so a broken service container can't pass as green.

## Known limitations
- **The workflow file itself comes from the PR.** On `pull_request`, GitHub runs the workflow YAML from the PR's merge commit. Decision 1 stops a PR from loosening the gate through `agentgate.yaml`, the datasets, the scorers or the action, but a contributor with push access could edit `.github/workflows/agentgate.yml` to check out the head. Protect `.github/` with CODEOWNERS and required reviews; the gate can't defend against its own workflow being rewritten.
- A candidate's new dependencies aren't installed (the worker runs in the base's environment), so such a PR gets no verdict.
- Fork PRs can't be gated (decision 4). A maintainer-triggered dispatch is a possible follow-up.
- The action lives in this repo (`romit-23/AgentGate/action@<ref>`); the Marketplace listing PRD 7.8 asks for needs its own repo (docs/TODO.md).
