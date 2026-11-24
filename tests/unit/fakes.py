"""Test doubles shared by unit tests: scripted LLM, fake DB pool, deps builder."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any

from agents.research_assistant.kb.embeddings import HashingEmbedder
from agents.research_assistant.llm import LLMError, LLMResult
from agents.research_assistant.tools.email import InMemoryOutbox
from agents.research_assistant.tools.registry import ToolDeps

Step = dict[str, Any] | Exception


def tool_call(name: str, args: dict[str, Any], call_id: str | None = None) -> dict[str, Any]:
    return {
        "id": call_id or f"call-{name}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


def assistant(content: str | None = None, *calls: dict[str, Any]) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = list(calls)
    return msg


class ScriptedChatModel:
    """Returns scripted assistant messages in order; the last one repeats forever."""

    def __init__(
        self,
        script: Sequence[Step],
        tokens_in: int = 100,
        tokens_out: int = 20,
        cost_usd: float = 0.001,
        delay_s: float = 0.0,
    ) -> None:
        self.script = list(script)
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        self.cost_usd = cost_usd
        self.delay_s = delay_s
        self.calls: list[list[dict[str, Any]]] = []

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> LLMResult:
        self.calls.append([dict(m) for m in messages])
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        step = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        if isinstance(step, Exception):
            raise step
        return LLMResult(
            message=step,
            tokens_in=self.tokens_in,
            tokens_out=self.tokens_out,
            cost_usd=self.cost_usd,
            model="scripted",
        )


def failing_model() -> ScriptedChatModel:
    return ScriptedChatModel([LLMError("chat call to scripted failed (RuntimeError)")])


class FakePool:
    """Pool stand-in; search tests monkeypatch hybrid_search so the conn is never used."""

    @asynccontextmanager
    async def connection(
        self,
        timeout: float | None = None,  # noqa: ASYNC109 - mirrors psycopg_pool's signature
    ) -> AsyncIterator[object]:
        yield object()


def make_deps(outbox: InMemoryOutbox | None = None) -> ToolDeps:
    return ToolDeps(
        pool=FakePool(),  # type: ignore[arg-type]
        embedder=HashingEmbedder(dim=16),
        outbox=outbox or InMemoryOutbox(),
    )


SearchFn = Callable[..., Any]
