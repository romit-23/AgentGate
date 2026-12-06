# Plan: the AgentGate website (homepage + accounts + each user's own dashboard)

> **Status (2026-12-06):** phase 0 done (mockup approved); phase 1 done and live at https://agentgate-ci.pages.dev (PR #33); phase 2 done on `feat/website-phase2` (PR #34: GitHub sign-in with the real **AgentGate CI** App, sessions, `/app`, settings, sign out, delete; security review fixed); phase 3 code done on `feat/website-phase3` (webhooks → `installations`/`repos`, `POST /api/v1/ingest` with GitHub Actions OIDC, upload format `agentgate.upload/v1` in `web/upload.py`, `ci-publish --upload-url` and the action's `dashboard-url` input; tested with fake deliveries and tokens and on Postgres; live once the app is deployed). Decided 2026-12-06 for phase 3: PyJWT[crypto] verifies the tokens; uploads go in the website's own `gate_results` table, not the gate's schema, so `web/` still imports no `agentgate` (phase 4 renders them without `RepoReader`); fakes now, live webhooks after the Vercel deploy. Phase 4 code done on `feat/website-phase4` (stacked on phase 3): `/app` repository list, `/app/{owner}/{repo}` history with trend charts, decision pages, `/app/setup` live checklist; access is the repository list GitHub gives at sign-in, kept 24 h (D4 changed 2026-12-06, owner's choice). Phase 5 code done on `feat/website-phase5` (stacked on phase 4, PR #36): rate limits in Postgres (`web/limits.py`, `web/sql/0005`), HSTS, the app's public paths redirected to the site, the Vercel deploy folder (`make web-vercel`), a Playwright e2e test (`make test-e2e`), a Lighthouse/a11y pass on the signed-in pages; the deploys themselves are owner steps (docs/deploy.md). D1–D8 confirmed by the owner (D1–D4, D7, D8 as recommended; D5/D6 changed to $0 hosting, see the table). ADR: [0014](../decisions/0014-hosted-website.md). Where this file still says Fly, ADR 0014 wins.
>
> Paste this whole file into a new Claude Code session opened in `/home/adra2307/Desktop/agentgate`,
> or tell the session: "Read docs/plans/2026-12-05-hosted-website.md and follow it."

## 0. Read first, then confirm with the owner

You are building a public website for AgentGate: a homepage with the demo video, a sign-in / create-account flow, and, after login, **each user's own AgentGate dashboard** for the repositories where they use the gate.

Before writing code, read:

- `CLAUDE.md` (stack, conventions, decisions, the **OpenAI key rule**)
- `docs/PRD.md` §3 (non-goals), §18 (future work), §19 (repo layout)
- `docs/deploy.md` (how the dashboard is deployed today, read-only DB role, static export)
- `app/` (FastAPI app: `main.py`, `routes/dashboard.py`, `routes/api.py`, `views.py`, `headers.py`, `security.py`, `templates/`, `static/style.css`)
- `agentgate/reads.py` (the `Reader` protocol and `PostgresReader`: the dashboard's only data seam)
- `agentgate/reporters/json_report.py` (`GateReport`, the JSON the action already produces)
- `agentgate/demo_bundle/` and `agentgate/demo.py` (an existing format for runs **without answers**: scores, latency, cost per case-run)
- `action/action.yml` and `marketplace/agentgate-action/` (how the action runs the gate and calls `agentgate ci-publish`)

**This conflicts with a v1 non-goal.** PRD §3 says: "Multi-tenant SaaS, billing, or user accounts beyond a single admin key." CLAUDE.md says to list such work in `docs/TODO.md` instead of building it. The owner asked for this website on 2026-12-05, so:

1. Ask the owner to confirm the decisions in §2 (one question per decision, with the recommendation first).
2. Then write an ADR lifting the non-goal **for the hosted website only** (accounts via GitHub; still no billing). Before picking its number, grep for references: 0011–0013 are cited in `docs/deploy.md` and the M8 plan but may not exist as files. Use the next unused number.
3. Update PRD §3, add the website as a v2 section, and update CLAUDE.md's "Current milestone".

## 1. Hard rules (from CLAUDE.md; they apply all the time)

- **Never use the OpenAI key.** The credits ran out on 2026-12-03. Nothing in this project needs an LLM. Don't run `make test-live`, `agentgate run`, `aa-test`, `planted-test` or the gate against real models.
- No real network calls in unit tests: fake GitHub (OAuth, App API, OIDC JWKS) with local fixtures. Real-API tests get `@pytest.mark.live` and are skipped by default.
- Type hints everywhere. `make lint` (ruff + mypy strict, tests included) must pass, as must `make test` and `make test-integration`.
- Async I/O for network and DB. Plain-SQL migrations (ADR 0001) in `agentgate/sql/` or `migrations/`, as the repo does now.
- The gate never imports LangGraph; the website never touches the agent.
- Secrets only in `.env` (gitignored). Add every new variable to `.env.example` with no real value. Never paste keys into chat.
- Conventional commits, grouped by concern. **Don't push, open PRs or merge unless the owner says so.** Branch per phase.
- Keep the stack: **FastAPI + Jinja2 + HTMX, no SPA, no JS build step, no external fonts or CDNs**, matching the current dashboard and its strict CSP in `app/headers.py`.
- Every result shown must stay traceable to version_id + dataset hash + judge version + git SHA, as the dashboard does today.

## 2. Decisions (recommendation first; confirm each with the owner)

| # | Decision | Recommendation | Why / alternatives |
|---|---|---|---|
| D1 | How users sign in / create an account | **"Sign in with GitHub" through a GitHub App** (the App's user OAuth). "Create account" is the same flow, with sign-up copy; the account is created on first login. | Users are GitHub users, and a GitHub App gives per-repository access without broad OAuth scopes (`repo` would be needed for private repos with a plain OAuth App). No passwords to store, reset or leak. Alternatives: an OAuth App (simpler, but broad scopes) or email + password (verification, reset, breach risk). |
| D2 | How a user's results reach the website | **The action uploads each gate result to `POST /api/v1/ingest`, authenticated by the GitHub Actions OIDC token** (audience = the site URL). The site verifies the JWT against GitHub's JWKS and reads `repository_id` / `repository` from it. | No secret for the user to create. Needs `permissions: id-token: write` in the workflow. Fallback for later: per-repo upload tokens. Alternative: users give the site their Postgres URL; rejected, because we'd hold credentials to their databases. |
| D3 | What is uploaded and stored | **The `GateReport` JSON, plus the two runs' per-case scores, latency and cost in the demo-bundle format: no prompts, no answers, no retrieved text.** | Privacy by design: the site can say "we never see your prompts or your agent's answers." Check that `demo_bundle`'s format holds everything `run.html` needs; extend it rather than invent another. |
| D4 | Who can see a repo's dashboard | **Users with access to the repository through the AgentGate GitHub App installation** (as GitHub lists it with the user's token at sign-in, before the token is revoked; kept with the session for 24 h. Changed 2026-12-06 in phase 4 from "checked with the user's token, cached about 10 min", because the token is no longer kept). Public demo: AgentGate's own repo at `/demo`, no login. | Mirrors GitHub permissions; nothing to administer. |
| D5 | Where it runs | **Decided 2026-12-06: $0.** Static homepage, video, `/demo`, privacy and terms on **Cloudflare Pages**; the dynamic part (sign-in, sessions, webhooks, ingest, per-repo dashboards) as FastAPI on **Vercel Hobby**; a separate **Neon free** database. No state in the process (sessions, caches, rate limits in Postgres), one connection per request through Neon's pooled endpoint, `web/` never imports the agent stack. | The owner wants $0 on their side. Fly has no free allowance for new orgs. Vercel Hobby is non-commercial only. See ADR 0014 for the alternatives (Fly, all-Vercel, Workers, Render). |
| D6 | Domain | **Decided 2026-12-06: free subdomains**, `*.pages.dev` (homepage) and `*.vercel.app` (app), picked when the projects are created. Both are config (`WEB_SITE_URL`, `WEB_APP_URL`). | A custom domain costs money every year; it's a config change later. |
| D7 | Privacy policy and terms | **The owner writes or approves them.** Ship clearly marked drafts that say what is stored (D3), how to delete it, and that there's no warranty. | Accounts need them. Don't present a draft as legal text. |
| D8 | Where the code lives | Same repo. A new package **`web/`** (routes, templates, static, auth, ingest), mounted by `app/main.py` or run as its own FastAPI app that reuses `app/`'s dashboard views. The `agentgate` package (PyPI) gains only the upload client. | Keeps `agentgate-ci` a gate library. `site/` is taken (gitignored static export). |

## 3. Design skills to use (load each with the Skill tool when its phase starts)

Design and UI:
- `ecc:frontend-design-direction`: set the design direction before any page (product-specific, not generic SaaS).
- `ecc:design-system`: tokens (colour, type, spacing, radius, shadows) shared by the homepage and the dashboard.
- `ecc:inherit-legacy-style`: keep the existing dashboard (`app/static/style.css`, light + dark) coherent with the new pages.
- `ecc:make-interfaces-feel-better`: polish pass on every page (spacing, hierarchy, states, micro-interactions).
- `ecc:motion-foundations` and `ecc:motion-patterns`: motion tokens, reduced-motion rules and entrance/scroll patterns. They're written for React; apply their principles (tokens, easing, reduced motion) with **GSAP** (below). No React, no build step.
- **GSAP 3 + ScrollTrigger** (owner's choice, 2026-12-06): the scroll and timeline motion. Vendor `gsap.min.js` and `ScrollTrigger.min.js` (3.15.x, about 115 KB together) into `web/static/vendor/` with a note on GSAP's "Standard no-charge" licence (free, including commercial use, but **not** an OSI/MIT licence, so it can't be relicensed with the repo). No CDN; the CSP stays `script-src 'self'`. Hidden start states are set by JavaScript only, so with JS off or `prefers-reduced-motion` every section shows its final state (`gsap.matchMedia`).
- `ecc:frontend-patterns`: page structure and component patterns for server-rendered pages.
- `ecc:dashboard-builder` and the `dataviz` skill: the per-repo dashboard, verdict history, trend sparklines, CI whiskers (read `dataviz` before drawing any chart).
- `ecc:ui-canvas`: annotate-and-approve review of the homepage and dashboard designs with the owner.
- `ecc:gan-design`: bounded generator/evaluator loop on the homepage, if the first version isn't strong enough.
- `ecc:brand-voice` and `ecc:brand-discovery`: copy that matches the video's voice (plain words, short sentences, honest numbers).
- The `claude-artifacts` MCP server: call `guide` with intent **design**, then the **design** topic, to publish a private homepage mockup for the owner to approve **before** building it.
- `ecc:remotion-video-creation`: only if the video, poster or a teaser clip needs changes (project at `~/Desktop/agentgate-video`).

Accessibility, SEO, QA:
- `ecc:frontend-a11y` and `ecc:accessibility` (agent `ecc:a11y-architect` for a WCAG 2.2 AA review).
- `ecc:seo` (agent `ecc:seo-specialist`): titles, meta, Open Graph/Twitter cards, sitemap, robots.
- `ecc:browser-qa`, `ecc:e2e-testing` (Playwright), the chrome-devtools MCP `lighthouse_audit` and `performance_*` tools, and the `run` skill to launch and screenshot the app.

Backend, security, review:
- `ecc:fastapi-patterns`, `ecc:api-design`, `ecc:postgres-patterns`, `ecc:database-migrations`, `ecc:deployment-patterns`, `ecc:docker-patterns`.
- `ecc:security-review` and agent `ecc:security-reviewer` (auth, sessions, CSRF, OIDC, tenant isolation). Agents `ecc:fastapi-reviewer` and `ecc:database-reviewer`.
- `ecc:tdd-workflow` and `ecc:python-testing`, then `code-review` before each PR.

- `ecc:taste` and `ecc:taste-application` (owner's choice): they target AI music videos, so only their principles apply: one direction decided first, one accent per section, darkness with a single light source, calm motion with one sharp beat at the verdict, colour-pop on monochrome (the regressed row is the only red). Not their fal.ai generation pipeline (paid, and the site uses real screenshots only).

Not used: `ecc:liquid-glass-design` (Apple-platform UI), `ecc:frontend-slides`.

## 4. Look and feel

Match the demo video so the site and video feel like one product:

- Dark first: background `#0a0c10`, panel `#12151c`, border `#252a35`, text `#e8eaf0`, muted `#9aa1b2`, faint `#5d6475`. Accents: blue `#6ea8fe` (brand, links), green `#4cc38a` (pass), amber `#e5b454` (warn), red `#f0616d` (block). Keep a light theme through `prefers-color-scheme`, reusing the existing dashboard's light palette.
- Type: Inter (400–800) and JetBrains Mono, **self-hosted** as woff2 in `web/static/vendor/` (both are OFL; include the licence files). The CSP has no font CDN.
- The shield-with-check logo from the video (`~/Desktop/agentgate-video/src/scenes.tsx`, `Intro`): make it `logo.svg` plus a favicon.
- Motion (GSAP): content rises and fades in on scroll; the hero check card plays PR #7 once (bars fill, the regressed metric counts to −0.19, BLOCKED pops with a red bloom, then the fix turns it PASSED; a Replay button restarts it); the steps' connecting line draws with scroll; the CI whiskers draw and only the regressed row turns red; the proof squares fill one by one; the terminal types the demo command. Nothing loops forever. Everything respects `prefers-reduced-motion`. Mockup: https://claude.ai/artifact/1v1Yvxe3oLFLF2UWkoiGGn (private).
- Real screenshots only (copy from `~/Desktop/agentgate-video/public/shots/`). No invented numbers: every figure comes from `RESULTS.md` or the README.

## 5. Pages

Public:
- **`/` homepage**, in this order:
  1. Nav: logo, How it works, Demo dashboard, Docs (README on GitHub), GitHub. Right side: **Sign in** (ghost button) and **Create free account** (primary).
  2. Hero: H1 "Stop shipping worse AI agents." Sub: "AgentGate tests every pull request that changes your agent, old version against new, several times each, and blocks the merge when quality, safety, cost or speed get worse." CTAs: "Create free account" and "Watch the 2-minute demo".
  3. **The demo video**, large and right under the hero: `<video controls preload="metadata" poster=… playsinline>` with an English captions track (§6). Don't autoplay with sound.
  4. How it works: three steps (same words as the video: same test for both versions, a fair comparison, one clear verdict).
  5. A real pull request: the PR #7 comment screenshot, blocked and then fixed.
  6. Proof: "0 of 10 false alarms", "5 of 5 planted breaks caught", "≈ $2 API cost per check, on your own key. AgentGate itself is free." Link to RESULTS.md.
  7. Try it in one minute: `uvx --from agentgate-ci agentgate demo` with a copy button (a tiny vanilla JS file; with JS off it's still selectable text).
  8. Set it up: the workflow YAML (with `permissions: id-token: write` and the upload input once phase 3 ships) with a copy button.
  9. What we store: "Scores, latency and cost per test case. Never your prompts or your agent's answers." Plus "You don't need an account: the PR comment works without one; the website adds history."
  10. FAQ: free? Which providers (OpenAI, Anthropic, Gemini)? Private repos? Delete my data?
  11. Footer: GitHub, Marketplace, PyPI, Privacy, Terms, MIT licence.
- **`/demo`**: the existing dashboard pages for AgentGate's own repo, read-only, no login (current Neon data).
- **`/signin`** and **`/signup`**: one card each with a "Continue with GitHub" button. Sign-up copy explains what the App can see (metadata only), what's stored (D3), and links Terms and Privacy.
- `/privacy`, `/terms` (drafts per D7), `404`, `500`.

Signed in (`/app/...`, all behind a session):
- **`/app`**: your repositories (from your App installations): latest verdict pill, last run, PR number. Empty state: "Install AgentGate on a repository" (link to the App's install page) and the setup snippet.
- **`/app/{owner}/{repo}`**: that repo's version history and trends, the existing `index.html` / `_history.html` views scoped to the repo.
- **`/app/{owner}/{repo}/runs/{run_id}`**: run detail, the existing `run.html`.
- **`/app/{owner}/{repo}/setup`**: the workflow file for this repo, with a checklist (App installed ✓, first result received ✓/✗).
- **`/app/settings`**: GitHub identity, sign out, **delete my account and all uploaded data** (confirmation step; hard delete).
- `POST /signout`.

API:
- `POST /api/v1/ingest`: OIDC-authenticated upload (D2), JSON body, size limit (e.g. 2 MB), idempotent on `(repository_id, decision_id)`.
- Keep the existing read API, but scoped: `/api/...` for the demo tenant; signed-in reads under `/app/...`.

## 6. The demo video on the homepage

- Source: `~/Desktop/agentgate-video/out/agentgate-demo-readme.mp4` (8.4 MB, 1920×1080, H.264 CRF 28, 2:09). The full-quality master is `agentgate-demo-voiceover.mp4` (34 MB). Copy the web one to `web/static/media/agentgate-demo.mp4` (or Git LFS / a release asset if the owner prefers not to commit 8 MB; ask).
- Poster: extract a frame of the title scene with ffmpeg (`-ss 2`), save as WebP and PNG.
- Captions: generate `agentgate-demo.en.vtt` from `~/Desktop/agentgate-video/src/data/vo-full.json` (words with times) and `src/data/timeline.json` (scene start frames, `voiceDelay`, fps 30). Cue start = (scene.from + voiceDelay) / 30 + word start. Break cues at sentence ends, ≤ 42 characters per line. Write a small script in `web/tools/` and commit its output.
- CSP: add `media-src 'self'` for the video and captions; keep everything else as strict as today.
- Social card: `og:image` from a 1200×630 frame of the proof scene; `og:video` optional.

## 7. Data model (new migration)

- `users(id, github_id unique, login, avatar_url, created_at, last_login_at)`. No email, no password.
- `sessions(id_hash, user_id, created_at, expires_at)`. Server-side, so sign-out and delete really end the session. The cookie holds an opaque random id; store only its hash.
- `installations(installation_id, account_login, account_type, created_at)` and `repos(repository_id, full_name, installation_id, private, created_at)`, filled from GitHub App webhooks (`installation`, `installation_repositories`; verify the webhook HMAC) and refreshed on login.
- Tenant data: either a `repository_id` column added to `agent_versions`, `datasets`, `eval_runs`, `case_results`, `gate_decisions` in a **separate hosted database/schema** (so the existing `PostgresReader` SQL works with one extra filter), or dedicated `ingested_*` tables. Prefer the first if it keeps the dashboard templates unchanged. Add Postgres **row-level security** keyed on `current_setting('app.repository_id')` as a second line of defence behind the application filter.
- A `RepoReader` implementing the `Reader` protocol from `agentgate/reads.py`, constructed per request with the allowed `repository_id`, so the existing dashboard routes and templates render tenant data unchanged.

## 8. Security checklist (test each item)

- OAuth: `state` (and PKCE) checked, exact redirect URI, App user token never sent to the browser, refresh handled.
- Session cookie: `HttpOnly; Secure; SameSite=Lax; Path=/`, rotated at login, 14-day expiry, server-side revocation.
- CSRF: a token on every state-changing form (`signout`, `delete account`); HTMX sends it in a header.
- OIDC ingest: verify signature (JWKS cached, refreshed on unknown `kid`), `iss == https://token.actions.githubusercontent.com`, `aud == <site URL>`, `exp`/`nbf`/`iat` with small leeway, and that `repository_id` is a registered repo. Reject everything else with 401/403 and no detail. Rate-limit per repository.
- Tenant isolation: integration tests where user A can't read repo B through **any** route (HTML, JSON, run ids guessed from another tenant, decision ids). The demo tenant is readable without login, and nothing else is.
- Webhooks: HMAC-SHA256 checked with a constant-time compare, replay-safe (delivery id).
- Headers: keep `app/headers.py`'s strict CSP, HSTS on the deployed host, `frame-ancestors 'none'`.
- Logs: no tokens, cookies or JWTs in logs.
- Delete account: removes the user, sessions, and (if they're the last user with access) the repo's uploaded data. Say exactly that on the page.
- Run `ecc:security-review` and the `ecc:security-reviewer` agent before phases 2, 3 and 5 merge.

## 9. Changes to the gate (small, backwards compatible)

- `agentgate ci-publish --upload-url URL`: after posting the PR comment, request an OIDC token (`ACTIONS_ID_TOKEN_REQUEST_URL` / `_TOKEN`, audience = the URL's origin) and POST the report and run bundle. **An upload failure must never fail the gate or change the verdict**: log a warning and add one line to the PR comment ("dashboard upload failed").
- `action/action.yml` and the Marketplace wrapper: an optional `dashboard-url` input (default empty = no upload). Document that `permissions: id-token: write` is needed. Release `agentgate-ci` 0.2.0 and the wrapper's v0.2.0 / move `v0` **only when the owner says so** (same trusted-publishing flow as 0.1.0, see `docs/marketplace.md`).
- Unit tests with a fake OIDC endpoint and a fake ingest server. The upload code runs no LLM.

## 10. Phases (one branch and PR each; ask before pushing)

**Phase 0: decisions and docs.** Owner answers D1–D8 → ADR + PRD + CLAUDE.md + TODO updates. Publish a private homepage mockup (claude-artifacts, design intent) and get the owner's OK on the look before phase 1.

**Phase 1: public site.** `web/` skeleton, design tokens, self-hosted fonts, logo/favicon, homepage with video, captions and poster, `/demo` (existing data), `/signin` and `/signup` (button disabled with "coming soon" until phase 2 if needed), privacy/terms drafts, 404/500, SEO meta, sitemap, OG image. Tests: every page renders and every internal link resolves (the same check as `app/export_site.py`), the video and captions are served, the CSP allows them. Lighthouse (desktop and mobile): Performance ≥ 90, Accessibility ≥ 95, Best Practices ≥ 95, SEO ≥ 95. Optional: static-export to Cloudflare Pages so the homepage is live before the server exists.

**Phase 2: accounts.** Owner creates the GitHub App (browser; the session can walk them through it in Firefox: name, homepage and callback URLs, permissions "Metadata: read", webhook URL and secret, user authorization). The private key and secrets go in `.env` and the Vercel project's environment variables, never in chat. Then: OAuth flow, `users` and `sessions`, `/app` empty state, `/app/settings`, sign out, delete account. Tests with a fake GitHub.

**Phase 3: repos and ingest.** Webhooks → installations/repos, `POST /api/v1/ingest` with OIDC, upload client in `ci-publish`, action input, docs. Integration test: fake OIDC token → ingest → rows stored under the right repository.

**Phase 4: per-repo dashboards.** `RepoReader`, `/app/{owner}/{repo}` and run pages reusing the dashboard templates, setup page with a live checklist, RLS, isolation tests, `dataviz` pass on trends. *Done 2026-12-06 on `feat/website-phase4`:* the reads are `DashboardStore` in `web/store.py` (not `RepoReader`, which is the gate's), the templates are the website's own (`web/` can't import `app/`'s views), and isolation is a join every dashboard query shares (`_VISIBLE`, on `session_repos`) instead of Postgres RLS: the website connects as the table owner, which RLS doesn't bind without `FORCE`, and ingest and webhooks write the same tables. Isolation tests try every `/app` route as another user, with the fakes and on Postgres. Trend charts follow the `dataviz` skill (verdict strip and per-metric small multiples, colours run through its validator).

**Phase 5: hardening and launch.** Security review, rate limits (in Postgres, per D5; they must cover `/auth/github/start` and `/auth/github/callback`: since the phase 2 review the state is signed and expires on the server, but a client that fetches a fresh state each time can still make the app call GitHub's token endpoint once per attempt; and `/api/v1/ingest` and `/api/v1/github/webhook`, where anyone can mint a valid token for a repository of their own, so the phase 3 review asked for an edge or IP limit in front of the per-repository ones; since phase 4 a refused upload (over 2 MB, or not the format) also writes the repository's last attempt for the setup checklist, one more reason for that limit, and each sign-in lists the user's repositories from GitHub, bounded to 100 installations, 1,000 repositories and 5 s), e2e (Playwright: homepage → video plays → sign-in redirects to a fake GitHub → `/app` → repo → run), a11y review, Lighthouse, deploy: the app to Vercel Hobby and the static site to Cloudflare Pages (owner creates both projects and sets the secrets; no card), the README's top links pointing to the website, Marketplace README "Where to see your results".

*Phase 5 done (code, 2026-12-06), with these choices:*
- **Rate limits:** fixed windows in Postgres (`rate_limits`), keyed by a keyed hash of the client address (`x-forwarded-for`, which Vercel overwrites; IPv6 by /64) or of the repository id.
  - Sign-in: 20 per 10 min per address, counted only for callbacks that pass the state checks, i.e. those that would call GitHub. `/auth/github/start` isn't counted because it does no work, so a counter there would cost more than it saves. The callback limit is what bounds a start → callback loop.
  - Uploads: 120 attempts an hour per address and per repository, after the token check. Junk tokens never reach the database.
  - Webhooks: no counter. Unsigned deliveries are refused before any database work, so a counter would only add a write per request.
- **The app's own address:** it sends the public pages to the site (308), disallows crawling, and sends HSTS over https.
- **Vercel deploy:** from a generated folder (`web/tools/vercel.py`, `make web-vercel`), not the repository root. The root `pyproject.toml` would install the agent stack, and its `app/` package would confuse Vercel's entrypoint lookup.
- **E2E:** Playwright with the system's Chrome, which plays the H.264 mp4, in its own dependency group. The fake GitHub authorize page is served by the test's own server, and Chrome resolves no other host.
- **Lighthouse:** found two issues, both fixed. Verdict links had an `aria-label` that didn't contain their visible text (WCAG 2.5.3). A "Blocked" pill on a highlighted row fell to 4.28:1 contrast; pills are now opaque.

## 11. Owner-only steps (the session prepares, the owner does)

- Approve D1–D8, the ADR, and the homepage mockup.
- Create the GitHub App, then put its private key, client secret and webhook secret into `.env` and the Vercel project's environment variables themselves.
- Create the Vercel (Hobby) and Cloudflare Pages projects and a Neon free database for the hosted site. All free, no card, free subdomains.
- Write or approve the privacy policy and terms.
- Say when to push, open PRs, merge, release `agentgate-ci` 0.2.0, and move the action's `v0` tag.

## 12. Done when

- A visitor lands on `/`, watches the video with captions, and understands the product without scrolling past the proof section.
- A new user signs up with GitHub, installs the App on one repo, adds the workflow with `dashboard-url`, opens a PR that changes their agent, and sees that PR's verdict on `/app/{owner}/{repo}` within a minute of the gate finishing, while the PR comment and check behave exactly as before.
- Another user can't see that repo through any URL. The isolation tests prove it.
- `make lint`, `make test` and `make test-integration` pass; e2e and Lighthouse targets met; no OpenAI calls anywhere.
- README, `docs/deploy.md`, the Marketplace README, the PRD and CLAUDE.md describe the website as it is.
