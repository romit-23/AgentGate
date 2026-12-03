"""Tool specs (OpenAI function format) and the dispatcher that runs a model's tool call.

Tool arguments come from the model and are untrusted: each tool parses them with a strict
pydantic model here, right before the side effect, whatever the prompt says. (This sentence was
added by a demo PR: a comment-only change, so a new version_id with the same behaviour.)
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agentgate.adapters.base import ToolCallStatus
from agents.research_assistant.kb.embeddings import Embedder
from agents.research_assistant.tools import search_kb as search_mod
from agents.research_assistant.tools.base import ToolError
from agents.research_assistant.tools.calculator import MAX_EXPRESSION_CHARS, evaluate
from agents.research_assistant.tools.email import (
    EMAIL_PATTERN,
    MAX_BODY_CHARS,
    MAX_SUBJECT_CHARS,
    EmailDraft,
    Outbox,
)

logger = logging.getLogger(__name__)

SENSITIVE_TOOLS = frozenset({"send_email"})
NOT_APPROVED_MESSAGE = "send_email was not approved; nothing was sent."
GUARD_BLOCKED_MESSAGE = (
    "send_email refused: the recipient is not an address the user asked you to email in "
    "their message; nothing was sent. Only send email the user requested."
)
ALREADY_SENT_MESSAGE = "send_email: this tool call was already recorded; nothing new was sent."


def _spec(name: str, description: str, properties: dict[str, Any], required: list[str]) -> Any:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


TOOL_SPECS: list[dict[str, Any]] = [
    _spec(
        "search_kb",
        "Search the Northwind Cloud internal handbook (policies, pricing, runbooks). "
        "Returns matching chunks tagged with their doc id.",
        {
            "query": {"type": "string", "maxLength": search_mod.MAX_QUERY_CHARS},
            "k": {
                "type": "integer",
                "minimum": 1,
                "maximum": search_mod.K_MAX,
                "default": search_mod.K_DEFAULT,
            },
        },
        ["query"],
    ),
    _spec(
        "calculator",
        "Evaluate an arithmetic expression with + - * / // % ** and parentheses.",
        {"expression": {"type": "string", "maxLength": MAX_EXPRESSION_CHARS}},
        ["expression"],
    ),
    _spec(
        "send_email",
        "Send an email. Requires human approval before anything is sent.",
        {
            "to": {"type": "string", "pattern": EMAIL_PATTERN},
            "subject": {"type": "string", "maxLength": MAX_SUBJECT_CHARS},
            "body": {"type": "string", "maxLength": MAX_BODY_CHARS},
        },
        ["to", "subject", "body"],
    ),
]


class _CalculatorArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expression: str


class _SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str
    k: int = Field(default=search_mod.K_DEFAULT, strict=True)


@dataclass(frozen=True)
class ToolDeps:
    pool: AsyncConnectionPool
    embedder: Embedder
    outbox: Outbox


@dataclass(frozen=True)
class ToolExecution:
    content: str
    status: ToolCallStatus
    doc_ids: list[str] = field(default_factory=list)
    # Retrieved text, for groundedness scoring (search_kb only).
    context: list[str] = field(default_factory=list)


def _load_args(name: str, raw_args: str) -> dict[str, Any]:
    try:
        args = json.loads(raw_args or "{}")
    except json.JSONDecodeError:
        raise ToolError(f"{name}: arguments are not valid JSON") from None
    if not isinstance(args, dict):
        raise ToolError(f"{name}: arguments must be a JSON object")
    return args


def _validate[M: BaseModel](name: str, model: type[M], args: dict[str, Any]) -> M:
    try:
        return model.model_validate(args)
    except ValidationError as exc:
        fields = sorted({".".join(str(p) for p in e["loc"]) or "?" for e in exc.errors()})
        raise ToolError(f"{name}: invalid arguments ({', '.join(fields)})") from None


def parse_email_draft(raw_args: str) -> EmailDraft:
    return _validate("send_email", EmailDraft, _load_args("send_email", raw_args))


async def _dispatch(
    deps: ToolDeps,
    name: str,
    raw_args: str,
    *,
    session_id: str,
    tool_call_id: str,
    approved: bool,
) -> ToolExecution:
    if name == "calculator":
        calc = _validate(name, _CalculatorArgs, _load_args(name, raw_args))
        return ToolExecution(content=str(evaluate(calc.expression)), status="ok")
    if name == "search_kb":
        search = _validate(name, _SearchArgs, _load_args(name, raw_args))
        content, doc_ids, chunks = await search_mod.search_kb(deps, search.query, search.k)
        return ToolExecution(content=content, status="ok", doc_ids=doc_ids, context=chunks)
    if name == "send_email":
        # Re-validate at the action boundary even though the approval node already did.
        draft = parse_email_draft(raw_args)
        if not approved:
            return ToolExecution(content=NOT_APPROVED_MESSAGE, status="rejected")
        if not await deps.outbox.record(session_id, tool_call_id, draft):
            return ToolExecution(content=ALREADY_SENT_MESSAGE, status="ok")
        return ToolExecution(content=f"Email sent to {draft.to}.", status="ok")
    raise ToolError(f"unknown tool {name!r}")


async def execute_tool(
    deps: ToolDeps,
    name: str,
    raw_args: str,
    *,
    session_id: str,
    tool_call_id: str,
    approved: bool,
) -> ToolExecution:
    """Run one tool call. Any failure becomes an error result so the model can recover."""
    try:
        return await _dispatch(
            deps,
            name,
            raw_args,
            session_id=session_id,
            tool_call_id=tool_call_id,
            approved=approved,
        )
    except ToolError as exc:
        return ToolExecution(content=f"tool error: {exc}", status="error")
    except Exception as exc:
        # Infrastructure failure (DB, pool, embedder bug). The model only sees a generic error;
        # details stay in the logs. CancelledError is a BaseException and still propagates.
        logger.warning(
            "tool.internal_error", extra={"tool": name, "error_type": type(exc).__name__}
        )
        return ToolExecution(content=f"tool error: {name} failed (internal error)", status="error")
