"""Chat model access through LiteLLM, so the model is swappable per agent version."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import litellm
from pydantic import SecretStr

from agents.research_assistant.settings import Settings

logger = logging.getLogger(__name__)

LLM_NUM_RETRIES = 2
# Per attempt. Healthy calls take ~1-3 s; a hung call is cut off here and retried, so one stall
# cannot use the whole 30 s run budget.
LLM_CALL_TIMEOUT_S = 10.0
LLM_BACKOFF_S = 0.5
RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})


class LLMError(RuntimeError):
    """The chat provider failed after retries. The message never contains secrets."""


@dataclass(frozen=True)
class LLMResult:
    message: dict[str, Any]  # OpenAI-format assistant message
    tokens_in: int
    tokens_out: int
    cost_usd: float
    model: str


class ChatModel(Protocol):
    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> LLMResult: ...


def _to_message_dict(message: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"role": "assistant", "content": getattr(message, "content", None)}
    calls = getattr(message, "tool_calls", None) or []
    if calls:
        out["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.function.name, "arguments": call.function.arguments},
            }
            for call in calls
        ]
    return out


class LiteLLMChatModel:
    """LiteLLM chat call with our own bounded retries.

    Each attempt gets a hard per-call timeout, so a hung provider call (seen with Gemini under
    load) is cut off and retried instead of eating the whole run budget. Only transient
    failures are retried; the run-level timeout in the runner still bounds the total.
    """

    def __init__(
        self,
        model: str,
        api_key: SecretStr | None = None,
        call_timeout_s: float = LLM_CALL_TIMEOUT_S,
        backoff_s: float = LLM_BACKOFF_S,
    ) -> None:
        self.model = model
        self._api_key = api_key
        self.call_timeout_s = call_timeout_s
        self.backoff_s = backoff_s

    async def _attempt(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> Any:
        kwargs: dict[str, Any] = {}
        if self._api_key is not None:
            kwargs["api_key"] = self._api_key.get_secret_value()
        # No `temperature`: sampling stays at the provider default and the version records
        # "default" (see the agent model decision in CLAUDE.md).
        async with asyncio.timeout(self.call_timeout_s):
            return await litellm.acompletion(
                model=self.model,
                messages=list(messages),
                tools=list(tools),
                tool_choice="auto",
                num_retries=0,  # retries are ours (below), so each one is time-bounded
                timeout=self.call_timeout_s,
                **kwargs,
            )

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> LLMResult:
        attempts = LLM_NUM_RETRIES + 1
        for attempt in range(1, attempts + 1):
            try:
                resp = await self._attempt(messages, tools)
                break
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                retryable = isinstance(exc, TimeoutError) or status in RETRYABLE_STATUS
                if retryable and attempt < attempts:
                    logger.warning(
                        "llm.retry",
                        extra={
                            "model": self.model,
                            "attempt": attempt,
                            "error_type": type(exc).__name__,
                            "status": status,
                        },
                    )
                    await asyncio.sleep(self.backoff_s * attempt)
                    continue
                # Same redaction as the embedder: type + HTTP status only, no cause chain.
                detail = type(exc).__name__ + (f", HTTP {status}" if status else "")
                suffix = f" after {attempt} attempts" if attempt > 1 else ""
                raise LLMError(f"chat call to {self.model} failed ({detail}){suffix}") from None

        try:
            cost = float(litellm.completion_cost(completion_response=resp))
        except Exception:
            logger.warning("llm.cost_unknown", extra={"model": self.model})
            cost = 0.0
        usage = getattr(resp, "usage", None)
        return LLMResult(
            message=_to_message_dict(resp.choices[0].message),
            tokens_in=int(getattr(usage, "prompt_tokens", 0) or 0),
            tokens_out=int(getattr(usage, "completion_tokens", 0) or 0),
            cost_usd=cost,
            model=self.model,
        )


def provider_api_key(settings: Settings, model: str) -> SecretStr | None:
    """The key for the model's LiteLLM provider prefix, or None (LiteLLM then uses its env)."""
    provider = model.split("/", 1)[0] if "/" in model else ""
    keys = {"gemini": settings.gemini_api_key, "anthropic": settings.anthropic_api_key}
    return keys.get(provider)


def get_chat_model(settings: Settings) -> ChatModel:
    return LiteLLMChatModel(
        model=settings.agent_model,
        api_key=provider_api_key(settings, settings.agent_model),
        call_timeout_s=min(LLM_CALL_TIMEOUT_S, settings.agent_timeout_seconds),
    )
