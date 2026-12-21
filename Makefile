# Local tools talk to the compose DB on host port 5433 (see docker-compose.yml).
.PHONY: install test test-integration test-live lint fmt up down migrate ingest eval eval-security validate-datasets gate judge-label judge-validate load coverage site web web-site web-captions web-hls web-migrate web-vercel web-cards test-e2e

install:
	uv sync

test:
	uv run pytest

test-integration:
	uv run pytest -m integration

# The website in a real browser (Playwright + the system's Google Chrome; tests/e2e).
test-e2e:
	uv run --group e2e pytest -m e2e tests/e2e

test-live:
	uv run pytest -m live --run-live

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy agentgate agents app web tests

fmt:
	uv run ruff check --fix .
	uv run ruff format .

# A dirty tree gets no GIT_SHA: its runs couldn't be traced to a commit (POST /api/runs refuses).
up:
	GIT_SHA=$$(test -z "$$(git status --porcelain)" && git rev-parse HEAD) docker compose up -d --build --wait

down:
	docker compose down

migrate:
	uv run python -m agents.research_assistant.db

ingest:
	uv run python -m agents.research_assistant.kb.ingest

eval:
	uv run agentgate run --version HEAD

eval-security:
	uv run agentgate run --version HEAD --suite security

validate-datasets:
	uv run python -m evals.validate_golden
	uv run python -m evals.validate_security

gate:
	uv run agentgate run --baseline main --candidate .

judge-label:
	uv run agentgate judge-label

judge-validate:
	uv run agentgate judge-validate

# Needs the API running with RATE_LIMIT_PER_MINUTE=600. Costs ~$0.25: it asks first.
load:
	uv run agentgate load --sessions 50 --concurrency 25

# Static snapshot of the dashboard for a free static host (docs/deploy.md). Reads DATABASE_URL only.
site:
	uv run python -m app.export_site --out site --base-path "$(or $(BASE_PATH),/)"

# The public website (ADR 0014), served locally with live templates.
web:
	uv run uvicorn web.app:app --port 8001 --reload

# The website as static files for Cloudflare Pages (docs/deploy.md). Needs WEB_SITE_URL; with
# DEMO=site (a dashboard snapshot made with `make site BASE_PATH=/demo`) it serves it at /demo/.
web-site:
	uv run python -m web.export --out web-site $(if $(DEMO),--demo $(DEMO))

# The folder Vercel deploys the website's app from (docs/deploy.md): web/ without the video, the
# headers module, pinned dependencies and an entry point. Then: cd web-vercel && npx vercel deploy
web-vercel:
	uv run python -m web.tools.vercel --out web-vercel

# The social card and the video poster, in the site's design (Playwright + system Chrome).
web-cards:
	uv run --group e2e python -m web.tools.cards

# The demo video as HLS segments (no re-encode), for Safari: Cloudflare Pages has no range requests.
web-hls:
	rm -rf web/static/media/hls && mkdir -p web/static/media/hls
	ffmpeg -v error -i web/static/media/agentgate-demo.mp4 -c copy -f hls -hls_time 8 \
		-hls_playlist_type vod -hls_segment_filename 'web/static/media/hls/seg-%03d.ts' \
		web/static/media/hls/agentgate-demo.m3u8

# Create the website's tables (users, sessions) in WEB_DATABASE_URL.
web-migrate:
	uv run python -m web.migrate

# Rewrite the demo video's captions from its voiceover timings.
web-captions:
	uv run python -m web.tools.captions

coverage:
	uv run pytest --cov=agentgate/stats --cov=agentgate/gate --cov=agentgate/scorers --cov-report=term-missing
