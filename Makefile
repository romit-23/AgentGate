# Local tools talk to the compose DB on host port 5433 (see docker-compose.yml).
.PHONY: install test test-integration test-live lint fmt up down migrate ingest eval eval-security validate-datasets gate judge-label judge-validate load coverage site

install:
	uv sync

test:
	uv run pytest

test-integration:
	uv run pytest -m integration

test-live:
	uv run pytest -m live --run-live

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy agentgate agents app tests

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

coverage:
	uv run pytest --cov=agentgate/stats --cov=agentgate/gate --cov=agentgate/scorers --cov-report=term-missing
