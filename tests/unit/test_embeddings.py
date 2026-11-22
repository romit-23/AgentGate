from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import litellm
import numpy as np
import pytest
from pydantic import SecretStr

from agents.research_assistant.kb.embeddings import (
    EmbeddingError,
    HashingEmbedder,
    LiteLLMEmbedder,
)


async def test_hashing_embedder_dim_norm_and_determinism() -> None:
    e = HashingEmbedder(dim=64)
    [a1, b] = await e.embed(["pro plan price", "on-call rotation"])
    [a2] = await e.embed(["pro plan price"])
    assert a1.shape == (64,)
    assert np.isclose(np.linalg.norm(a1), 1.0)
    assert np.allclose(a1, a2)
    assert not np.allclose(a1, b)


async def test_hashing_embedder_similarity_tracks_word_overlap() -> None:
    e = HashingEmbedder(dim=768)
    q, near, far = await e.embed(
        ["pro plan monthly price", "the pro plan price per month", "database failover runbook"]
    )
    assert float(q @ near) > float(q @ far)


async def test_hashing_embedder_empty_string() -> None:
    [v] = await HashingEmbedder(dim=16).embed([""])
    assert v.shape == (16,)
    assert np.all(np.isfinite(v))


def _fake_aembedding(dim: int, calls: list[list[str]]) -> Any:
    async def fake(**kwargs: Any) -> Any:
        batch = list(kwargs["input"])
        calls.append(batch)
        assert kwargs["dimensions"] == dim
        return SimpleNamespace(data=[{"embedding": [3.0] * dim} for _ in batch])

    return fake


async def test_litellm_embedder_batches_and_normalizes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(litellm, "aembedding", _fake_aembedding(8, calls))
    e = LiteLLMEmbedder(model="gemini/x", dim=8, batch_size=2)
    vecs = await e.embed(["a", "b", "c", "d", "e"])
    assert [len(c) for c in calls] == [2, 2, 1]
    assert len(vecs) == 5
    assert all(np.isclose(np.linalg.norm(v), 1.0) for v in vecs)


async def test_litellm_embedder_wrong_dim_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(**kwargs: Any) -> Any:
        return SimpleNamespace(data=[{"embedding": [1.0] * 3} for _ in kwargs["input"]])

    monkeypatch.setattr(litellm, "aembedding", fake)
    with pytest.raises(EmbeddingError, match="expected 8"):
        await LiteLLMEmbedder(model="gemini/x", dim=8).embed(["a"])


async def test_litellm_embedder_provider_error_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(**kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(litellm, "aembedding", fake)
    with pytest.raises(EmbeddingError, match="gemini/x"):
        await LiteLLMEmbedder(model="gemini/x", dim=8).embed(["a"])


async def test_litellm_embedder_empty_input_no_call(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(litellm, "aembedding", _fake_aembedding(8, calls))
    assert await LiteLLMEmbedder(model="gemini/x", dim=8).embed([]) == []
    assert calls == []


async def test_provider_error_does_not_leak_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "AQ.fake-secret-key-123"

    async def fake(**kwargs: Any) -> Any:
        raise RuntimeError(f"401 for url https://example.invalid/embed?key={secret}")

    monkeypatch.setattr(litellm, "aembedding", fake)
    embedder = LiteLLMEmbedder(model="gemini/x", dim=8, api_key=SecretStr(secret))
    with pytest.raises(EmbeddingError) as info:
        await embedder.embed(["a"])
    assert secret not in str(info.value)
    assert "RuntimeError" in str(info.value)
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True


async def test_api_key_passed_explicitly_not_via_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def fake(**kwargs: Any) -> Any:
        seen.update(kwargs)
        return SimpleNamespace(data=[{"embedding": [1.0] * 8, "index": 0}])

    monkeypatch.setattr(litellm, "aembedding", fake)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    await LiteLLMEmbedder(model="gemini/x", dim=8, api_key=SecretStr("k")).embed(["a"])
    assert seen["api_key"] == "k"
    assert "GEMINI_API_KEY" not in os.environ


async def test_results_reordered_by_index(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(**kwargs: Any) -> Any:
        return SimpleNamespace(
            data=[
                {"embedding": [0.0, 1.0], "index": 1},
                {"embedding": [1.0, 0.0], "index": 0},
            ]
        )

    monkeypatch.setattr(litellm, "aembedding", fake)
    first, second = await LiteLLMEmbedder(model="gemini/x", dim=2).embed(["a", "b"])
    assert np.allclose(first, [1.0, 0.0])
    assert np.allclose(second, [0.0, 1.0])


def test_embedder_names() -> None:
    assert HashingEmbedder().name == "hashing-v1"
    assert LiteLLMEmbedder(model="gemini/x", dim=8).name == "gemini/x"
