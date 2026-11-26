"""Text embedders: a LiteLLM-backed provider embedder and a deterministic fake for tests."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from typing import Any, Protocol

import litellm
import numpy as np
import numpy.typing as npt
from pydantic import SecretStr

from agents.research_assistant.settings import Settings, provider_api_key

Vector = npt.NDArray[np.float32]
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_EPS = 1e-12


class EmbeddingError(RuntimeError):
    """The embedding provider failed or returned vectors of the wrong size."""


class Embedder(Protocol):
    dim: int

    @property
    def name(self) -> str:
        """Identifies the embedding model; part of the ingest fingerprint."""
        ...

    async def embed(self, texts: Sequence[str]) -> list[Vector]: ...


def _normalize(vec: npt.ArrayLike) -> Vector:
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    return arr / max(norm, _EPS)


class HashingEmbedder:
    """Deterministic bag-of-words hashing embedder. No network; lexical-overlap similarity."""

    def __init__(self, dim: int = 768) -> None:
        self.dim = dim

    @property
    def name(self) -> str:
        return "hashing-v1"

    def _embed_one(self, text: str) -> Vector:
        vec = np.zeros(self.dim, dtype=np.float32)
        for token in _TOKEN_RE.findall(text.lower()):
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            value = int.from_bytes(digest, "big")
            sign = 1.0 if value & 1 else -1.0
            vec[(value >> 1) % self.dim] += sign
        return _normalize(vec)

    async def embed(self, texts: Sequence[str]) -> list[Vector]:
        return [self._embed_one(t) for t in texts]


class LiteLLMEmbedder:
    def __init__(
        self, model: str, dim: int, batch_size: int = 50, api_key: SecretStr | None = None
    ) -> None:
        self.model = model
        self.dim = dim
        self.batch_size = batch_size
        self._api_key = api_key

    @property
    def name(self) -> str:
        return self.model

    async def _call(self, batch: list[str]) -> Any:
        kwargs: dict[str, Any] = {}
        if self._api_key is not None:
            kwargs["api_key"] = self._api_key.get_secret_value()
        try:
            return await litellm.aembedding(
                model=self.model, input=batch, dimensions=self.dim, num_retries=3, **kwargs
            )
        except Exception as exc:
            # Provider error text can contain request URLs with the API key, so report only the
            # exception type and HTTP status, and drop the cause chain (it would be logged).
            status = getattr(exc, "status_code", None)
            detail = type(exc).__name__ + (f", HTTP {status}" if status else "")
            raise EmbeddingError(f"embedding call to {self.model} failed ({detail})") from None

    async def embed(self, texts: Sequence[str]) -> list[Vector]:
        out: list[Vector] = []
        for start in range(0, len(texts), self.batch_size):
            batch = list(texts[start : start + self.batch_size])
            resp = await self._call(batch)
            items = sorted(resp.data, key=lambda item: item.get("index", 0))
            for item in items:
                raw = item["embedding"]
                if len(raw) != self.dim:
                    raise EmbeddingError(
                        f"{self.model} returned {len(raw)}-dim vector, expected {self.dim}"
                    )
                out.append(_normalize(raw))
        if len(out) != len(texts):
            raise EmbeddingError(f"{self.model} returned {len(out)} vectors for {len(texts)} texts")
        return out


def get_embedder(settings: Settings) -> Embedder:
    return LiteLLMEmbedder(
        model=settings.embedding_model,
        dim=settings.embedding_dim,
        api_key=provider_api_key(settings, settings.embedding_model),
    )
