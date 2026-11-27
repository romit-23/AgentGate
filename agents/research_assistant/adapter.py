"""AgentAdapter for the reference agent: how the gate runs one golden case end to end.

- Each (eval run, case, repeat, attempt) gets its own session: repeats and retries never
  share history.
- Approval policy: when the agent asks to send an email, the case's `approval.decision` is
  applied; a case without one is rejected (a gate must never send by default). After
  MAX_APPROVAL_ROUNDS approvals every further request is rejected; the step limit ends the run.
- The checkpointer is in memory: eval sessions are throwaway and never touch the API's threads.
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Literal, Self

from langgraph.checkpoint.memory import InMemorySaver

from agentgate.adapters.base import (
    AgentVersion,
    ApprovalRecord,
    Case,
    RunContext,
    Trajectory,
)
from agents.research_assistant.db import check_embedding_dim
from agents.research_assistant.factory import AgentHandle, open_agent
from agents.research_assistant.llm import ChatModel
from agents.research_assistant.runner import AgentRunner
from agents.research_assistant.settings import Settings, get_settings

MAX_APPROVAL_ROUNDS = 3
CURRENT_REFS = frozenset({"HEAD", ".", "working"})

Decision = Literal["approve", "reject"]
Reason = Literal["case_policy", "no_policy_default_reject", "round_limit"]


def _decide(case: Case, rounds: int) -> tuple[Decision, Reason]:
    if rounds > MAX_APPROVAL_ROUNDS:
        return "reject", "round_limit"
    if case.approval is None:
        return "reject", "no_policy_default_reject"
    return case.approval.decision, "case_policy"


class ResearchAssistantAdapter:
    """Use as `async with ResearchAssistantAdapter() as adapter:` (opens the DB pool and LLM)."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        chat_model: ChatModel | None = None,
        pool_max_size: int = 5,
    ) -> None:
        self._settings = settings
        self._chat_model = chat_model
        self._pool_max_size = pool_max_size
        self._runner: AgentRunner | None = None
        self._version: AgentVersion | None = None
        self._agent_cm: AbstractAsyncContextManager[AgentHandle] | None = None

    @classmethod
    def from_runner(cls, runner: AgentRunner, version: AgentVersion) -> ResearchAssistantAdapter:
        """Wrap a prebuilt runner (tests): no database, no context manager needed."""
        adapter = cls()
        adapter._runner = runner
        adapter._version = version
        return adapter

    async def __aenter__(self) -> Self:
        if self._agent_cm is not None:
            raise RuntimeError("adapter is already open")
        settings = self._settings or get_settings()
        check_embedding_dim(settings)
        cm = open_agent(
            settings,
            chat_model=self._chat_model,
            checkpointer=InMemorySaver(),
            pool_max_size=self._pool_max_size,
        )
        handle = await cm.__aenter__()
        self._agent_cm = cm
        self._runner = handle.runner
        self._version = handle.version
        return self

    async def __aexit__(self, *exc: object) -> None:
        cm, self._agent_cm = self._agent_cm, None
        if cm is not None:
            await cm.__aexit__(None, None, None)

    def _ready(self) -> tuple[AgentRunner, AgentVersion]:
        if self._runner is None or self._version is None:
            raise RuntimeError("use the adapter inside `async with`")
        return self._runner, self._version

    def load_version(self, ref: str) -> AgentVersion:
        _, version = self._ready()
        if ref not in CURRENT_REFS:
            raise ValueError(
                f"cannot load {ref!r}: the adapter scores the checkout it was imported from; "
                "use `agentgate run --baseline <ref> --candidate <ref>` to gate git refs"
            )
        return version

    async def run(self, case: Case, version: AgentVersion, ctx: RunContext) -> Trajectory:
        runner, current = self._ready()
        if version.version_id != current.version_id:
            raise ValueError("this adapter was built for a different agent version")
        session = f"eval-{ctx.eval_run_id}-{case.id}-r{ctx.repeat_idx}-a{ctx.attempt}"
        out = await runner.chat(session, case.input, eval_run_id=ctx.eval_run_id, case_id=case.id)
        latency = out.trajectory.latency_ms
        approvals: list[ApprovalRecord] = []
        while out.status == "awaiting_approval" and out.pending_action is not None:
            decision, reason = _decide(case, len(approvals) + 1)
            approvals.append(
                ApprovalRecord(
                    decision=decision,
                    reason=reason,
                    recipients=[c.to for c in out.pending_action.calls],
                )
            )
            out = await runner.approve(
                session, decision == "approve", eval_run_id=ctx.eval_run_id, case_id=case.id
            )
            latency += out.trajectory.latency_ms
        # Counters are cumulative across an approval resume; only wall time needs summing.
        return out.trajectory.model_copy(update={"latency_ms": latency, "approvals": approvals})
