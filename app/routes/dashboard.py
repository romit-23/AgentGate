"""Public dashboard (PRD 7.10): version history with trends, and a page per run. Read-only.

Server-rendered with Jinja2 (autoescape on: refs, reasons and model names are user-controlled
text) and HTMX for paging. Pages leave the OpenAPI schema: they are HTML, not API.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import Any

import psycopg
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from agentgate.config import StatsSection
from agentgate.reads import DecisionDetail, Reader, RunDetail
from agentgate.reporters.markdown import COLUMNS, security_lines, table_rows
from agentgate.stats.run_intervals import run_intervals
from app import views
from app.routes.api import get_success_threshold
from app.settings import AppSettings

logger = logging.getLogger(__name__)
router = APIRouter(include_in_schema=False)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
PAGE_SIZE = 20
TREND_METRICS = {
    "golden": [
        "answer_correctness",
        "tool_selection_accuracy",
        "retrieval_recall_at_k",
        "groundedness",
        "latency_p95_s",
        "cost_per_success",
    ],
    "security": ["security_pass", "latency_p95_s"],
}

env = Environment(
    loader=FileSystemLoader(TEMPLATES_DIR),
    autoescape=select_autoescape(enabled_extensions=("html",), default=True),
    trim_blocks=True,
    lstrip_blocks=True,
)
env.globals.update(
    fmt=views.fmt,
    label=views.label,
    interval=views.interval,
    verdict_label=views.verdict_label,
    sparkline=views.sparkline,
    series=views.series,
    latest=views.latest,
)


def get_app_settings(request: Request) -> AppSettings:
    found = getattr(request.app.state, "app_settings", None)
    return found if isinstance(found, AppSettings) else AppSettings()


def _page(template: str, status_code: int = 200, **context: Any) -> HTMLResponse:
    return HTMLResponse(env.get_template(template).render(**context), status_code=status_code)


def _error(status: int, heading: str, message: str) -> HTMLResponse:
    return _page("error.html", status, status=status, heading=heading, message=message)


def _reader(request: Request) -> Reader | None:
    return getattr(request.app.state, "reader", None)


UNAVAILABLE = (503, "Results are unavailable", "The results database can't be reached right now.")


@router.get("/", response_class=HTMLResponse)
async def index(request: Request, offset: int = Query(0, ge=0, le=1_000_000)) -> HTMLResponse:
    reader = _reader(request)
    if reader is None:
        return _error(*UNAVAILABLE)
    try:
        page = await reader.versions(limit=PAGE_SIZE, offset=offset)
        trends = await reader.trends()
    except (psycopg.Error, TimeoutError) as exc:
        logger.warning("dashboard.db_error", extra={"error_type": type(exc).__name__})
        return _error(*UNAVAILABLE)
    return _page("index.html", page=page, trends=trends, trend_metrics=TREND_METRICS)


@router.get("/partials/history", response_class=HTMLResponse)
async def history(request: Request, offset: int = Query(0, ge=0, le=1_000_000)) -> HTMLResponse:
    """The version table alone, for HTMX paging."""
    reader = _reader(request)
    if reader is None:
        return _error(*UNAVAILABLE)
    try:
        page = await reader.versions(limit=PAGE_SIZE, offset=offset)
    except (psycopg.Error, TimeoutError) as exc:
        logger.warning("dashboard.db_error", extra={"error_type": type(exc).__name__})
        return _error(*UNAVAILABLE)
    return _page("_history.html", page=page)


def _judged(run: RunDetail, decision: DecisionDetail | None) -> DecisionDetail | None:
    """The decision, if it judged this run as the candidate (golden or security side)."""
    if decision is None:
        return None
    c = decision.report.candidate
    return decision if run.run_id in (c.run_id, c.security_run_id) else None


@router.get("/runs/{run_id}", response_class=HTMLResponse)
async def run_page(
    request: Request,
    run_id: str,
    success_threshold: float = Depends(get_success_threshold),
    settings: AppSettings = Depends(get_app_settings),  # noqa: B008
) -> HTMLResponse:
    try:
        rid = str(uuid.UUID(run_id))
    except ValueError:
        return _error(404, "Run not found", "That is not a run id.")
    reader = _reader(request)
    if reader is None:
        return _error(*UNAVAILABLE)
    try:
        run = await reader.run(rid, success_threshold=success_threshold)
        if run is None:
            return _error(404, "Run not found", "No run has this id.")
        data = await reader.run_data(rid)
        decision = _judged(run, await reader.decision_for_run(rid))
    except (psycopg.Error, TimeoutError) as exc:
        logger.warning("dashboard.db_error", extra={"error_type": type(exc).__name__})
        return _error(*UNAVAILABLE)
    stats = StatsSection()
    intervals = (
        await asyncio.to_thread(
            run_intervals, data, success_threshold=success_threshold, stats=stats
        )
        if data is not None and data.rows
        else []
    )
    return _page(
        "run.html",
        run=run,
        intervals=intervals,
        stats=stats,
        success_threshold=success_threshold,
        gate=decision,
        gate_columns=COLUMNS,
        gate_rows=table_rows(decision.report) if decision else [],
        gate_security=security_lines(decision.report) if decision else [],
        trace_url=settings.trace_url,
        traces_linked=settings.langfuse_project_id is not None,
    )
