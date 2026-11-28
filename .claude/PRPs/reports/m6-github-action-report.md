# Implementation Report: Milestone 6 — GitHub Action + CI

## Summary
The gate runs on pull requests. A composite action (`action/action.yml`) checks out the PR's base, diffs the PR over the agent's paths, runs `agentgate run --baseline <base> --candidate <head>` when the agent changed, and publishes through `agentgate ci-publish`: ONE PR comment, edited in place, and an `AgentGate` check (success / failure / neutral). `agentgate.yml` runs it on every PR; `ci.yml` runs lint, mypy, unit and integration tests on every push. Design: ADR 0007. Live validation: docs/benchmarks/runs/2026-11-29-M6-pr-validation.md.

## Assessment vs Reality

| Metric | Predicted (Plan) | Actual |
|---|---|---|
| Complexity | Large | Large |
| Confidence | 7/10 | The code was right first time; three integration bugs only showed on live GitHub runs (below) |
| Files Changed | 8 new, 5 updated | 10 new, 9 updated |
| API spend | $6.50 (Neon) | $5.94 |
| PRs | 1 | 4 merged (#6 feature, #8/#9/#10 fixes) + demo #7 (closed unmerged) |

## Tasks Completed

| # | Task | Status | Notes |
|---|---|---|---|
| 1 | `agentgate/ci/publish.py` | done | + `no_changes_body` (#10) |
| 2 | `agentgate/ci/github.py` | done | repo pattern tightened after a test caught `../x` |
| 3 | `agentgate ci-publish` | done | + `--no-changes`, `--paths` (#10) |
| 4 | `action/action.yml` | done | + token removal before the candidate runs; publish on failure (#8); the path check (#10) |
| 5 | `ci.yml` | done | integration fails (not skips) on a missing DB when `CI=true` |
| 6 | `agentgate.yml` | done | the `paths:` filter was removed (#10) |
| 7 | README | done | |
| 8 | ADR 0007, TODO, CLAUDE.md | done | |
| 9 | Live validation | done | PR #7: ❌ BLOCKED → ✅, one comment |

## Validation Results

| Level | Status | Notes |
|---|---|---|
| Static analysis | pass | ruff, mypy strict, actionlint |
| Unit tests | pass | 663 (39 new) |
| Integration | pass | 26, locally and in CI |
| Live | pass | 5 runs on PR #7 (table in the validation doc) |

## Deviations from Plan
- **Trigger:** the plan used a workflow `paths: agents/**` filter. Live, a fix commit that reverts the change stops that filter from ever running again, leaving no check on the new head. The action now decides (#10).
- **Fork PRs** get a job summary, not a comment (planned; the token is read-only).
- A demo "real PASS" run (a harmless rewording) was added at the user's request, so a scored pass is on record, not only "nothing to gate".

## Issues Encountered
- My secret upload copied `.env`'s quotes into `OPENAI_API_KEY` (401). Re-uploaded through the dotenv parser.
- When setup failed, the publish step was skipped (#8).
- The no-history cost fallback ($0.02) put a cold version over the $3 cap (#9).
- The path filter (#10).
- `git add -A docs` would have swept the user's untracked `docs/reports/` PDF into a commit again; the auto-mode classifier stopped it. Explicit paths only.

## Next Steps
- [ ] Milestone 7 (trust layer)
- [ ] Branch protection: require AgentGate + CI; CODEOWNERS for `.github/`
- [ ] Marketplace repo / PyPI (docs/TODO.md)
