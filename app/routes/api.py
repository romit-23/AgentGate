"""Public read API over stored results (PRD 11): versions, runs, decisions. Read-only.

A database failure answers 503 with no detail, like /health: the error text can name the host
or the role.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable
from typing import cast

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from agentgate.config import ScoringSection
from agentgate.reads import MAX_PAGE, DecisionDetail, Reader, RunDetail, VersionPage

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["results"])

DEFAULT_SUCCESS_THRESHOLD = ScoringSection().success_threshold


def get_reader(request: Request) -> Reader:
    reader = getattr(request.app.state, "reader", None)
    if reader is None:
        raise HTTPException(status_code=503, detail="results are not available")
    return cast(Reader, reader)


def get_success_threshold(request: Request) -> float:
    return float(getattr(request.app.state, "success_threshold", DEFAULT_SUCCESS_THRESHOLD))


async def _read[T](call: Awaitable[T], what: str) -> T:
    try:
        return await call
    except (psycopg.Error, TimeoutError) as exc:
        logger.warning("api.db_error", extra={"read": what, "error_type": type(exc).__name__})
        raise HTTPException(status_code=503, detail="database unavailable") from None


@router.get("/versions", response_model=VersionPage)
async def versions(
    reader: Reader = Depends(get_reader),  # noqa: B008
    limit: int = Query(20, ge=1, le=MAX_PAGE),
    offset: int = Query(0, ge=0, le=1_000_000),
) -> VersionPage:
    """Agent versions, newest activity first, with each one's latest verdict as a candidate."""
    return await _read(reader.versions(limit=limit, offset=offset), "versions")


@router.get("/runs/{run_id}", response_model=RunDetail, responses={404: {}})
async def run(
    run_id: uuid.UUID,
    reader: Reader = Depends(get_reader),  # noqa: B008
    success_threshold: float = Depends(get_success_threshold),
) -> RunDetail:
    """One eval run: status, provenance, metrics, the decisions it was part of, failing cases."""
    found = await _read(reader.run(str(run_id), success_threshold=success_threshold), "run")
    if found is None:
        raise HTTPException(status_code=404, detail="run not found")
    return found


@router.get("/decisions/{decision_id}", response_model=DecisionDetail, responses={404: {}})
async def decision(
    decision_id: uuid.UUID,
    reader: Reader = Depends(get_reader),  # noqa: B008
) -> DecisionDetail:
    """One gate decision: verdict, per-metric deltas with CIs, hard rules, security outcome."""
    found = await _read(reader.decision(str(decision_id)), "decision")
    if found is None:
        raise HTTPException(status_code=404, detail="decision not found")
    return found
