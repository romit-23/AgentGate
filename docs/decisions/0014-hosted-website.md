# ADR 0014: A hosted website with GitHub sign-in and per-repository dashboards, at $0

- **Status:** Accepted
- **Date:** 2026-12-06
- **Lifts, for the hosted website only:** the PRD §3 v1 non-goal "Multi-tenant SaaS, billing, or user accounts beyond a single admin key". Accounts are allowed; billing is still a non-goal.
- **Replaces, for the website:** the Fly.io hosting decision (CLAUDE.md, PRD §21). The self-hosted dashboard (`fly.toml`, docs/deploy.md) is unchanged and stays optional.
- **Plan:** [docs/plans/2026-12-05-hosted-website.md](../plans/2026-12-05-hosted-website.md)
- **Numbering:** 0011–0013 are cited elsewhere (0013 in docs/deploy.md and `fly.toml`) without files, so this ADR takes 0014 to avoid a clash.

## Context
Today a user of the action sees results in the PR comment and the `AgentGate` check, nothing else. The dashboard (M8) shows only the runs in the database it reads: AgentGate's own. A static snapshot is live at agentgate-dashboard.pages.dev. On 2026-12-05 the owner asked for a website: a homepage with the demo video, a sign-in / create-account flow, and each user's own dashboard after login.

That needs accounts and multiple tenants, which PRD §3 rules out for v1. The owner also requires that the website **cost $0 on their side**: no paid plan, no card on file, no paid domain. Fly.io no longer offers a free allowance to new organizations, and a custom domain costs money every year, so the earlier hosting decision can't be used for the website.

## Decision
All eight were confirmed by the owner on 2026-12-06.

1. **Sign-in (D1): "Continue with GitHub" through a GitHub App** (its user-to-server OAuth, with `state` and PKCE). "Create account" is the same flow with sign-up copy; the account is created on first login. The App asks only for **Metadata: read**. No passwords, no email addresses stored.
2. **Results reach the site (D2) through the action, authenticated by GitHub Actions OIDC.** After the PR comment, `agentgate ci-publish` requests an OIDC token (audience = the site's origin) and POSTs to `/api/v1/ingest`. The site verifies the JWT against GitHub's JWKS (`iss`, `aud`, `exp`) and takes `repository_id` from it. The user creates no secret; the workflow needs `permissions: id-token: write`. **A failed upload never fails the gate or changes the verdict**: it adds one line to the PR comment. Opt-in through a new `dashboard-url` input (empty = no upload, so existing users see no change).
3. **What is stored (D3): the `GateReport` JSON and each run's per-case scores, latency and cost**, in the existing demo-bundle format (extended if `run.html` needs more). **No prompts, agent answers or retrieved text.** The site can say "we never see your prompts or your agent's answers".
4. **Who sees a repository (D4): anyone with access to it through the AgentGate App installation**, as GitHub lists it with the user's token at sign-in. **Changed 2026-12-06 (phase 4):** sign-in revokes the GitHub token at once (phase 2, kept on purpose), so there's no token to ask with later. The callback asks GitHub for the user's installations and their repositories before revoking it, and stores the ids with the session for 24 hours (`session_repos`); every dashboard query joins that list. Rejected: an App installation token per visit (needs the App's private key on Vercel, and org listings need the extra Members permission); keeping the user token (the owner wants none stored); installation owner only (org teammates see nothing). Cost: someone removed from a repository on GitHub can see its results for up to 24 hours; uninstalling hides them at once. AgentGate's own results stay public at `/demo` without login. Nothing else is readable without a session.
5. **Hosting (D5), $0:**
   - **Cloudflare Pages** (free) serves the static part: the homepage, the video and captions, `/demo` (the existing `make site` export), privacy, terms. Pages doesn't meter static bandwidth, so the 8.4 MB video costs nothing per view.
   - **Vercel Hobby** (free, no card) runs the dynamic part as a FastAPI app: sign-in, sessions, webhooks, ingest and the per-repository dashboards. Hobby is for **non-commercial use only**; AgentGate is free and MIT-licensed. Charging for it later would need Vercel Pro.
   - **Neon free** Postgres, a database separate from the CI database (in the same project, or a new free project).
6. **Domain (D6): free platform subdomains**, `*.pages.dev` for the homepage and `*.vercel.app` for the app (exact names picked when the projects are created). Both URLs are configuration (`WEB_SITE_URL`, `WEB_APP_URL`), so a custom domain later is a config change plus updating the GitHub App's URLs.
7. **Privacy policy and terms (D7):** plain-language drafts, marked **DRAFT** on the page until the owner approves or replaces them. Not presented as legal advice.
8. **Code (D8):** a new `web/` package in this repo. It reuses `app/`'s dashboard templates and views through the `Reader` protocol (`agentgate/reads.py`), with a per-request `RepoReader` scoped to one repository. **`web/` must not import the agent stack** (LangGraph, LiteLLM, `agents/`), to keep the serverless bundle small and cold starts short. The `agentgate-ci` package gains only the upload client. The 8.4 MB web MP4 is committed under `web/static/media/` and served by Pages, not Vercel.

### Consequences of serverless hosting
- **No state lives in the process.** Sessions, the access cache, rate-limit counters and webhook delivery ids are rows in Postgres. A per-instance JWKS cache is fine: it's refetched on an unknown `kid`.
- **One connection per request** through Neon's pooled endpoint. No long-lived pool.
- **Two origins.** The static homepage on `pages.dev` can't see the session cookie on `vercel.app` (both are public suffixes, so the cookies are host-only). "Sign in" on the homepage links to the app; the app's `/` sends signed-in users to `/app` and everyone else to the homepage.
- **Cold starts:** Neon scales to zero and Vercel functions start cold, so the first request after a quiet spell is slower. That's acceptable for a dashboard; the PR comment and check don't depend on the site.

## Security (tested, per the plan's §8)
Session cookie `HttpOnly; Secure; SameSite=Lax`, opaque id with only its hash stored, rotated at login, 14-day expiry, server-side revocation. CSRF tokens on every state-changing form. Webhook HMAC with a constant-time compare and replay protection. Tenant isolation enforced in the application **and** by Postgres row-level security, with tests that user A can't reach repo B through any route. The strict CSP from `app/headers.py` stays, with `media-src 'self'` added for the video. No tokens, cookies or JWTs in logs. "Delete my account" hard-deletes the user, their sessions and, if they were the last user with access, the repository's uploaded data.

## Alternatives considered
- **Fly.io + Neon (the earlier decision).** Runs the existing image unchanged, but costs a few dollars a month and needs a card. Rejected on cost.
- **Everything on Vercel.** One origin and simpler cookies, but the video and static files would count against Hobby's usage caps.
- **Everything on Cloudflare Workers.** Free and already in use, but Python Workers are beta (Pyodide) and can't use our Postgres driver, so the data layer would need rewriting for Neon's HTTP API. Most work, most risk.
- **Render free.** Runs the Docker image unchanged, but it sleeps after 15 minutes idle (about a minute to wake) and its free bandwidth (5 GB/month) would run out after about 600 video plays.
- **Plain GitHub OAuth App.** Simpler, but private repositories need the broad `repo` scope (read and write access to all the user's code).
- **Email and password.** Verification, reset flows and stored hashes. More to build and more to leak.
- **Per-repository upload tokens instead of OIDC.** Work outside GitHub Actions, but every user must create a secret. Kept as a possible later fallback.
- **Storing answers too.** Better debugging, but the site would hold users' model outputs.

## Free-tier limits to watch
Checked 2026-12-06 from third-party summaries, which disagree in places; re-check the official pages when the projects are created. Vercel Hobby: non-commercial use, monthly caps on invocations and CPU time, projects can be paused when a cap is hit. Neon free: limited storage (a gate result without answers is tens of kilobytes) and compute hours. Cloudflare Pages free: a monthly build limit (we upload directly, without builds). If a cap is hit, the website degrades; **the gate, PR comment and check are unaffected**.
