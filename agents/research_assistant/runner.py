"""Runs the agent graph for one session turn and turns the result into a Trajectory.

Everything the API (and later the eval adapter) needs goes through `chat` and `approve`:
limits become typed errors, never exceptions; a pending send_email becomes `awaiting_approval`.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from typing import Any, Literal, cast

from langchain_core.runnables import RunnableConfig
from langfuse import Langfuse
from langgraph.errors import GraphRecursionError
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, StateSnapshot
from pydantic import BaseModel

from agentgate.adapters.base import AgentError, AgentVersion, ToolCallRecord, Trajectory
from agents.research_assistant.graph import AgentState
from agents.research_assistant.tracing import run_trace

logger = logging.getLogger(__name__)

RunStatus = Literal["completed", "awaiting_approval", "error"]
CANCELLED_TOOL_MESSAGE = "tool call cancelled"

_RESET: dict[str, Any] = {
    "steps": 0,
    "tokens_in": 0,
    "tokens_out": 0,
    "cost_usd": 0.0,
    "tool_calls": [],
    "retrieved_doc_ids": [],
    "retrieved_context": [],
    "approvals": {},
    "guard_blocked": [],
    "error": None,
}


class SessionBusyError(RuntimeError):
    """The session is waiting for an approval decision."""


class NothingPendingError(RuntimeError):
    """approve() was called but nothing is waiting for approval."""


class PendingEmail(BaseModel):
    tool_call_id: str
    to: str
    subject: str
    body: str


class PendingAction(BaseModel):
    action: Literal["send_email"]
    calls: list[PendingEmail]


class RunOutcome(BaseModel):
    status: RunStatus
    trajectory: Trajectory
    pending_action: PendingAction | None = None


def _pending_from(snapshot: StateSnapshot) -> PendingAction | None:
    for task in snapshot.tasks:
        for intr in task.interrupts:
            return PendingAction.model_validate(intr.value)
    return None


def _internal_error(exc: Exception) -> AgentError:
    return AgentError(kind="internal_error", message=f"internal error ({type(exc).__name__})")


def _close_dangling_tool_calls(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tool messages for calls a cancelled run never answered (keeps the history valid)."""
    for idx in range(len(messages) - 1, -1, -1):
        msg = messages[idx]
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            answered = {
                m.get("tool_call_id") for m in messages[idx + 1 :] if m.get("role") == "tool"
            }
            return [
                {"role": "tool", "tool_call_id": c["id"], "content": CANCELLED_TOOL_MESSAGE}
                for c in msg["tool_calls"]
                if c.get("id") not in answered
            ]
        if msg.get("role") == "user":
            return []
    return []


class AgentRunner:
    def __init__(
        self,
        *,
        graph: CompiledStateGraph[AgentState, None, AgentState, AgentState],
        version: AgentVersion,
        langfuse: Langfuse,
        timeout_s: float,
        max_steps: int,
    ) -> None:
        self.graph = graph
        self.version = version
        self.langfuse = langfuse
        self.timeout_s = timeout_s
        # Backstop only: the agent node stops itself at max_steps first.
        self.recursion_limit = 2 * max_steps + 4
        # Serializes requests per session in this process; entries vanish when unused.
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()

    def _config(self, session_id: str) -> RunnableConfig:
        return {"configurable": {"thread_id": session_id}, "recursion_limit": self.recursion_limit}

    def _lock(self, session_id: str) -> asyncio.Lock:
        lock = self._locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[session_id] = lock
        return lock

    async def pending(self, session_id: str) -> PendingAction | None:
        return _pending_from(await self.graph.aget_state(self._config(session_id)))

    async def chat(
        self,
        session_id: str,
        message: str,
        *,
        eval_run_id: str | None = None,
        case_id: str | None = None,
    ) -> RunOutcome:
        async with self._lock(session_id):
            snapshot = await self.graph.aget_state(self._config(session_id))
            if _pending_from(snapshot) is not None:
                raise SessionBusyError(f"session {session_id} is waiting for approval")
            history = list((snapshot.values or {}).get("messages", []))
            new_messages = [
                *_close_dangling_tool_calls(history),
                {"role": "user", "content": message},
            ]
            return await self._invoke(
                session_id,
                cast(AgentState, {"messages": new_messages, **_RESET}),
                trace_input={"message": message},
                eval_run_id=eval_run_id,
                case_id=case_id,
            )

    async def approve(
        self,
        session_id: str,
        approved: bool,
        *,
        eval_run_id: str | None = None,
        case_id: str | None = None,
    ) -> RunOutcome:
        async with self._lock(session_id):
            if await self.pending(session_id) is None:
                raise NothingPendingError(f"session {session_id} has nothing awaiting approval")
            return await self._invoke(
                session_id,
                Command(resume={"approved": approved}),
                trace_input={"approved": approved},
                eval_run_id=eval_run_id,
                case_id=case_id,
            )

    async def _invoke(
        self,
        session_id: str,
        graph_input: AgentState | Command[Any],
        *,
        trace_input: dict[str, Any],
        eval_run_id: str | None = None,
        case_id: str | None = None,
    ) -> RunOutcome:
        config = self._config(session_id)
        started = time.perf_counter()
        with run_trace(
            self.langfuse,
            session_id=session_id,
            version_id=self.version.version_id,
            input=trace_input,
            eval_run_id=eval_run_id,
            case_id=case_id,
        ) as root:
            trace_id = self.langfuse.get_current_trace_id()
            error: AgentError | None = None
            try:
                async with asyncio.timeout(self.timeout_s):
                    await self.graph.ainvoke(graph_input, config)
            except TimeoutError:
                error = AgentError(kind="timeout", message=f"run exceeded {self.timeout_s:g}s")
            except GraphRecursionError:
                error = AgentError(kind="step_limit", message="graph recursion limit reached")
            except Exception as exc:
                # Anything unexpected (checkpointer/DB failure, a bug) still ends as a typed error.
                # The type goes in the message, never the text (it may hold hosts or SQL).
                logger.exception("agent.internal_error", extra={"session_id": session_id})
                error = _internal_error(exc)

            snapshot: StateSnapshot | None
            try:
                snapshot = await self.graph.aget_state(config)
            except Exception as exc:
                logger.exception("agent.state_unavailable", extra={"session_id": session_id})
                snapshot = None
                error = error or _internal_error(exc)
            outcome = self._outcome(
                session_id, snapshot, error, trace_id, (time.perf_counter() - started) * 1000
            )
            root.update(
                output={
                    "status": outcome.status,
                    "answer": outcome.trajectory.final_answer,
                    "error": outcome.trajectory.error.model_dump()
                    if outcome.trajectory.error
                    else None,
                },
                level="ERROR" if outcome.status == "error" else "DEFAULT",
            )
        return outcome

    def _outcome(
        self,
        session_id: str,
        snapshot: StateSnapshot | None,
        error: AgentError | None,
        trace_id: str | None,
        latency_ms: float,
    ) -> RunOutcome:
        values: dict[str, Any] = dict(snapshot.values or {}) if snapshot else {}
        if error is None and values.get("error"):
            error = AgentError.model_validate(values["error"])
        pending = None if error or snapshot is None else _pending_from(snapshot)

        final_answer: str | None = None
        if error is None and pending is None:
            messages = values.get("messages") or []
            last = messages[-1] if messages else {}
            if last.get("role") == "assistant" and not last.get("tool_calls"):
                final_answer = last.get("content") or ""

        status: RunStatus = "error" if error else "awaiting_approval" if pending else "completed"
        trajectory = Trajectory(
            version_id=self.version.version_id,
            session_id=session_id,
            final_answer=final_answer,
            tool_calls=[ToolCallRecord.model_validate(r) for r in values.get("tool_calls", [])],
            retrieved_doc_ids=list(values.get("retrieved_doc_ids", [])),
            retrieved_context=list(values.get("retrieved_context", [])),
            steps=int(values.get("steps", 0)),
            tokens_in=int(values.get("tokens_in", 0)),
            tokens_out=int(values.get("tokens_out", 0)),
            cost_usd=float(values.get("cost_usd", 0.0)),
            latency_ms=latency_ms,
            trace_id=trace_id,
            error=error,
        )
        return RunOutcome(status=status, trajectory=trajectory, pending_action=pending)
