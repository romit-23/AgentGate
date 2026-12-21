# Plan: the organization base-permission check (website, ADR 0014)

Status: **open**, written 2026-12-06. This is the only open item from website phase 5 (hardening and launch). Everything else is live (see "State on 2026-12-06" below).

This file is self-contained: a new session can carry out the plan from this file plus CLAUDE.md, without the earlier transcripts.

## 1. The question

A signed-in user sees a repository's dashboard only if GitHub lists that repository for them at sign-in. **Does GitHub include repositories that an organization member can read only through the organization's base permission?** In that case the member isn't a collaborator on the repository and isn't in any team that has access to it.

- **If yes:** organization members see their organization's dashboards. Nothing to change; record the result.
- **If no:** those members get a 404 for a repository they can open on GitHub. This fails safe: nobody sees data they shouldn't, but a legitimate user is locked out. It needs either a documented limitation or a fix (section 6).

### What GitHub's docs say (read 2026-12-06)

From https://docs.github.com/en/rest/apps/installations?apiVersion=2022-11-28, the same sentences appear for both endpoints the sign-in uses:

> List repositories that the authenticated user has explicit permission (:read, :write, or :admin) to access for an installation.
>
> The authenticated user has explicit permission to access repositories they own, repositories where they are a collaborator, and repositories that they can access through an organization membership.

"Through an organization membership" suggests the answer is **yes**. The docs don't say whether the base permission counts as "access through an organization membership" or only team grants do. The unit tests use a fake GitHub, so they can't answer this. Only the real check can. docs/deploy.md currently quotes only the first sentence; quote both once the check has run.

## 2. How access works today (the code under test)

- **Sign-in** (`web/accounts.py`, callback): GitHub App user sign-in with `state` + PKCE. After reading the profile, the callback calls `accessible_repos(token)`, then **revokes the GitHub token** (keep doing that; it's an owner decision).
- **`HttpGitHub.accessible_repos`** (`web/github.py` ~line 167): `GET /user/installations?per_page=100`, then `GET /user/installations/{id}/repositories?per_page=100&page=N` for each installation. Limits: `MAX_INSTALLATIONS = 100`, `MAX_GRANTS = 1000`, `PAGE = 100`, `LIST_BUDGET_S = 5.0`. Past a limit it keeps what it has read so far. Each result is a `Grant(repository_id, installation_id)`.
- **Stored with the session** for 24 h in `session_repos` (`web/sql/0004_dashboard_access.sql`). To pick up a permission change, the user must **sign out and sign in again**.
- **Every dashboard read** goes through `DashboardStore` in `web/store.py` and joins `_VISIBLE` (session → `session_repos` → `repos`, matching both the repository id and the installation id). An unknown repository and a forbidden one return the same 404 (`web/dashboards.py`, `not_found()`).
- **`repos`** is filled by the App's webhooks (`installation`, `installation_repositories`; HMAC-checked, replay-safe). `/app` lists visible repositories even when they have **no results yet**. The list is a LEFT JOIN on `gate_results`, so the test needs no gate runs and no model spend.
- **The App's permissions:** Metadata: read only (decision D1). Any extra permission makes every installer re-approve. That needs an ADR and the owner's yes.
- **Tests that cover access:** `tests/unit/test_web_github.py` (listing, limits, fakes in `tests/unit/web_fakes.py`), `tests/unit/test_web_dashboards.py` and `tests/integration/test_web_dashboards.py`. The integration tests sweep every `/app` route as another user, with fakes and on Postgres.

## 3. State on 2026-12-06 (what's live)

| Thing | Where |
|---|---|
| Public site (Cloudflare Pages) | https://agentgate-ci.pages.dev (`/signin`, `/signup`, `/demo`, privacy, terms) |
| App (Vercel Hobby, team `agentgate1`, project `agentgate-ci`) | https://agentgate-ci.vercel.app (`/app`, `/app/{owner}/{repo}`, `/app/setup`, `/app/settings`) |
| Website database | Neon project `agentgate-website` (PG16, us-east-1, database `agentgate_web`); pooled URL in `.env` as `WEB_PROD_DATABASE_URL` |
| GitHub App | "AgentGate CI", slug `agentgate-ci`, https://github.com/apps/agentgate-ci; installed on `romit-23/AgentGate` only; webhook, callback and Setup URL point at the Vercel app |
| Package | `agentgate-ci` 0.2.0 on PyPI (tag `v0.2.0`, PR #39) |
| Action | `romit-23/agentgate-action` v0.2.0 on the Marketplace (Latest; `v0` moved), adds `dashboard-url` |
| Main | website phases 1-5 merged (#33, #38), release #39, docs #40 (merge 343efb2) |

The owner's account `romit-23` is in no organization. That is why this check hasn't run.

## 4. Option 1 (recommended): run the real check

It's free: no gate runs, no OpenAI spend, nothing on a card. It takes about 15 minutes of two people's time.

### Who does what

- **The owner** (account `romit-23`): creates the organization and the repository, installs the App, invites the helper, and does any sudo/2FA prompts. Claude can drive the owner's Firefox (`mcp__firefox__*`) for the clicks, but passwords, 2FA, sudo and "Authorize" are the owner's.
- **A helper:** a different person with their own GitHub account. **Not a second account of the owner's:** GitHub's terms allow one free personal account per person. The helper uses their own browser; Claude doesn't operate it.

### Steps

1. **Create the organization (owner).** https://github.com/account/organizations/new, Free plan. Suggested name: `agentgate-org-check` (any free name works).
2. **Set the base permission to Read (owner).** Organization → Settings → Member privileges → Base permissions → **Read**.
3. **Create a test repository (owner).** In the organization, **private**, e.g. `org-check`, with a README. Private is the meaningful case: anyone can already read a public repository on GitHub. Don't add collaborators and don't create teams.
4. **Install the App on the organization (owner).** https://github.com/apps/agentgate-ci/installations/new → the organization → "Only select repositories" → `org-check`. The Setup URL redirects to `/app/setup`.
   - Check that the webhook arrived: App settings → Advanced → Recent Deliveries shows `installation` → 200.
   - Optional database check (read-only, no secrets printed): `SELECT full_name FROM repos WHERE full_name = '<org>/org-check';` against `WEB_PROD_DATABASE_URL`.
5. **Positive control (owner).** Sign out and sign in again at https://agentgate-ci.pages.dev, open `/app`. `<org>/org-check` is listed and `/app/<org>/org-check` opens (empty dashboard). The owner has access as the organization's owner, so this only proves the plumbing works.
6. **Invite the helper (owner).** Organization → People → Invite member → role **Member** (not Owner). Don't add them to a team or as a collaborator on `org-check`. The helper accepts the invitation.
   - Check in the repository's Settings → Collaborators and teams that the helper's access shows as coming from the base permission.
7. **The check (helper).** At https://agentgate-ci.pages.dev → Sign in → authorize the App (GitHub asks every time, because the token is revoked after sign-in). Open `/app`.
   - **PASS:** `<org>/org-check` is listed, and `/app/<org>/org-check` returns the repository page (empty dashboard).
   - **FAIL:** it isn't listed, and `/app/<org>/org-check` is "Page not found".
   - The helper sends a screenshot of `/app`, with nothing else of theirs in view.
8. **Negative control (owner + helper).** Owner: set the base permission to **No permission**. Helper: sign out and sign in again, then open `/app`. Expected: `org-check` is gone and its URL is a 404. This shows the listing really followed the base permission, and that taking it away hides the dashboard after the next sign-in.
9. **Tidy up (owner).**
   - Uninstall the App from the organization. That deletes the organization's rows in `repos` and its `gate_results`; check `repos` no longer has `<org>/org-check`.
   - Remove the helper; delete the organization, or keep it for later checks.
   - The helper can delete their own account on the website at `/app/settings` → Delete account.

### Recording the result (whichever outcome)

- `docs/deploy.md`:
  - The "To check with real GitHub" paragraph in "Per-repository dashboards (phase 4)": replace it with the result, the date, both controls, and the full quote from section 1.
  - "Still to do" in the Vercel section: remove the item, or replace it with the follow-up.
- `CLAUDE.md` "Current milestone": change "**Open:** the org base-permission check..." to the result.
- This file: set Status to done, with the date and the outcome.
- Conventional commit `docs: ...` on a branch → PR → CI → merge commit titled "Merge pull request #N: <title>". Merge only when the owner says so (they may merge in Firefox).

## 5. Option 2 (if no helper is available): document the limitation

1. On the website, add one sentence where a user looks for a missing repository. In `web/templates/app.html` (the list / empty state) and/or `web/templates/setup.html`:
   > In an organization, you see a repository's dashboard when GitHub lists it as accessible to you through the AgentGate CI app. If one is missing, sign out and sign in again; if it's still missing, ask an organization owner to check your access.

   Keep the tone and markup of the surrounding template. Run Lighthouse a11y on the changed page; it must stay at 100.
2. `docs/deploy.md`: mark the item "not verified with a real organization", quote the docs sentence, and note that it fails safe (a 404, never a leak).
3. Tests: `make lint`, `make test`, `make test-integration`, `make test-e2e`. Then the security review.
4. Redeploy: `make web-vercel`, then `cd web-vercel && npx vercel deploy --prod --yes`. Re-export the Pages site only if a static page changed:
   ```
   WEB_SITE_URL=https://agentgate-ci.pages.dev WEB_APP_URL=https://agentgate-ci.vercel.app \
     WEB_DEMO_URL=https://agentgate-dashboard.pages.dev/ make web-site
   npx wrangler pages deploy web-site --project-name agentgate-ci --branch main
   ```
5. Keep option 1 as the way to close it later.

## 6. Option 3 (only if option 1 FAILS): a fallback for organization members

Don't build this before option 1 has run and failed. It changes sign-in and probably the App's permissions, so it needs a short ADR (next free number in `docs/decisions/`) and the owner's yes.

Candidate designs. **Each GitHub behaviour below is unverified;** check it against the docs and with the same test organization before coding:

- **A. Ask about each repository.** For each repository the App is installed on in an organization the user belongs to, call `GET /repos/{owner}/{repo}` with the user token and keep it if the response's `permissions.pull` is true. Open question: a user-to-server token may only see the same set of repositories the listing returned, in which case this adds nothing. Test it first with the helper's sign-in, through a temporary log line that records only counts.
- **B. Membership plus base permission.** Add the organization permission "Members: read". Call `GET /user/memberships/orgs/{org}` (state `active`), read the organization's `default_repository_permission`, and grant every installed repository in that organization when it isn't `none`. Open questions: whether members can read `default_repository_permission`, and whether the new permission is acceptable (every installer re-approves; the privacy page must list it).

Whichever is chosen:
- Keep the existing limits and budget: 100 installations, 1,000 repositories, 5 s. Past a limit, keep what was read.
- Keep revoking the token.
- Keep "unknown = forbidden = 404".
- Add fakes to `tests/unit/web_fakes.py`: an org member with base permission only, a member with No permission, an outside collaborator, and a removed member. Extend the isolation sweeps (unit + integration on Postgres).
- Update `web/templates/privacy.html` if GitHub is asked for anything new. The privacy page was approved by the owner on 2026-12-06, so a change goes back to the owner for approval.
- Run option 1 again to confirm the fix, including the negative control.

## 7. Also pending (owner's answer needed)

- **Branch cleanup:** 37 local and 31 remote branches are already merged into main: the milestone 1-8 branches, `feat/website-phase1..5`, `docs/website-phase0`, `chore/release-0.2.0`, `docs/release-0.2.0`, and the `fix/*`, `docs/*` and `ci/*` branches. Proposal: delete them locally and on GitHub, keeping `main` and the two `demo/*` branches that PRs referenced. Wait for the owner's yes; list first, then `git branch -d` (not `-D`) and `git push origin --delete <name>`.

## 8. Rules that apply (from CLAUDE.md and project memory)

- **Never use the OpenAI key** (credits exhausted since 2026-12-03). This plan needs no gate runs.
- Website hosting stays at **$0** (Cloudflare Pages + Vercel Hobby + Neon free; no card, no paid domain). A free GitHub organization costs nothing.
- `web/` imports nothing from `agentgate`, `agents`, `langgraph`, `litellm` or `deepeval`.
- No network calls in unit tests. Use fakes; real-API tests are `@pytest.mark.live`.
- **Secrets:**
  - Never print or send `.env` or any secret.
  - Move secrets between Firefox and `.env` with the clipboard + xclip method: the owner clicks Copy, xclip writes to `.env` without printing, and the clipboard is cleared only after a successful save.
- **Owner-only:** passwords, 2FA/sudo prompts, email codes, OAuth "Authorize" clicks, environment approvals, and what to merge or release.
- **Commits and PRs:**
  - Stage files by explicit path. `docs/reports/` and the root `2026-12-03-*.txt` files stay uncommitted.
  - Before committing code, run `make lint`, `make test`, `make test-integration` (and `make test-e2e` for web changes), then the security review.
  - Conventional commits ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. PR bodies end with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`. Merge commits are titled "Merge pull request #N: <title>".
- Local dev: the compose Postgres is on `127.0.0.1:5433` (`make up`); integration tests use the isolated `agentgate_test` database.

## 9. Project assessment (2026-12-06) and what to do next

Claude rated the whole project **84 / 100** on 2026-12-06, after the launch and the 0.2.0 release. It's an opinion, recorded here so the next work can aim at the weakest areas.

| Area | Score | Why |
|---|---|---|
| Engineering quality | 18/20 | Type-checked throughout (mypy strict), 1,192 unit tests, integration and browser tests (`make test-e2e`), clear boundaries (the gate talks to agents only through `AgentAdapter`, and `web/` imports nothing from the agent stack). Every result traces to version_id + dataset hash + judge version + git SHA. |
| Statistical rigor | 16/20 | Paired bootstrap with K repeats; an A/A test (0 of 10 blocked when nothing changed) and planted regressions (5 of 5 blocked), each with 95% bounds. Minus points: the small trial counts give wide bounds (false alarms up to 26%, catch rate at least 55%). |
| Measurement validity | 11/15 | Judge correctness agrees with hand labels (κ 0.81) but groundedness doesn't (κ 0.42 against a 0.6 target), so groundedness is warn-only (ADR 0009; `judge-v2`/`judge-v3` tested and rejected). Judge (`gpt-5.2`) and agent (`gpt-5.4-mini`) come from the same vendor, so the judge may favour its own vendor's answers. One synthetic knowledge base under test ("Northwind Cloud"). |
| Security and privacy | 14/15 | GitHub App sign-in with state + PKCE, the token revoked at sign-in, uploads signed with GitHub OIDC, HMAC-checked and replay-safe webhooks, rate limits in Postgres, isolation tests over every `/app` route, no prompts or answers stored. The gap is this plan's question (it fails safe). |
| Shipped and operations | 15/15 | PyPI (`agentgate-ci` 0.1.0, 0.2.0), the Marketplace action (v0.1.0, v0.2.0), live site and app, the static dashboard; trusted publishing with environment approvals; $0 website hosting; ADRs and a deploy guide. |
| Real-world proof | 10/15 | No users outside this repository yet. Tied to one paid provider: OpenAI credits ran out 2026-12-03, so no new gate runs; a gate run costs about $2.20 (budget $3). |

### Next improvements, in suggested order

Each one is a separate piece of work: confirm with the owner, plan, and record decisions in an ADR where the CLAUDE.md decisions table changes.

1. **Close this check** (sections 4-6). Small, free, needs a helper.
2. **Run the gate on a second provider** (also in `docs/TODO.md` under "Provider credits"). Goal: the gate works again without OpenAI credits, and the judge comes from a different vendor than the agent. `provider_api_key` already picks the key from the model's prefix (`gemini/`, `openai/`, `anthropic/`), so switching is mostly configuration. Requirements:
   - A judge that accepts `temperature=0`.
   - A new fingerprint: cached baselines are invalidated.
   - The M7 judge-validation (κ ≥ 0.6 against hand labels) re-run for the new judge, and the stack decision recorded in an ADR (as ADR 0003 did for OpenAI).
   - The owner funds the key and says so before any paid run.
3. **Fix groundedness.** The κ 0.42 failure was traced to the judge not seeing calculator results (ADR 0008/0009). Give the judge the tool outputs, re-label on the unused fresh sample v2, and make groundedness blocking again only if κ ≥ 0.6.
4. **Narrow the trust bounds:**
   - More A/A trials (`agentgate aa-test`) and more planted regressions (`agentgate planted-test`, new `evals/planted/v3.yaml`).
   - Each paid run needs the owner's budget yes (about $2-3 per version scored).
5. **Lower the cost per run:** a cheaper judge (once validated), and fewer repeats where the bootstrap allows it. Measure before and after; never at the expense of the A/A and planted results.
6. **One external repository.** Get one real repository outside this project to use the action with `dashboard-url`. It shows the setup checklist, OIDC upload and dashboards working for someone else, and would surface the first real usability issues.
7. **Branch cleanup** (section 7), on the owner's yes.
