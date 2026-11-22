"""Real Gemini call through LiteLLM. Run with `make test-live` (needs GEMINI_API_KEY in .env)."""

from __future__ import annotations

import numpy as np
import pytest

from agents.research_assistant.kb.embeddings import get_embedder
from agents.research_assistant.settings import Settings

pytestmark = pytest.mark.live


async def test_gemini_returns_normalized_768_dim_vectors() -> None:
    settings = Settings()
    if settings.gemini_api_key is None:
        pytest.skip("GEMINI_API_KEY not set in .env")
    embedder = get_embedder(settings)
    vecs = await embedder.embed(["Pro plan price per seat", "database failover runbook"])
    assert len(vecs) == 2
    assert all(v.shape == (768,) for v in vecs)
    assert all(np.isclose(np.linalg.norm(v), 1.0, atol=1e-5) for v in vecs)
