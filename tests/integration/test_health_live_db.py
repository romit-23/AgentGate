from __future__ import annotations

import httpx
import pytest

from agents.research_assistant.settings import Settings
from app.main import create_app

pytestmark = pytest.mark.integration


async def test_health_with_real_db(test_settings: Settings) -> None:
    app = create_app(settings=test_settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "db": "ok"}
