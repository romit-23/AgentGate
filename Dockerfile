FROM python:3.12-slim

# Pinned for reproducible builds; bump deliberately.
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 10001 appuser \
    && mkdir /srv/app-root \
    && chown appuser /srv/app-root
WORKDIR /srv/app-root
USER appuser

# Dependencies first for layer caching.
COPY --chown=appuser pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY --chown=appuser agentgate ./agentgate
COPY --chown=appuser agents ./agents
COPY --chown=appuser app ./app
COPY --chown=appuser migrations ./migrations
RUN uv sync --frozen --no-dev

EXPOSE 8000
CMD ["uv", "run", "--no-sync", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
