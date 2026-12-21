# Deploying the public dashboard

The public deployment is the dashboard and the read API, nothing else: one Fly.io machine reading the CI Neon database through a read-only role. Decisions D1–D4 in the M8 plan; ADR 0013.

| | Public (Fly) | Local / docker compose |
|---|---|---|
| Mode | `AGENTGATE_SERVE_AGENT=false` (dashboard-only) | full (default) |
| Pages, `/api/versions`, `/api/runs/{id}`, `/api/decisions/{id}` | yes | yes |
| `/v1/chat` | 503 | API key |
| `POST /api/runs` | 503, even with a key set | admin key |
| LLM keys on the machine | none | from `.env` |
| Database role | `agentgate_dashboard`: SELECT on 5 tables, read-only | owner |
| Migrations at start-up | no | yes |
| Health check | `/livez` (no DB query, so Neon can suspend) | `/health` (DB) |

Cost: about $4/month for one always-on `shared-cpu-1x` 512 MB machine (D4; check Fly's calculator), Neon free plan. Nothing in the public mode can spend on an LLM.

## The image

`Dockerfile` has two stages: uv builds the venv, the runtime stage gets the venv, the code, `migrations/`, `agentgate.yaml` and `evals/datasets/`. It runs as uid 10001, the code is owned by root, the base images are pinned by digest, and CI's `image-scan` job (grype) fails on a fixable critical CVE. The commit is baked in with `--build-arg GIT_SHA=…` (there is no `.git` in the image); `make up` does this only when the working tree is clean, and `POST /api/runs` refuses to start a run it can't trace to a commit.

Both modes, locally:

```bash
make up                                   # full mode, the compose stack
docker build -t agentgate:local .
docker run --rm --network host -e AGENTGATE_SERVE_AGENT=false \
  -e DATABASE_URL=postgresql://agentgate:agentgate@127.0.0.1:5433/agentgate \
  agentgate:local uvicorn app.main:app --host 127.0.0.1 --port 8011
curl -s localhost:8011/livez              # {"status":"ok"}
```

## One-time setup (owner)

None of this has been done. Each step needs your accounts.

1. **Read-only role on the CI Neon database.** Use the owner's *direct* (non-pooled) connection string, as for anything that changes the schema or roles:
   ```bash
   psql "$OWNER_URL" -f deploy/readonly-role.sql
   psql "$OWNER_URL" -c '\password agentgate_dashboard'   # prompts; stays out of shell history
   ```
   The role can SELECT `agent_versions`, `datasets`, `eval_runs`, `case_results` and `gate_decisions`, and nothing else (not the KB, the checkpoints or the mock outbox). Its sessions default to read-only with a 10 s statement timeout. `tests/integration/test_dashboard_only.py` runs this same file. The dashboard's pool keeps no idle connection, so Neon can still suspend between visits; the first page after a suspend waits for the compute to start.
2. **Fly.** Create an account with billing, install `flyctl`, then `fly apps create <name>` and put the name in `fly.toml` (`agentgate-dashboard` there is a placeholder; app names are global). Set `primary_region` to the region nearest the Neon database.
3. **The secret on Fly**, typed into the terminal, never into chat or a file:
   ```bash
   fly secrets import -a <name>     # then type DATABASE_URL=<the agentgate_dashboard URL>, Enter, Ctrl-D
   ```
   Use the URL with `sslmode=require`. The pooled Neon URL is fine for this role: it never migrates.
4. **GitHub.** Create the environment `production` (Settings → Environments) with yourself as a required reviewer and a deployment tag rule `v*`. Create a deploy token (`fly tokens create deploy -a <name>`) and add it to that environment as the secret `FLY_API_TOKEN`. Then turn the deploy on: add the repository variable `FLY_DEPLOY` with the value `true` (Settings → Secrets and variables → Actions → Variables). Without it, `deploy.yml` skips on every tag, so package releases (`release.yml`, same `v*` tags) work before Fly is set up.
5. Optionally set `LANGFUSE_PROJECT_ID` in `fly.toml`'s `[env]` (not a secret) so failing cases link to their traces; Langfuse asks for a login.

## Deploying

Push a tag on main: `git tag v0.1.0 && git push origin v0.1.0`. `.github/workflows/deploy.yml` checks that the tag's commit is on main, waits for your approval in the `production` environment, installs a pinned flyctl (checksum verified), and runs `flyctl deploy --remote-only --build-arg GIT_SHA=<commit>`.

After the first deploy:
- `curl https://<name>.fly.dev/livez` → 200; `/` shows the version history; `/v1/chat` → 503.
- **Check that Fly overwrites `Fly-Client-IP`.** `AGENTGATE_TRUST_FLY_CLIENT_IP=true` keys rate limits on that header, which is only safe if the proxy replaces a client-sent value. Send 6 requests within a minute, each with a different forged header:
  ```bash
  for i in 1 2 3 4 5 6; do curl -s -o /dev/null -w '%{http_code}\n' -X POST \
    -H "Fly-Client-IP: 10.9.9.$i" -H 'Content-Type: application/json' -d '{}' \
    https://<name>.fly.dev/api/runs; done
  ```
  Expected: five 503s, then 429 (the admin limit is 5 a minute, counted before anything else). Six 503s mean the forged header was used: set `AGENTGATE_TRUST_FLY_CLIENT_IP` to `false` and redeploy.

## Free alternative: a static snapshot

**Live:** https://agentgate-dashboard.pages.dev (Cloudflare Pages project `agentgate-dashboard`, deployed 2026-12-05 by direct upload from the local database). To update it, re-export and upload a new deployment (Workers & Pages → `agentgate-dashboard` → Create deployment).

While no new gate runs are being made, the stored results don't change, so the dashboard can be served as plain files at no cost: Cloudflare Pages, GitHub Pages, or any static host. `app/export_site.py` fetches every page from the dashboard's own routes in-process (same templates, same reads, same intervals), follows every link from the version history, and rewrites the links to relative file paths. A link with no static equivalent, or a page that fails to render, stops the export, so the output has no broken internal links.

```bash
DATABASE_URL=<the agentgate_dashboard URL> make site     # writes site/ (gitignored)
```

Run it against the database whose results should be public (the CI Neon database, through the read-only role above). It only reads. With no `DATABASE_URL` it reads the local compose database, which also holds the A/A and planted-regression runs.

**Cloudflare Pages** (free plan, direct upload, no build step):
```bash
npx wrangler pages deploy site --project-name agentgate-dashboard
```
or drag the `site/` folder into a new Pages project in the Cloudflare dashboard. `site/_headers` gives every file the same security headers as the live app (strict CSP, no framing).

**GitHub Pages:** the site is served under `/<repo>/`, so build with `make site BASE_PATH=/AgentGate/` (only the 404 page needs it) and publish `site/` from a `gh-pages` branch or a Pages workflow. GitHub Pages ignores `_headers`.

**How it differs from the live app:** the version history is split into files of 20 (`versions/2.html`, ...) with plain links instead of HTMX paging. The read API becomes files (`api/versions.json`, `api/runs/<id>.json`, `api/decisions/<id>.json`), and the nav's API link points at `api/versions.json` because there's no Swagger UI. Pages have no Langfuse trace links. Every page says it's a snapshot, with the export date and commit. Re-export and re-upload after new gate runs.

## The public website (static, Cloudflare Pages)

**Live:** https://agentgate-ci.pages.dev (Cloudflare Pages project `agentgate-ci`, first deployed 2026-12-06 by direct upload; "Demo dashboard" points at https://agentgate-dashboard.pages.dev). The owner approved the privacy and terms pages on 2026-12-06.

The homepage, `/signin`, `/signup` (disabled until accounts ship), `/privacy` and `/terms` (approved by the owner 2026-12-06), from `web/` ([ADR 0014](decisions/0014-hosted-website.md)). Free: Cloudflare Pages, direct upload, a `*.pages.dev` subdomain, no card.

```bash
make web                                              # local, http://localhost:8001, live templates
DATABASE_URL=<read-only URL> make site BASE_PATH=/demo   # dashboard snapshot for /demo/ (optional)
WEB_SITE_URL=https://<project>.pages.dev make web-site DEMO=site   # writes web-site/ (gitignored)
npx wrangler pages deploy web-site --project-name <project>
```

- `WEB_SITE_URL` must be the public https address: it goes into canonical URLs, the sitemap and the social-card image. The export refuses localhost.
- "Demo dashboard" points at `WEB_DEMO_URL`. The default, `/demo/`, needs `DEMO=<snapshot dir>`, exported with `BASE_PATH=/demo` (its 404 page uses absolute links). Without a snapshot, set `WEB_DEMO_URL=https://agentgate-dashboard.pages.dev/`.
- Every internal link and `#anchor` in the output must resolve, or the export stops.
- `web-site/_headers` sets the security headers and the CSP (self-hosted fonts, video and captions; no inline code, no CDN) on every file, and a one-day cache on fonts, vendored scripts and the video. Pages serves `signin.html` at `/signin` and `404.html` for unknown paths.
- The demo video is served twice: `static/media/hls/` (HLS segments, made by `make web-hls` without re-encoding) for Safari, and the mp4 for other browsers. Pages doesn't answer byte-range requests, and Safari won't play an mp4 without them.
- The whole site (~18 MB) is over the browser upload tool's 10 MB, so deploy with `npx wrangler pages deploy web-site --project-name agentgate-ci`.
- The site has no server code and no secrets. The video (8.4 MB) is served from Pages, which has no bandwidth charge.
- Captions: `make web-captions` rewrites `web/static/media/agentgate-demo.en.vtt` from the voiceover timings in `web/tools/data/` (a unit test checks the committed file matches).

Checked 2026-12-06, locally: Lighthouse Accessibility, Best Practices and SEO 100 on the homepage (desktop and mobile) and `/privacy`. `/signin` and `/signup` score SEO 69 only because they are `noindex` on purpose. Performance from a trace at 390 px with 4× CPU and slow 4G: LCP 1.4 s, CLS 0.

## Website accounts (phase 2, local)

GitHub sign-in, sessions, `/app` and `/app/settings` (`web/accounts.py`). They stay off, and the sign-in pages say "coming soon", until `WEB_APP_URL`, `WEB_DATABASE_URL`, `GITHUB_APP_CLIENT_ID` and `GITHUB_APP_CLIENT_SECRET` are all set. Hosting the app on Vercel is phase 5.

**1. The GitHub App (owner, once).** Created 2026-12-06: **AgentGate CI** (https://github.com/apps/agentgate-ci, owned by @romit-23; "AgentGate" is reserved for the @agentgate account). To make another: GitHub → Settings → Developer settings → GitHub Apps → New GitHub App:
- A free name; the homepage is the site's address.
- Callback URL `http://localhost:8001/auth/github/callback`. Add the Vercel one later; a GitHub App takes several.
- Leave "Expire user authorization tokens" on; leave "Request user authorization (OAuth) during installation" off.
- Webhook: untick "Active" for now (phase 3 turns it on).
- Permissions: only the mandatory **Metadata: read**.
- Installable on any account.
- GitHub may ask for a private key before the App can be installed. The website doesn't use it (webhooks need only the webhook secret, phase 3); if you generate one, keep the `.pem` out of the repo and chat.
- Then Credentials → Client secrets → **New secret** (GitHub shows it once) and put it, with the Client ID and the App's URL name, in `.env`: `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET`, `GITHUB_APP_SLUG`. Never in the repo or chat.

**2. The database.** The website has its own (Neon free in production). Locally, on the compose Postgres:
```bash
docker compose exec db createdb -U agentgate agentgate_web
WEB_DATABASE_URL=postgresql://agentgate:agentgate@127.0.0.1:5433/agentgate_web make web-migrate
```

**3. Run it.** With `WEB_APP_URL=http://localhost:8001` and `WEB_DATABASE_URL` in `.env`, `make web`, then open http://localhost:8001/signin.

How it works:
- `state` and PKCE (S256) guard the sign-in.
- The GitHub token is used once to read the id, login and avatar, then revoked. Nothing stores a GitHub token.
- The session is a random token in an `__Host-` cookie (HttpOnly, Secure, SameSite=Lax, 14 days). Only its SHA-256 is stored, so sign-out and delete end it on the server.
- Every POST checks a per-session CSRF token. It also checks `Origin` when the browser sends a real one: because of `Referrer-Policy: no-referrer`, browsers send `Origin: null` with our own forms.

Rate limits and HSTS: see [Deploying the app (phase 5)](#deploying-the-app-to-vercel-phase-5).

## Repositories and uploads (phase 3)

Two routes, each on only once it's configured:

- `POST /api/v1/github/webhook` (needs `GITHUB_APP_WEBHOOK_SECRET` and `WEB_DATABASE_URL`). GitHub tells the website where the App is installed: `installation` (created, deleted, suspend, unsuspend) and `installation_repositories` (added, removed) fill `installations` and `repos` (`web/sql/0002_repos_and_results.sql`). Every delivery's `X-Hub-Signature-256` is checked before anything is parsed, and each delivery id is applied once. Uninstalling the App, or removing a repository from it, deletes that repository's uploaded results, and a deleted installation is remembered so a late or redelivered `created` can't bring it back.
- `POST /api/v1/ingest` (needs `WEB_APP_URL` and `WEB_DATABASE_URL`). The action uploads each gate decision with a GitHub Actions OIDC token (audience = `WEB_APP_URL`), verified against GitHub's published keys. Accepted only from `pull_request` / `pull_request_target` runs of a repository with the App installed and not suspended; checked before the body is read. Limits (`UploadLimits` in `web/store.py`), enforced in one locked transaction per repository: 60 uploads an hour, 200 a day, the newest 200 results kept, 2 MB and 5,000 case-runs per run per upload, and no new uploads once `gate_results` reaches 300 MB (Neon free has 0.5 GB). Stored once per decision. The run link is built from the token's repository and run id, never taken from the upload. The format is `agentgate.upload/v1` (`web/upload.py`): the report and the per-case scores, latency and cost. Anything else in an upload, prompts or answers included, is dropped before it's stored.

**Owner steps, once the app has a public address (phase 5, Vercel):**
1. Generate a webhook secret locally (`python -c "import secrets; print(secrets.token_hex(32))"`), put it in the Vercel project's environment as `GITHUB_APP_WEBHOOK_SECRET`, and paste the same value in the App's settings → Webhook → Secret. Never in the repo or chat.
2. In the App's settings: tick Webhook "Active" and set the URL to `https://<app>/api/v1/github/webhook`. GitHub sends installation events to every App with an active webhook; the website ignores the rest.
3. Check: Advanced → Recent Deliveries shows the ping answered `200 {"status":"pong"}`. Install the App on a repository; its row appears in `repos`.

GitHub can't reach `localhost`, so until then the routes are tested with signed fake deliveries and fake OIDC tokens (`tests/unit/test_web_repos.py`, `tests/integration/test_web_repos.py`).

**Users** (from agentgate-ci 0.2.0): install the App on the repository, then in the workflow add `permissions: id-token: write` and the action input `dashboard-url: https://<app>`. A failed upload adds one line to the PR comment and never changes the verdict.

## Per-repository dashboards (phase 4)

Mounted with the accounts (`web/dashboards.py`): `/app` lists the signed-in user's repositories, `/app/{owner}/{repo}` shows each decision with trend charts, `/app/{owner}/{repo}/decisions/{id}` renders one stored report, and `/app/setup` is a checklist that updates itself (App installed, the workflow sends results, first result stored).

Who sees what: at sign-in, before the GitHub token is revoked, the callback asks GitHub which repositories the user can access through the App (`GET /user/installations`, then each installation's repositories; at most 100 installations, 1,000 repositories and 5 seconds, after which it keeps what it read) and stores the ids with the session (`session_repos`, `web/sql/0004_dashboard_access.sql`) for 24 hours. Every dashboard query joins that list on both the repository and its installation, so uninstalling the App or moving a repository hides it at once; after 24 hours the user signs in again. A repository someone can't see answers the same 404 as one that doesn't exist. Nothing new to configure, and the App still asks only for Metadata: read.

**Owner step (optional, with the Vercel deploy):** in the App's settings → Post installation, set the Setup URL to `https://<app>/app/setup` and tick "Redirect on update", so users land on the checklist after installing. Leave "Request user authorization (OAuth) during installation" off: the sign-in needs its own `state`.

To check with real GitHub once deployed: an organization member whose access comes only from the org's base permission should see the org's repositories (GitHub documents the listing as "repositories the user has explicit permission to access"; the fakes can't settle this).

## Deploying the app to Vercel (phase 5)

**Live (2026-12-06):** https://agentgate-ci.vercel.app (Vercel team `agentgate1`, project `agentgate-ci`, deployed with `make web-vercel` from `feat/website-phase5`, whose content is on main since PR #38). The database is the Neon project `agentgate-website` (Postgres 16, AWS us-east-1, database `agentgate_web`); its pooled URL is `WEB_PROD_DATABASE_URL` in `.env`. The App's callback, webhook (Active; GitHub's ping answered 200) and Setup URL point there. The App is installed on `romit-23/AgentGate`. Checked live:
- sign-in, `/app`, the repository page and `/app/setup`;
- the installation webhook reached `repos`;
- the sign-in counter is keyed on the real client address.

The Pages site was re-exported with `WEB_APP_URL` set and deployed the same day (step 5), so `/signin` and `/signup` now start the real sign-in. Privacy and terms were approved on 2026-12-06.

**Released (2026-12-06):** `agentgate-ci` 0.2.0 on PyPI (tag `v0.2.0`, `release.yml`) and the Marketplace wrapper v0.2.0 (`v0` moved), so the action's `dashboard-url` input is available to users.

Still to do:
- the org base-permission check. It needs an organization with the App installed and a second account whose access comes only from the base permission. The owner's account belongs to no organization, so it hasn't been run. Plan: [docs/plans/2026-12-06-org-base-permission-check.md](plans/2026-12-06-org-base-permission-check.md).

The dynamic part of the website (sign-in, `/app`, webhooks, uploads) runs as one FastAPI function on **Vercel Hobby** ($0, no card, non-commercial use), with its own **Neon free** database. The static site stays on Cloudflare Pages. Every step below is the owner's; secrets go in `.env` and the Vercel project's environment only, never the repo or chat.

**1. The database (Neon, once).** Create a free Neon project (no card) and copy its **pooled** connection string (the host has `-pooler`; the app turns prepared statements off for it). Create the tables from your machine:
```bash
WEB_DATABASE_URL="$WEB_PROD_DATABASE_URL" make web-migrate     # the pooled Neon URL; applies web/sql/0001-0005
```

**2. The folder Vercel deploys.**
```bash
make web-vercel          # writes web-vercel/ (gitignored)
cd web-vercel
npx vercel link          # once: create the project (Hobby); pick FastAPI if it asks for a preset
npx vercel deploy --prod
```
`web-vercel/` holds only `web/` (without the demo video), the security-headers module, an `index.py` entry point and a `pyproject.toml` with the website's dependencies pinned to `uv.lock` (Python 3.12, `[tool.vercel] entrypoint = "index:app"`). It doesn't install the agent stack. A rebuild keeps `.vercel/` (the project link) and refuses to empty a folder it didn't make. `make test` checks the folder imports with the agent stack blocked.

**3. The Vercel project's environment** (Settings → Environment Variables, Production), then deploy again:

| Variable | Value |
|---|---|
| `WEB_SITE_URL` | `https://agentgate-ci.pages.dev` |
| `WEB_APP_URL` | the deployment's address, e.g. `https://<project>.vercel.app` |
| `WEB_DATABASE_URL` | the pooled Neon URL (secret) |
| `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_SLUG` | from the App's settings |
| `GITHUB_APP_CLIENT_SECRET`, `GITHUB_APP_WEBHOOK_SECRET` | secrets (phase 2 and 3 steps above) |

`WEB_CLIENT_IP_HEADER` is set to `x-forwarded-for` by `index.py`: Vercel sets that header from the connection and overwrites what a client sends, so the rate limits can trust it. Don't set it on a host that doesn't overwrite it.

**4. The GitHub App's settings:** add the callback `https://<app>/auth/github/callback` (keep the localhost one for development), turn the webhook on at `https://<app>/api/v1/github/webhook` (phase 3 steps), and optionally the Setup URL `https://<app>/app/setup` (phase 4).

**5. The static site, with sign-in on.** Re-export it with the same `.env` plus `WEB_APP_URL`, so `/signin` and `/signup` link to the app instead of saying "coming soon", and deploy it as before:
```bash
WEB_SITE_URL=https://agentgate-ci.pages.dev WEB_APP_URL=https://<app> \
  WEB_DEMO_URL=https://agentgate-dashboard.pages.dev/ make web-site
npx wrangler pages deploy web-site --project-name agentgate-ci --branch main
```
`WEB_DEMO_URL` points "Demo dashboard" at the separately hosted snapshot. To host it under `/demo/` instead, export a snapshot with `BASE_PATH=/demo` and pass `DEMO=<that folder>`.

**6. Check:** sign in from the site; `/app` lists the repositories where the App is installed; the App's Recent Deliveries show `200`; then a PR in a repository whose workflow has `dashboard-url` shows up on `/app/setup` (needs the 0.2.0 action, `docs/marketplace.md`). Then the one check the fakes can't make: an organization member whose access comes only from the org's base permission sees the org's repositories.

What the app does on its own address:
- The public pages (`/`, `/signin`, `/signup`, `/privacy`, `/terms`, the sitemap) answer `308` to the same path on `WEB_SITE_URL`, and `robots.txt` disallows everything: the app's pages are signed-in or `noindex`.
- `Strict-Transport-Security: max-age=63072000` on every response when the app is served over https (no `includeSubDomains`: the host's other subdomains aren't ours).
- Rate limits (`web/limits.py`, counters in Postgres, `web/sql/0005_rate_limits.sql`):
  - **Sign-in:** 20 callbacks per 10 minutes per client address, counted only after the `state` checks pass, so only callbacks that would call GitHub count. `/auth/github/start` does no work, so it isn't counted.
  - **Uploads:** 120 attempts an hour per client address and per repository, counted after the OIDC token is verified. The per-repository storage limits come on top.
  - **Webhooks:** not counted. A delivery without GitHub's signature is refused before any database work.
  - **How addresses are kept:** as 16-byte keyed hashes (the key is derived from the database URL), with IPv6 grouped by /64. Rows are deleted after a day.
  - A limited request gets `429` with `Retry-After`.

Checked 2026-12-06, locally with the fakes (Lighthouse in Chrome DevTools): Accessibility and Best Practices 100 on `/app`, a repository page, a decision page, `/app/setup` and `/app/settings`, in dark and light, desktop and mobile. SEO stays below 100 there only because the signed-in pages are `noindex` on purpose. `make test-e2e` (Playwright with the system's Chrome; `uv run --group e2e`) runs homepage → video → sign-in through a fake GitHub → `/app` → repository → decision → sign out, with every other host unresolvable and any console error, CSP violations included, failing the test.

## Rollback

```bash
fly releases -a <name> --image            # the image of each release
fly deploy -a <name> --image <previous image>
```

The database is never written by this deployment, so a rollback is only the image.

The website's app on Vercel: promote an earlier deployment (Deployments → ⋯ → Promote to Production, or `npx vercel rollback`). Migrations only add tables and columns, so an older app runs on the newer schema.

## Limits

- The public pages and read API have no rate limit of their own; Fly's concurrency limit (`hard_limit = 100`) is the only cap. They are cheap, paged queries.
- One machine, in-process rate-limit counters (docs/TODO.md).
- Trace links need a Langfuse login; the public can't open them.
