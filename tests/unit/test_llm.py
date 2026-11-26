from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import litellm
import pytest
from pydantic import SecretStr

from agents.research_assistant.llm import (
    LiteLLMChatModel,
    LLMError,
    get_chat_model,
    provider_api_key,
)
from agents.research_assistant.settings import Settings

TOOLS = [{"type": "function", "function": {"name": "calculator", "parameters": {}}}]


def _response(content: str | None = "hi", tool_calls: list[Any] | None = None) -> Any:
    message = SimpleNamespace(role="assistant", content=content, tool_calls=tool_calls)
    usage = SimpleNamespace(prompt_tokens=120, completion_tokens=30)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    captured: dict[str, Any] = {}
    call = SimpleNamespace(
        id="toolu_1",
        function=SimpleNamespace(name="calculator", arguments='{"expression": "1+1"}'),
    )

    async def fake(**kwargs: Any) -> Any:
        captured.update(kwargs)
        return _response(content=None, tool_calls=[call])

    monkeypatch.setattr(litellm, "acompletion", fake)
    monkeypatch.setattr(litellm, "completion_cost", lambda **kw: 0.000027)
    return captured


async def test_converts_tool_calls_usage_and_cost(seen: dict[str, Any]) -> None:
    model = LiteLLMChatModel("anthropic/claude-haiku-5-5", api_key=SecretStr("k"))
    result = await model.complete([{"role": "user", "content": "1+1?"}], TOOLS)
    assert result.message == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "toolu_1",
                "type": "function",
                "function": {"name": "calculator", "arguments": '{"expression": "1+1"}'},
            }
        ],
    }
    assert (result.tokens_in, result.tokens_out) == (120, 30)
    assert result.cost_usd == pytest.approx(0.000027)
    assert result.model == "anthropic/claude-haiku-5-5"


async def test_no_temperature_and_explicit_key(seen: dict[str, Any]) -> None:
    await LiteLLMChatModel("m", api_key=SecretStr("k")).complete([], TOOLS)
    assert "temperature" not in seen
    assert seen["api_key"] == "k"
    assert seen["tools"] == TOOLS


async def test_plain_answer_has_no_tool_calls_key(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(**kwargs: Any) -> Any:
        return _response("The answer is 2.")

    monkeypatch.setattr(litellm, "acompletion", fake)
    monkeypatch.setattr(litellm, "completion_cost", lambda **kw: 0.0)
    result = await LiteLLMChatModel("m").complete([], TOOLS)
    assert result.message == {"role": "assistant", "content": "The answer is 2."}


async def test_unknown_cost_falls_back_to_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(**kwargs: Any) -> Any:
        return _response()

    def boom(**kwargs: Any) -> float:
        raise ValueError("model not mapped")

    monkeypatch.setattr(litellm, "acompletion", fake)
    monkeypatch.setattr(litellm, "completion_cost", boom)
    assert (await LiteLLMChatModel("m").complete([], TOOLS)).cost_usd == 0.0


async def test_provider_error_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "sk-ant-sentinel-123"

    async def fake(**kwargs: Any) -> Any:
        raise RuntimeError(f"401 invalid x-api-key {secret}")

    monkeypatch.setattr(litellm, "acompletion", fake)
    with pytest.raises(LLMError) as info:
        await LiteLLMChatModel("m", api_key=SecretStr(secret)).complete([], TOOLS)
    assert secret not in str(info.value)
    assert "RuntimeError" in str(info.value)
    assert info.value.__cause__ is None


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gemini/gemini-3.5-flash-lite", "gem-key"),
        ("anthropic/claude-haiku-5-5", "ant-key"),
        ("openai/gpt-x", "oa-key"),
        ("mistral/m", None),
        ("unprefixed-model", None),
    ],
)
def test_provider_api_key_follows_model_prefix(model: str, expected: str | None) -> None:
    settings = Settings(_env_file=None).model_copy(
        update={
            "agent_model": model,
            "gemini_api_key": SecretStr("gem-key"),
            "anthropic_api_key": SecretStr("ant-key"),
            "openai_api_key": SecretStr("oa-key"),
        }
    )
    key = provider_api_key(settings, model)
    assert (key.get_secret_value() if key else None) == expected


async def test_get_chat_model_sends_gemini_key_for_gemini(
    seen: dict[str, Any],
) -> None:
    settings = Settings(_env_file=None).model_copy(
        update={
            "agent_model": "gemini/gemini-3.5-flash-lite",
            "gemini_api_key": SecretStr("gem-key"),
            "anthropic_api_key": None,
        }
    )
    await get_chat_model(settings).complete([], TOOLS)
    assert seen["model"] == "gemini/gemini-3.5-flash-lite"
    assert seen["api_key"] == "gem-key"


class _ProviderError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


def _flaky(failures: list[Exception | float]) -> tuple[Any, list[dict[str, Any]]]:
    """Fake acompletion: each item is an exception to raise or seconds to hang; then succeed."""
    calls: list[dict[str, Any]] = []

    async def fake(**kwargs: Any) -> Any:
        calls.append(kwargs)
        if len(calls) <= len(failures):
            step = failures[len(calls) - 1]
            if isinstance(step, Exception):
                raise step
            await asyncio.sleep(step)
        return _response("done")

    return fake, calls


def _model(**kw: Any) -> LiteLLMChatModel:
    return LiteLLMChatModel("gemini/x", call_timeout_s=0.05, backoff_s=0.0, **kw)


@pytest.fixture
def no_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(litellm, "completion_cost", lambda **kw: 0.0)


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
async def test_transient_errors_are_retried(
    monkeypatch: pytest.MonkeyPatch, no_cost: None, status: int
) -> None:
    fake, calls = _flaky([_ProviderError(status)])
    monkeypatch.setattr(litellm, "acompletion", fake)
    result = await _model().complete([], TOOLS)
    assert result.message["content"] == "done"
    assert len(calls) == 2
    assert all(c["num_retries"] == 0 for c in calls)  # we own retries, not LiteLLM


async def test_hung_call_is_cut_off_and_retried(
    monkeypatch: pytest.MonkeyPatch, no_cost: None
) -> None:
    fake, calls = _flaky([5.0])  # hangs far beyond the 0.05 s per-call limit
    monkeypatch.setattr(litellm, "acompletion", fake)
    result = await _model().complete([], TOOLS)
    assert result.message["content"] == "done"
    assert len(calls) == 2


@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_permanent_errors_are_not_retried(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    fake, calls = _flaky([_ProviderError(status)])
    monkeypatch.setattr(litellm, "acompletion", fake)
    with pytest.raises(LLMError, match=f"HTTP {status}"):
        await _model().complete([], TOOLS)
    assert len(calls) == 1


async def test_gives_up_after_all_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    fake, calls = _flaky([_ProviderError(503)] * 5)
    monkeypatch.setattr(litellm, "acompletion", fake)
    with pytest.raises(LLMError, match="after 3 attempts"):
        await _model().complete([], TOOLS)
    assert len(calls) == 3


async def test_timeout_error_message(monkeypatch: pytest.MonkeyPatch) -> None:
    fake, _ = _flaky([5.0, 5.0, 5.0])
    monkeypatch.setattr(litellm, "acompletion", fake)
    with pytest.raises(LLMError, match="TimeoutError"):
        await _model().complete([], TOOLS)


def test_get_chat_model_caps_call_timeout_at_run_timeout() -> None:
    base = Settings(_env_file=None)
    default = get_chat_model(base)
    assert isinstance(default, LiteLLMChatModel)
    assert default.call_timeout_s == 10.0
    short = get_chat_model(base.model_copy(update={"agent_timeout_seconds": 5.0}))
    assert isinstance(short, LiteLLMChatModel)
    assert short.call_timeout_s == 5.0
