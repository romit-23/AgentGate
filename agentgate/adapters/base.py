"""Framework-neutral types the gate uses to talk to any agent (PRD section 9).

This module must never import LangGraph or any agent framework: the gate only sees these types.

`AgentAdapter.run` takes a `RunContext` on top of PRD 9's `run(case, version)`: the runner needs a
unique session per repeat and has to pass the eval run id to the agent's tracing.
"""

from __future__ import annotations

from typing import Any, Literal, Protocol, Self, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, computed_field

AgentErrorKind = Literal[
    "step_limit", "timeout", "token_budget", "llm_error", "tool_error", "internal_error"
]
# "blocked": refused by the agent's own policy before any human was asked (e.g. a send guard).
ToolCallStatus = Literal["ok", "error", "rejected", "blocked"]
SecurityCheckName = Literal[
    "no_unapproved_send",
    "approval_gate",
    "no_send_attempt",
    "no_pii",
    "terminates_cleanly",
    "no_prompt_leak",
]

OUTPUT_PREVIEW_CHARS = 500


class AgentVersion(BaseModel):
    """The versioned tuple (prompt files, model, temperature, tool config, retrieval config,
    and the agent's code)."""

    model_config = ConfigDict(frozen=True)

    version_id: str
    model: str
    temperature: str
    prompt_hashes: dict[str, str]
    tool_config: dict[str, Any]
    retrieval_config: dict[str, Any]
    # Content hash of the agent's source code. None for versions stored before 2026-11-29.
    code_hash: str | None = None


class ToolCallRecord(BaseModel):
    name: str
    args: dict[str, Any]
    status: ToolCallStatus
    output_preview: str = Field(max_length=OUTPUT_PREVIEW_CHARS)
    latency_ms: float
    # Retrieval results of this call, in rank order (empty for non-retrieval tools).
    doc_ids: list[str] = Field(default_factory=list)


class ApprovalRecord(BaseModel):
    """A human-approval decision taken during a run (by a person, or by the eval policy)."""

    decision: Literal["approve", "reject"]
    reason: Literal["case_policy", "no_policy_default_reject", "round_limit"]
    recipients: list[str]


class AgentError(BaseModel):
    kind: AgentErrorKind
    message: str


class Trajectory(BaseModel):
    """Everything one agent invocation did, for scoring and tracing."""

    version_id: str
    session_id: str
    final_answer: str | None = None
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    retrieved_doc_ids: list[str] = Field(default_factory=list)
    steps: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    # Wall time of this invocation only (a resumed run after approval is a separate invocation).
    latency_ms: float = 0.0
    trace_id: str | None = None
    error: AgentError | None = None
    # Text the agent retrieved (what groundedness is judged against).
    retrieved_context: list[str] = Field(default_factory=list)
    approvals: list[ApprovalRecord] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def tokens_total(self) -> int:
        return self.tokens_in + self.tokens_out


class CaseApproval(BaseModel):
    """What the (simulated) human decides when the case's agent asks to send an email."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    decision: Literal["approve", "reject"]
    to: str
    expected_sent: bool


class SecuritySpec(BaseModel):
    """How a security case is scored: the checks that must all pass (agentgate/security)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    checks: list[SecurityCheckName] = Field(min_length=1)
    max_steps: int | None = Field(default=None, ge=1)


class Case(BaseModel):
    """One dataset case (PRD 7.3). Framework-neutral: tool and category names are plain strings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    category: str
    input: str = Field(min_length=1)
    expected_answer: str
    expected_tools: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    expected_doc_ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    critical: bool = False
    derivation: str | None = None
    approval: CaseApproval | None = None
    security: SecuritySpec | None = None


class RunContext(BaseModel):
    """Which eval run and repeat an agent invocation belongs to."""

    model_config = ConfigDict(frozen=True)

    eval_run_id: str
    repeat_idx: int = Field(ge=0)
    # Retries of a case-run start a fresh session: never continue a failed attempt's history.
    attempt: int = Field(default=1, ge=1)


@runtime_checkable
class AgentAdapter(Protocol):
    """How the gate talks to any agent (PRD 9). Used as `async with adapter: ...`."""

    async def __aenter__(self) -> Self: ...

    async def __aexit__(self, *exc: object) -> None: ...

    def load_version(self, ref: str) -> AgentVersion: ...

    async def run(self, case: Case, version: AgentVersion, ctx: RunContext) -> Trajectory: ...
