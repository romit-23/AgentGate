# Local tools talk to the compose DB on host port 5433 (see docker-compose.yml).
.PHONY: install test test-integration test-live lint fmt up down migrate ingest eval gate coverage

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

up:
	docker compose up -d --build --wait

down:
	docker compose down

migrate:
	uv run python -m agents.research_assistant.db

ingest:
	uv run python -m agents.research_assistant.kb.ingest

eval:
	uv run agentgate run --version HEAD

gate:
	uv run agentgate run --baseline main --candidate .

coverage:
	uv run pytest --cov=agentgate/stats --cov=agentgate/gate --cov=agentgate/scorers --cov-report=term-missing
