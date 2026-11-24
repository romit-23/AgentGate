"""Langfuse tracing (PRD 7.2): one trace per agent invocation, with spans for every LLM call,
retrieval and tool call. version_id and session_id (plus eval_run_id/case_id once the M3
runner sets them) are propagated to every span.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from langfuse import Langfuse, LangfuseAgent, propagate_attributes

from agents.research_assistant.settings import Settings

logger = logging.getLogger(__name__)

ROOT_SPAN_NAME = "agent.run"


def get_langfuse(settings: Settings) -> Langfuse:
    """A real client when both keys are set; otherwise a disabled no-op client."""
    if settings.langfuse_public_key and settings.langfuse_secret_key:
        return Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key.get_secret_value(),
            base_url=settings.langfuse_host,
        )
    logger.info("tracing.disabled", extra={"reason": "LANGFUSE keys not set"})
    return Langfuse(tracing_enabled=False)


def trace_metadata(
    *,
    version_id: str,
    session_id: str,
    eval_run_id: str | None = None,
    case_id: str | None = None,
) -> dict[str, str]:
    metadata = {"version_id": version_id, "session_id": session_id}
    if eval_run_id is not None:
        metadata["eval_run_id"] = eval_run_id
    if case_id is not None:
        metadata["case_id"] = case_id
    return metadata


@contextmanager
def run_trace(
    langfuse: Langfuse,
    *,
    session_id: str,
    version_id: str,
    input: Any,
    eval_run_id: str | None = None,
    case_id: str | None = None,
) -> Iterator[LangfuseAgent]:
    """Open the root span and propagate the run attributes to every child span."""
    metadata = trace_metadata(
        version_id=version_id, session_id=session_id, eval_run_id=eval_run_id, case_id=case_id
    )
    with (
        langfuse.start_as_current_observation(
            name=ROOT_SPAN_NAME, as_type="agent", input=input, metadata=metadata
        ) as root,
        propagate_attributes(session_id=session_id, version=version_id, metadata=metadata),
    ):
        yield root
