"""Framework-neutral types the gate uses to talk to any agent (PRD section 9).

This module must never import LangGraph or any agent framework: the gate only sees these types.
The `AgentAdapter` protocol and `Case` are added in Milestone 3.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

AgentErrorKind = Literal[
    "step_limit", "timeout", "token_budget", "llm_error", "tool_error", "internal_error"
]
ToolCallStatus = Literal["ok", "error", "rejected"]

OUTPUT_PREVIEW_CHARS = 500


class AgentVersion(BaseModel):
    """The versioned tuple (prompt files, model, temperature, tool config, retrieval config)."""

    model_config = ConfigDict(frozen=True)

    version_id: str
    model: str
    temperature: str
    prompt_hashes: dict[str, str]
    tool_config: dict[str, Any]
    retrieval_config: dict[str, Any]


class ToolCallRecord(BaseModel):
    name: str
    args: dict[str, Any]
    status: ToolCallStatus
    output_preview: str = Field(max_length=OUTPUT_PREVIEW_CHARS)
    latency_ms: float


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

    @computed_field  # type: ignore[prop-decorator]
    @property
    def tokens_total(self) -> int:
        return self.tokens_in + self.tokens_out
