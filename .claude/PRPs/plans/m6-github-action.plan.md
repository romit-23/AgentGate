# Plan: Milestone 6 — GitHub Action + CI

## Summary
Run the gate on every pull request that changes the agent, and report it where reviewers look: one PR comment that updates in place (found by a hidden HTML marker) and an `AgentGate` check (✅ pass/warn, ❌ block, ⏸️ neutral for no verdict). The work is a composite action (`action/action.yml`), a small typed GitHub client in the CLI (`agentgate ci-publish`, unit-tested), two workflows (`ci.yml` for lint, types and tests on every push; `agentgate.yml` for the gate on agent PRs), and a README section. Done when a real PR in this repo with a broken prompt shows a red check and the blocked comment, and a fix commit on the same PR turns it green.

## User Story
As a developer opening a PR that changes the agent, I want the gate to run automatically and post its verdict on the PR, so that a regression is blocked before merge without anyone running `agentgate` by hand.

## Problem → Solution
The gate exists only as a local CLI (`agentgate run --baseline … --candidate …`) → a PR triggers it, the verdict lands as a single updating comment plus a check, and a fork PR without secrets is skipped cleanly instead of failing.

## Metadata
- **Complexity**: Large (new external integration: GitHub REST API, Actions)
- **Source PRD**: `docs/PRD.md` §7.8, §17 (infra error → neutral); `docs/PLAYBOOK.md` Milestone 6
- **Estimated Files**: 8 new, 5 updated

---

## UX Design

### Before
```
PR #12 "tweak system prompt"     checks: CI ✅ (none for the agent)
reviewer must run `uv run agentgate run --baseline main --candidate pr-branch` locally
```

### After
```
PR #12 "tweak system prompt"
  ❌ AgentGate — blocked: tool_selection_accuracy −0.18 [−0.29, −0.09]
  ✅ CI / lint-and-unit   ✅ CI / integration

  💬 agentgate (one comment, edited on every push)
  <!-- agentgate:report -->
  ❌ AgentGate: BLOCKED   candidate 3c1d2e0 vs baseline 89416d5   (50 cases × 3 runs, + 25 security cases)
  | Metric | Baseline | Candidate | Δ | 95% CI | Verdict |
  ...
  Run: https://github.com/romit-23/AgentGate/actions/runs/123 · updated for 3c1d2e0
```
Fork PR: job ✅ "skipped: forked PRs don't receive secrets" in the job summary, no comment (the token is read-only).

### Interaction Changes
| Touchpoint | Before | After | Notes |
|---|---|---|---|
| PR touching `agents/**` | nothing | `AgentGate` check + one comment | comment edited, never duplicated |
| Every push | nothing | `CI` workflow: ruff, mypy, unit, integration | the integration job would have caught the #3 regression |
| `agentgate ci-publish` | — | new CLI command | posts comment + check run from the gate's JSON/markdown reports |

---

## Mandatory Reading

| Priority | File | Lines | Why |
|---|---|---|---|
| P0 | `agentgate/cli.py` | `GATE_EXIT`, `_emit`, `_write_reports`, `run` options | exit codes 0/1/2, `--report-md/--report-json` |
| P0 | `agentgate/reporters/json_report.py` | all | `GateReport.verdict.verdict` is what ci-publish reads |
| P0 | `agentgate/gate/orchestrate.py` | `run_gate`, docstring | the gate config comes from the CURRENT checkout (ADR 0004 #12) |
| P0 | `agentgate/gate/versions.py` | all | refs → worktrees; refs starting with "-" rejected |
| P1 | `agentgate/settings.py` | all | env names the gate reads (`DATABASE_URL`, `OPENAI_API_KEY`, …) |
| P1 | `agents/research_assistant/db.py`, `kb/ingest.py` | `main` | `make migrate`, `make ingest` entry points (ingest is idempotent: unchanged docs skip embedding) |
| P1 | `Makefile`, `pyproject.toml` | all | commands CI must mirror; `addopts` deselects integration/live |
| P2 | `tests/unit/conftest.py` | all | network guard: the GitHub client must be tested with `httpx.MockTransport`, never real HTTP |
| P2 | `docker-compose.yml` | db service | the pgvector image CI's service container uses (`pgvector/pgvector:pg16`) |

## External Documentation (well-known GitHub behaviour; re-check during implementation)

| Topic | Key takeaway | Gotcha |
|---|---|---|
| `pull_request` from forks | `GITHUB_TOKEN` is read-only and secrets are empty | can't comment or create check runs; `pull_request_target` would expose secrets to untrusted code, so **don't use it** |
| Issue comments API | `GET /repos/{o}/{r}/issues/{n}/comments` (paginated, `per_page=100`), `POST` same, `PATCH /repos/{o}/{r}/issues/comments/{id}` | body max 65,536 chars, so truncate the markdown |
| Check runs API | `POST /repos/{o}/{r}/check-runs` with `name`, `head_sha`, `status=completed`, `conclusion` ∈ success/failure/neutral, `output.title/summary` | needs `permissions: checks: write`; summary max 65,535 chars |
| `actions/checkout` | `fetch-depth: 0` for worktrees of both SHAs; `ref:` picks the checkout | default checkout for PRs is the merge ref, so set it explicitly |
| Composite actions | `runs.using: composite`, each `run` step needs `shell:`; `${{ github.action_path }}` = the action's own dir | steps can't use `continue-on-error`-style exit capture except via `set +e` in shell |
| `concurrency` | `group: agentgate-${{ github.event.pull_request.number }}`, `cancel-in-progress: true` | stops paying for superseded pushes |

---

## Design decisions (to record in ADR 0007)

1. **The gate runs from the PR's BASE checkout, with the candidate as a worktree of the head SHA.** The gate's config, datasets, scorers and thresholds come from the current checkout (ADR 0004 #12). If CI checked out the head, a PR could loosen `agentgate.yaml` (or edit a security case) and pass its own gate. Consequence: changes to the gate itself take effect after they merge, which is the point.
2. **Verdict → check (decided here; veto at review):**

   | verdict | `AgentGate` check | job | comment header |
   |---|---|---|---|
   | pass | success | ✅ | ✅ PASSED |
   | warn | success (failure with `fail-on-warn: true`) | ✅ / ❌ | ⚠️ PASSED WITH WARNINGS |
   | block | failure | ❌ | ❌ BLOCKED |
   | no_verdict | **neutral** (PRD 17) | ✅ | ⏸️ NO VERDICT |
   | gate crashed (no report file) | failure | ❌ | "the gate failed to run" + run link |

   A real neutral needs a check run created through the Checks API, because a job can only succeed or fail. The job itself fails only on block (or warn with `fail-on-warn`), so the red ❌ is visible in both places.
3. **Forked PRs (no secrets):** no comment and no check is possible with a read-only token. The action detects it (empty LLM key, or `head.repo.full_name != github.repository`), writes the explanation to `$GITHUB_STEP_SUMMARY` plus a `::notice::`, and exits 0. *This deviates from the playbook's "explanatory comment"*: the comment is impossible without `pull_request_target`, which would be unsafe.
4. **Database: OPEN QUESTION for the user** (the plan supports both; the workflow picks one):
   - (a) **Ephemeral `pgvector/pgvector:pg16` service container** (default): zero setup, but no baseline cache across runs, so every gate run also scores the baseline. That's ~$4.40 per PR push instead of ~$2.10. KB ingest per run costs < $0.01 (embeddings).
   - (b) **Persistent Postgres** (the Neon decision in CLAUDE.md) via secret `AGENTGATE_DATABASE_URL`: the baseline is cached after its first run, so ~$2.10 per push. It needs pgvector enabled on Neon, a one-time migrate + ingest, and the secret.
   The workflow uses (b) when the secret is set, else (a): `DATABASE_URL: ${{ secrets.AGENTGATE_DATABASE_URL || 'postgresql://agentgate:agentgate@localhost:5432/agentgate' }}`.
5. **Trigger paths:** `agents/**` only (plus `workflow_dispatch`). With decision 1, a PR that only edits `agentgate.yaml`, `evals/**` or `agentgate/**` would be gated by the base's config and code anyway (A/A, pure cost), and `kb/**` edits aren't reflected (both sides share the ingested KB, docs/TODO.md). CI covers those PRs.
6. **Cost controls:** concurrency cancels superseded runs; the budget cap stays $3 per version (`agentgate.yaml`); `timeout-minutes: 60`.
7. **Install:** the action runs `uv sync --frozen` in the base checkout by default (input `install-command`). In this repo that installs both the gate and the agent. External repos must install their agent's dependencies too; the README says so. Not on PyPI yet (TODO).
8. **One comment:** found by the marker `<!-- agentgate:report -->` among comments, edited in place (PATCH); created only if none exists. The body is the gate's markdown, plus a footer with the Actions run link and the head SHA, truncated under 65,000 chars with a "see the run" note.

---

## Patterns to Mirror

### CLI command + exit codes
```python
# SOURCE: agentgate/cli.py (GATE_EXIT, _emit)
GATE_EXIT = {"pass": 0, "warn": 0, "block": 1, "no_verdict": 2}


def _emit(report: GateReport, md: Path | None, js: Path | None) -> int:
    typer.echo(render_markdown(report))
    _write_reports(report, md, js)
    return GATE_EXIT[report.verdict.verdict]
```
`ci-publish` reads the stored JSON via `GateReport.model_validate_json`, not by re-running anything.

### Typed errors, no secrets in messages
```python
# SOURCE: agentgate/scorers/judge.py (JudgeLLM._complete)
detail = type(exc).__name__ + (f", HTTP {status}" if status else "")
raise JudgeError(f"judge call to {self._model_id} failed ({detail})") from None
```
`GitHubError(f"GitHub {method} {path_template} failed (HTTP {status})")`: never the token, never the response body (it can echo input).

### Seams for tests
```python
# SOURCE: agentgate/cli.py ("--- seams (tests replace these) ---")
settings_factory: Callable[[], GateSettings] = GateSettings
score_worker: ScoreWorker = subprocess_worker
```
Add `github_client_factory: Callable[[str, str], GitHubClient]` (token, api_url). Tests inject a client built on `httpx.MockTransport`.

### Logging
```python
# SOURCE: agentgate/cache.py
logger.info("gate.cache_lookup", extra={"version_id": key.version_id, "hit": run_id is not None})
```
→ `ci.comment_updated` / `ci.comment_created` / `ci.check_created`, with ids only.

### Test structure
```python
# SOURCE: tests/unit/test_gate_cli.py (fixture + CliRunner)
result = CliRunner().invoke(cli.app, ["compare", *args], catch_exceptions=False)
assert result.exit_code == 1, result.output
```

---

## Files to Change

| File | Action | Justification |
|---|---|---|
| `agentgate/ci/__init__.py` | CREATE | package |
| `agentgate/ci/github.py` | CREATE | `GitHubClient` (httpx, sync): `find_comment(marker)`, `upsert_comment`, `create_check_run`; `GitHubError` |
| `agentgate/ci/publish.py` | CREATE | pure: `Outcome` from verdict + fail_on_warn; `comment_body(report_md, run_url, sha)`; `check_output(report)`; skipped/crashed bodies |
| `agentgate/cli.py` | UPDATE | `ci-publish` command + `github_client_factory` seam |
| `pyproject.toml` | UPDATE | `httpx>=0.27` to runtime deps (already installed transitively; make it explicit) |
| `action/action.yml` | CREATE | composite action |
| `.github/workflows/ci.yml` | CREATE | lint + mypy + unit; integration with a pgvector service |
| `.github/workflows/agentgate.yml` | CREATE | the gate on PRs touching `agents/**` |
| `tests/unit/test_ci_github.py` | CREATE | client against `httpx.MockTransport` |
| `tests/unit/test_ci_publish.py` | CREATE | outcome table, bodies, truncation, the CLI command |
| `README.md` | UPDATE | "Use AgentGate in your repo" (copy-paste workflow, secrets, forks, cost) |
| `docs/decisions/0007-ci-integration.md` | CREATE | the decisions above |
| `docs/benchmarks/runs/2026-11-29-M6-pr-validation.md` | CREATE | the live PR evidence |
| `docs/TODO.md`, `CLAUDE.md` | UPDATE | Marketplace repo, PyPI, per-version KB; milestone line |

## NOT Building
- Publishing to the GitHub Marketplace / a separate `romit-23/agentgate-action` repo: Marketplace needs `action.yml` at a public repo's root. TODO, after M6 works in this repo.
- Publishing `agentgate-ci` to PyPI.
- A GitHub App, `pull_request_target`, or commenting on fork PRs.
- Re-ingesting the KB per version (kb/ edits in a PR are not gated; existing TODO).
- Installing a candidate's NEW dependencies (a PR that adds a package to the agent gets no verdict: the worker runs in the base's environment). Documented.
- The 3 portfolio demo PRs (the playbook's follow-up question): only the one done-criterion PR here.

---

## Step-by-Step Tasks

### Task 1: `agentgate/ci/publish.py` (pure)
- **ACTION**: `MARKER = "<!-- agentgate:report -->"`; `MAX_BODY = 65_000`.
  - `class Outcome(BaseModel)`: `conclusion: Literal["success", "failure", "neutral"]`, `exit_code: int`, `title: str`.
  - `outcome(report: GateReport, *, fail_on_warn: bool) -> Outcome`, following decision 2's table. Title e.g. "blocked: tool_selection_accuracy −0.18 [−0.29, −0.09]": the first BLOCK metric or hard-rule reason, else the verdict word.
  - `comment_body(markdown: str, *, run_url: str | None, head_sha: str) -> str`: MARKER + "\n" + markdown + "\n\n" + footer; truncate the markdown part so the total ≤ MAX_BODY, adding "… (truncated; full report in the run)".
  - `crashed_body(run_url, head_sha)` and `skipped_summary(reason)`.
- **MIRROR**: reporters/markdown.py (plain text, no ANSI).
- **GOTCHA**: the marker must be the first line, so a user's quote of it in another comment isn't matched; `find_comment` matches `body.startswith(MARKER)` and author `github-actions[bot]` when given.
- **VALIDATE**: `test_ci_publish.py`: every verdict × fail_on_warn; truncation keeps the marker and the footer; a crashed run is a failure.

### Task 2: `agentgate/ci/github.py`
- **ACTION**: `class GitHubClient`: `__init__(token: str, repo: str, api_url: str = "https://api.github.com", *, transport: httpx.BaseTransport | None = None)`; a sync `httpx.Client` with `Authorization: Bearer …`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, timeout 30 s.
  - `find_comment(pr: int, marker: str) -> int | None`: pages through `per_page=100` until a short page.
  - `upsert_comment(pr, body, marker) -> tuple[int, bool]` (id, created).
  - `create_check_run(head_sha, name, conclusion, title, summary) -> int`.
  - `GitHubError` on non-2xx: method, path template and status only.
- **GOTCHA**: repo comes from `GITHUB_REPOSITORY` (`owner/name`); validate it with `^[\w.-]+/[\w.-]+$` before building URLs. 403 on a fork token → a clear `GitHubError("…(HTTP 403): read-only token (fork PR?)")`.
- **VALIDATE**: `test_ci_github.py` with `httpx.MockTransport`: the second page holds the marker comment → PATCH; no comment → POST; a 403 raises without leaking the token; the headers are sent.

### Task 3: `agentgate ci-publish`
- **ACTION**: options `--report-json PATH`, `--report-md PATH`, `--pr INT`, `--head-sha`, `--repo` (default env `GITHUB_REPOSITORY`), `--run-url` (default built from `GITHUB_SERVER_URL/GITHUB_REPOSITORY/actions/runs/GITHUB_RUN_ID`), `--fail-on-warn`, `--check-name AgentGate`. The token comes from env `GITHUB_TOKEN` only (never a flag).
  - Report files missing or invalid → crashed body, failure check, exit 1.
  - Else upsert the comment, create the check run, and append the markdown to `$GITHUB_STEP_SUMMARY` if set. Exit `outcome.exit_code`.
  - A GitHub API failure → print it, exit 1 (the job must not look green when the verdict wasn't posted).
- **VALIDATE**: CliRunner tests with a fake client: block → exit 1, the comment and a failure check; no_verdict → exit 0 + neutral; fail-on-warn; missing report → exit 1 + crashed comment.

### Task 4: `action/action.yml`
- **ACTION**: composite. Inputs:
  - `config` (default `agentgate.yaml`), `repeats` (default ''), `fail-on-warn` (default 'false');
  - `install-command` (default `uv sync --frozen`), `setup-command` (default `uv run python -m agents.research_assistant.db && uv run python -m agents.research_assistant.kb.ingest`; '' to skip);
  - `python-version` (3.12), `github-token` (default `${{ github.token }}`).
  Steps:
  1. **Fork/secret check**: `if [ -z "$OPENAI_API_KEY$GEMINI_API_KEY$ANTHROPIC_API_KEY" ]` or the head repo ≠ `github.repository` → write the summary + notice, set output `skipped=true`, exit 0. Later steps use `if: steps.guard.outputs.skipped != 'true'`.
  2. `actions/checkout@v4` with `ref: ${{ github.event.pull_request.base.sha }}`, `fetch-depth: 0` (decision 1).
  3. `astral-sh/setup-uv@v6` (python-version input).
  4. Install; 5. setup (migrate + ingest).
  6. Gate: `set +e; uv run agentgate run --baseline "$BASE_SHA" --candidate "$HEAD_SHA" --config "$CONFIG" ${REPEATS:+--repeats "$REPEATS"} --report-md "$RUNNER_TEMP/agentgate.md" --report-json "$RUNNER_TEMP/agentgate.json"; echo "code=$?" >> "$GITHUB_OUTPUT"; exit 0`.
  7. Publish: `uv run agentgate ci-publish --report-json … --report-md … --pr "$PR" --head-sha "$HEAD_SHA" ${FAIL_ON_WARN}`. Its exit code is the job's.
- **GOTCHA**: pass every `${{ }}` value through `env:`, never inline in `run:` (script injection via branch names or titles). SHAs, not branch names, for `--baseline/--candidate`: `versions.py` rejects refs starting with "-". The candidate SHA must exist locally (`fetch-depth: 0` on the base checkout fetches PR heads? **No**: fork heads aren't fetched, and same-repo heads are only fetched as branches). Add `git fetch origin "$HEAD_SHA"` explicitly.
- **VALIDATE**: `actionlint` if available (`uvx actionlint` isn't a Python tool; use the `rhysd/actionlint` docker image or skip), plus a YAML-load unit test that checks the inputs, that every `run` step has `shell`, and that no `run` contains `${{`.

### Task 5: `.github/workflows/ci.yml`
- **ACTION**: on `push` and `pull_request`. Job `lint-and-unit`: checkout, setup-uv, `uv sync --frozen`, `make lint`, `make test`. Job `integration`: `services.db: pgvector/pgvector:pg16` (POSTGRES_* env, health check, port 5432), `DATABASE_URL=postgresql://agentgate:agentgate@localhost:5432/agentgate`, `make test-integration`.
- **GOTCHA**: the integration fixtures use the separate `agentgate_test` DB on the same server (tests/integration/conftest.py derives it from DATABASE_URL). The compose port 5433 is local-only; CI uses 5432.
- **VALIDATE**: green on the M6 PR itself.

### Task 6: `.github/workflows/agentgate.yml`
- **ACTION**: `on: pull_request: paths: ['agents/**']` + `workflow_dispatch`; `permissions: {contents: read, pull-requests: write, checks: write}`; `concurrency` (decision 6); `timeout-minutes: 60`; the pgvector service (decision 4a); env from secrets: `OPENAI_API_KEY`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and `DATABASE_URL` per decision 4. Step: `uses: ./action` (a local path; it needs the repo checked out first, so do a plain `actions/checkout` of the base, then `uses: ./action`).
- **GOTCHA**: `uses: ./action` reads action.yml from the checked-out tree, which is the base after step 1, so the action itself can't be modified by the PR either (good, same reason as decision 1).
- **VALIDATE**: the live PR (Task 9).

### Task 7: README "Use AgentGate in your repo"
- Copy-paste workflow; the secrets table (`OPENAI_API_KEY` required, `LANGFUSE_*` optional, `AGENTGATE_DATABASE_URL` optional for the cache); what each verdict looks like; forks; cost per push; the base-checkout rule; making `AgentGate` a required check in branch protection.

### Task 8: ADR 0007, TODO, CLAUDE.md

### Task 9: Live validation (real APIs; ~$6.50–$9; needs the user to add secrets first)
1. The user adds `OPENAI_API_KEY` (and optionally `LANGFUSE_*`, `AGENTGATE_DATABASE_URL`) under Settings → Secrets → Actions.
2. Merge the M6 PR (the workflows must be on `main`: `agentgate.yml` runs from the base).
3. Branch `demo/m6-broken-prompt`: M4's planted change (remove the "always use search_kb / calculator" rules), which is known to block on tool_selection_accuracy. Open a PR → expect ❌ and the BLOCKED comment.
4. Push a fix commit (restore the rules) → expect ✅ and the SAME comment edited to PASSED.
5. Record both in `docs/benchmarks/runs/2026-11-29-M6-pr-validation.md` (links, verdicts, cost, run durations). Close the demo PR unmerged.

---

## Testing Strategy

| Test | Input | Expected | Edge? |
|---|---|---|---|
| outcome | block | failure, exit 1 | |
| outcome | warn + fail_on_warn | failure, exit 1 | ✓ |
| outcome | no_verdict | neutral, exit 0 | ✓ |
| comment body | 80k-char markdown | ≤ 65,000, marker first, footer kept | ✓ |
| find_comment | marker comment on page 2 | its id | ✓ |
| find_comment | marker quoted mid-body by a human | not matched | ✓ |
| upsert | none exists | POST | |
| GitHub 403 | fork token | GitHubError, no token in the message | ✓ |
| ci-publish | report json missing | crashed comment + failure, exit 1 | ✓ |
| action.yml | parsed | no `${{` inside `run:` | ✓ |

## Validation Commands
```bash
make lint && make test && make test-integration
uv run agentgate ci-publish --help
```

## Acceptance Criteria (PLAYBOOK M6)
- [ ] `action/action.yml` runs the gate base vs head, upserts ONE comment, sets the check from the verdict
- [ ] Inputs: config, repeats, fail-on-warn; secrets via env
- [ ] Fork PRs: neutral skip (summary + notice; no comment possible, see decision 3)
- [ ] `ci.yml` (lint, mypy, unit + integration) and `agentgate.yml` (gate on `agents/**`)
- [ ] README "Use AgentGate in your repo"
- [ ] A real PR: broken prompt → ❌ + blocked comment; fix commit → ✅, same comment updated

## Risks
| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| CI cost with an ephemeral DB (~$4.40 per push) | High under (a) | Medium | concurrency cancel; option (b) Neon secret |
| GitHub runner time: ~15–20 min per side, sequential | Medium | Medium | timeout 60; a cached baseline under (b) |
| A neutral check doesn't satisfy a "required check" | Low | Medium | GitHub treats neutral as passing for required checks; document it |
| `uv sync --frozen` misses the candidate's new deps | Low | Low | no verdict, documented |
| The broken-prompt demo doesn't block the same way as in M4 (model drift) | Low | Medium | M4 blocked at −0.18 on tool selection; if it doesn't block, report it and pick another planted change with the user |

## Notes
- Total M6 API spend estimate: the live demo, 2 gate runs: (a) ~$8.80 / (b) ~$6.50. CI's unit/integration jobs cost $0 (no network in unit tests).
- Secrets the user must add (exact names): `OPENAI_API_KEY` (required), `LANGFUSE_PUBLIC_KEY` + `LANGFUSE_SECRET_KEY` (optional), `AGENTGATE_DATABASE_URL` (optional, decision 4b).
