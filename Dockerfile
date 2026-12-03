# Two stages: uv builds the virtualenv, the runtime image gets only the venv and the code.
# Base images are pinned by digest (multi-arch index); bump them deliberately, then rerun the
# image scan in CI. python:3.12-slim as of 2026-11-24, uv 0.13.9.
ARG PYTHON_IMAGE=python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /srv/app-root
# Dependencies first for layer caching.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY agentgate ./agentgate
COPY agents ./agents
COPY app ./app
RUN uv sync --frozen --no-dev

FROM ${PYTHON_IMAGE} AS runtime
# The commit the image was built from. With no .git in the image, run provenance uses it
# (agentgate/provenance.py); POST /api/runs refuses to start a run without it.
ARG GIT_SHA=""
ENV AGENTGATE_GIT_SHA=${GIT_SHA} \
    PATH=/srv/app-root/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1
RUN useradd --create-home --uid 10001 appuser
WORKDIR /srv/app-root
# Same path as the build stage: the venv's scripts and the editable install point here.
# Owned by root, so the app user can't modify its own code.
COPY --from=build /srv/app-root /srv/app-root
COPY migrations ./migrations
COPY agentgate.yaml ./
COPY evals/datasets ./evals/datasets
USER appuser

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
