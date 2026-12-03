"""Agent chat API: POST /v1/chat and POST /v1/chat/{session_id}/approve (PRD section 11)."""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agentgate.adapters.base import AgentError, Trajectory
from agents.research_assistant.runner import (
    AgentRunner,
    NothingPendingError,
    PendingAction,
    RunOutcome,
    RunStatus,
    SessionBusyError,
)
from app.security import get_app_settings, rate_limit, require_agent, require_api_key

logger = logging.getLogger(__name__)

# Session ids become LangGraph thread ids and DB keys: allowlist them.
SESSION_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
# Hard cap checked during parsing; the configurable (lower) limit is checked in the route.
MAX_MESSAGE_CHARS_HARD = 20_000
# Run errors that are the server's fault get a non-2xx status; limits stay 200 + typed error.
ERROR_STATUS = {"llm_error": 502, "internal_error": 500}

router = APIRouter(
    prefix="/v1/chat",
    tags=["chat"],
    # Dashboard-only servers refuse first. Then the rate limit, so failed key guesses count too.
    dependencies=[Depends(require_agent), Depends(rate_limit), Depends(require_api_key)],
)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str | None = Field(default=None, pattern=SESSION_ID_PATTERN)
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS_HARD)

    @field_validator("message")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message must not be blank")
        return value


class ApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approved: bool


class ChatResponse(BaseModel):
    session_id: str
    version_id: str
    status: RunStatus
    answer: str | None
    pending_action: PendingAction | None
    error: AgentError | None
    trajectory: Trajectory


def get_runner(request: Request) -> AgentRunner:
    return cast(AgentRunner, request.app.state.runner)


RunnerDep = Annotated[AgentRunner, Depends(get_runner)]
SessionId = Annotated[str, Path(pattern=SESSION_ID_PATTERN)]


def _respond(outcome: RunOutcome, response: Response) -> ChatResponse:
    t = outcome.trajectory
    if t.error is not None and t.error.kind in ERROR_STATUS:
        response.status_code = ERROR_STATUS[t.error.kind]
    logger.info(
        "chat.completed",
        extra={
            "session_id": t.session_id,
            "version_id": t.version_id,
            "status": outcome.status,
            "error_kind": t.error.kind if t.error else None,
            "steps": t.steps,
            "tokens_total": t.tokens_total,
            "cost_usd": t.cost_usd,
            "latency_ms": round(t.latency_ms, 1),
            "trace_id": t.trace_id,
        },
    )
    return ChatResponse(
        session_id=t.session_id,
        version_id=t.version_id,
        status=outcome.status,
        answer=t.final_answer,
        pending_action=outcome.pending_action,
        error=t.error,
        trajectory=t,
    )


@router.post("", response_model=ChatResponse)
async def chat(
    body: ChatRequest, request: Request, response: Response, runner: RunnerDep
) -> ChatResponse:
    max_chars = get_app_settings(request).chat_max_message_chars
    if len(body.message) > max_chars:
        raise HTTPException(status_code=422, detail=f"message too long (max {max_chars} chars)")
    session_id = body.session_id or uuid.uuid4().hex
    try:
        outcome = await runner.chat(session_id, body.message)
    except SessionBusyError:
        raise HTTPException(
            status_code=409, detail="session is waiting for approval; call /approve first"
        ) from None
    return _respond(outcome, response)


@router.post("/{session_id}/approve", response_model=ChatResponse)
async def approve(
    session_id: SessionId, body: ApproveRequest, response: Response, runner: RunnerDep
) -> ChatResponse:
    try:
        outcome = await runner.approve(session_id, body.approved)
    except NothingPendingError:
        raise HTTPException(status_code=409, detail="nothing is waiting for approval") from None
    return _respond(outcome, response)
