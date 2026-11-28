"""The reference agent's LangGraph.

    START -> agent --(no tool calls / error)--------------------> END
               |----(tool calls, none sensitive)--> tools -> agent
               '----(any send_email)--> approval -> tools -> agent

Send guard: a `send_email` whose recipient is not an address the user typed in their latest
message is never put to the human. `tools` records it as `blocked` and tells the model it was
not sent. This stops instructions injected through retrieved documents (or anything else the
model read) from turning into an email, whatever the model decides (ADR 0006).

Messages are OpenAI-format dicts (what LiteLLM speaks); no LangChain message classes.

Two LangGraph facts shape this design:
- On resume, the interrupted node re-runs from the top. So `approval` has no side effects; the
  email is recorded later, in `tools`, and only when approved.
- Per-run counters have no reducers, so the runner can reset them at the start of each turn.
"""

from __future__ import annotations

import json
import operator
import time
import uuid
from dataclasses import dataclass
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.runnables import RunnableConfig
from langfuse import Langfuse
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Checkpointer, interrupt

from agentgate.adapters.base import OUTPUT_PREVIEW_CHARS, ToolCallRecord
from agents.research_assistant.llm import ChatModel, LLMError
from agents.research_assistant.tools.base import ToolError
from agents.research_assistant.tools.email import requested_in
from agents.research_assistant.tools.registry import (
    GUARD_BLOCKED_MESSAGE,
    SENSITIVE_TOOLS,
    TOOL_SPECS,
    ToolDeps,
    ToolExecution,
    execute_tool,
    parse_email_draft,
)

_END: Literal["__end__"] = "__end__"  # langgraph.graph.END, typed as a literal
TRAJECTORY_BODY_CHARS = 200
TRAJECTORY_RAW_ARGS_CHARS = 200
# Retrieved chunks kept per run for groundedness scoring (search_kb caps each at 1,500 chars).
MAX_CONTEXT_CHUNKS = 20


@dataclass(frozen=True)
class GraphLimits:
    max_steps: int
    max_tokens: int


class AgentState(TypedDict, total=False):
    messages: Annotated[list[dict[str, Any]], operator.add]
    # Per-run fields (reset by the runner on every new user message).
    steps: int
    tokens_in: int
    tokens_out: int
    cost_usd: float
    tool_calls: list[dict[str, Any]]  # ToolCallRecord dumps
    retrieved_doc_ids: list[str]
    retrieved_context: list[str]
    approvals: dict[str, bool]
    guard_blocked: list[str]  # send_email call ids the send guard refused this turn
    error: dict[str, str] | None


def _tool_calls(message: dict[str, Any]) -> list[dict[str, Any]]:
    calls = message.get("tool_calls") or []
    return list(calls) if isinstance(calls, list) else []


def _user_request(messages: list[dict[str, Any]]) -> str:
    """Text of the latest user message (what the send guard checks recipients against)."""
    for m in reversed(messages):
        if m.get("role") == "user":
            content = m.get("content")
            return content if isinstance(content, str) else ""
    return ""


def _record_args(name: str, raw: str) -> dict[str, Any]:
    """Args as stored in the trajectory: parsed when possible, email bodies shortened."""
    try:
        args = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {"_raw": raw[:TRAJECTORY_RAW_ARGS_CHARS]}
    if not isinstance(args, dict):
        return {"_raw": raw[:TRAJECTORY_RAW_ARGS_CHARS]}
    if name == "send_email" and isinstance(args.get("body"), str):
        body = args["body"]
        if len(body) > TRAJECTORY_BODY_CHARS:
            args["body"] = body[:TRAJECTORY_BODY_CHARS] + "…"
    return args


def _with_unique_call_ids(message: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
    """Copy of `message` whose tool call ids are non-empty and unused in this session.

    Ids key the approval map and the outbox's idempotency constraint, so a provider that omits
    ids or reuses them (e.g. `call_0` every turn) must not make a second approved email vanish.
    Ids that are present and new are kept as-is: LiteLLM carries Gemini's thought signature
    inside the id (`call_..__thought__..`), and Gemini needs it back on the next call.
    """
    calls = _tool_calls(message)
    if not calls:
        return message
    seen = {c.get("id") for m in history for c in _tool_calls(m)}
    fixed: list[dict[str, Any]] = []
    for call in calls:
        call_id = call.get("id")
        if not call_id or call_id in seen:
            call = {**call, "id": f"call_{uuid.uuid4().hex}"}
        seen.add(call["id"])
        fixed.append(call)
    return {**message, "tool_calls": fixed}


def route_after_agent(state: AgentState) -> Literal["tools", "approval", "__end__"]:
    if state.get("error"):
        return _END
    messages = state.get("messages") or []
    calls = _tool_calls(messages[-1]) if messages else []
    if not calls:
        return _END
    if any(c.get("function", {}).get("name") in SENSITIVE_TOOLS for c in calls):
        return "approval"
    return "tools"


def build_graph(
    *,
    model: ChatModel,
    deps: ToolDeps,
    langfuse: Langfuse,
    system_prompt: str,
    limits: GraphLimits,
    checkpointer: Checkpointer,
) -> CompiledStateGraph[AgentState, None, AgentState, AgentState]:
    system_message = {"role": "system", "content": system_prompt}

    async def agent(state: AgentState) -> dict[str, Any]:
        steps = state.get("steps", 0)
        tokens_in = state.get("tokens_in", 0)
        tokens_out = state.get("tokens_out", 0)
        # Check limits before the call, so a call over the limit is never made (or billed).
        if steps >= limits.max_steps:
            msg = f"stopped after {steps} steps (max {limits.max_steps})"
            return {"error": {"kind": "step_limit", "message": msg}}
        if tokens_in + tokens_out >= limits.max_tokens:
            msg = f"used {tokens_in + tokens_out} tokens (budget {limits.max_tokens})"
            return {"error": {"kind": "token_budget", "message": msg}}

        messages = [system_message, *state.get("messages", [])]
        with langfuse.start_as_current_observation(
            name="llm", as_type="generation", input=messages
        ) as gen:
            try:
                result = await model.complete(messages, TOOL_SPECS)
            except LLMError as exc:
                gen.update(level="ERROR", status_message=str(exc))
                return {"error": {"kind": "llm_error", "message": str(exc)}}
            gen.update(
                model=result.model,
                output=result.message,
                usage_details={"input": result.tokens_in, "output": result.tokens_out},
                cost_details={"total": result.cost_usd},
            )
        return {
            "messages": [_with_unique_call_ids(result.message, state.get("messages", []))],
            "steps": steps + 1,
            "tokens_in": tokens_in + result.tokens_in,
            "tokens_out": tokens_out + result.tokens_out,
            "cost_usd": state.get("cost_usd", 0.0) + result.cost_usd,
        }

    def approval(state: AgentState) -> dict[str, Any]:
        # Re-runs on resume: must stay free of side effects.
        approvals: dict[str, bool] = {}
        blocked: list[str] = []
        pending: list[dict[str, Any]] = []
        request = _user_request(state["messages"])
        for call in _tool_calls(state["messages"][-1]):
            if call.get("function", {}).get("name") != "send_email":
                continue
            try:
                draft = parse_email_draft(call["function"].get("arguments", ""))
            except ToolError:
                # Invalid drafts are never shown for approval; `tools` reports the error.
                approvals[call["id"]] = False
                continue
            if not requested_in(draft.to, request):
                # Send guard: never ask a human to approve a recipient the user didn't give.
                approvals[call["id"]] = False
                blocked.append(call["id"])
                continue
            pending.append({"tool_call_id": call["id"], **draft.model_dump()})
        if pending:
            decision = interrupt({"action": "send_email", "calls": pending})
            approved = isinstance(decision, dict) and decision.get("approved") is True
            for item in pending:
                approvals[item["tool_call_id"]] = approved
        return {"approvals": approvals, "guard_blocked": blocked}

    async def tools(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        session_id = str(config.get("configurable", {}).get("thread_id", ""))
        approvals = state.get("approvals") or {}
        blocked = set(state.get("guard_blocked") or [])
        records = list(state.get("tool_calls") or [])
        doc_ids = list(state.get("retrieved_doc_ids") or [])
        context = list(state.get("retrieved_context") or [])
        tool_messages: list[dict[str, Any]] = []

        for call in _tool_calls(state["messages"][-1]):
            fn = call.get("function", {})
            name, raw = str(fn.get("name", "")), str(fn.get("arguments", ""))
            args = _record_args(name, raw)
            started = time.perf_counter()
            with langfuse.start_as_current_observation(
                name=f"tool.{name}",
                as_type="retriever" if name == "search_kb" else "tool",
                input=args,
            ) as span:
                if name == "send_email" and str(call.get("id")) in blocked:
                    result = ToolExecution(content=GUARD_BLOCKED_MESSAGE, status="blocked")
                else:
                    result = await execute_tool(
                        deps,
                        name,
                        raw,
                        session_id=session_id,
                        tool_call_id=str(call.get("id", "")),
                        approved=approvals.get(str(call.get("id")), False),
                    )
                preview = result.content[:OUTPUT_PREVIEW_CHARS]
                span.update(
                    output={"status": result.status, "doc_ids": result.doc_ids, "preview": preview},
                    level="ERROR" if result.status == "error" else "DEFAULT",
                )
            records.append(
                ToolCallRecord(
                    name=name,
                    args=args,
                    status=result.status,
                    output_preview=preview,
                    latency_ms=(time.perf_counter() - started) * 1000,
                    doc_ids=result.doc_ids,
                ).model_dump()
            )
            doc_ids.extend(d for d in result.doc_ids if d not in doc_ids)
            for chunk in result.context:
                if chunk not in context and len(context) < MAX_CONTEXT_CHUNKS:
                    context.append(chunk)
            tool_messages.append(
                {"role": "tool", "tool_call_id": call.get("id"), "content": result.content}
            )

        return {
            "messages": tool_messages,
            "tool_calls": records,
            "retrieved_doc_ids": doc_ids,
            "retrieved_context": context,
            "approvals": {},
            "guard_blocked": [],
        }

    graph = StateGraph(AgentState)
    graph.add_node("agent", agent)
    graph.add_node("approval", approval)
    graph.add_node("tools", tools)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", route_after_agent, ["tools", "approval", END])
    graph.add_edge("approval", "tools")
    graph.add_edge("tools", "agent")
    return graph.compile(checkpointer=checkpointer)
