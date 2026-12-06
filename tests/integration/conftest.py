"""Integration fixtures. Needs the compose Postgres (`make up`).

Tests run against a separate `<db>_test` database so they never wipe the dev KB. Locally an
unreachable Postgres skips them; in CI (`CI=true`) it fails, so a broken service can't pass.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import psycopg
import pytest
from pgvector.psycopg import register_vector_async
from psycopg import AsyncConnection, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pydantic import SecretStr

from agents.research_assistant.db import apply_migrations
from agents.research_assistant.kb.documents import KBDocument, load_corpus
from agents.research_assistant.kb.embeddings import HashingEmbedder
from agents.research_assistant.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.integration


def _test_db_url(base_url: str) -> tuple[str, str, str]:
    """Return (admin_url, test_url, test_db_name) derived from the configured DATABASE_URL."""
    params = conninfo_to_dict(base_url)
    test_db = f"{params.get('dbname', 'agentgate')}_test"
    admin_url = make_conninfo(base_url, dbname="postgres")
    return admin_url, make_conninfo(base_url, dbname=test_db), test_db


@pytest.fixture(scope="session")
def test_settings() -> Settings:
    base = Settings()
    admin_url, test_url, test_db = _test_db_url(base.database_url.get_secret_value())
    try:
        with psycopg.connect(admin_url, autocommit=True, connect_timeout=3) as admin:
            exists = admin.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (test_db,)
            ).fetchone()
            if not exists:
                admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(test_db)))
    except psycopg.OperationalError as exc:
        message = f"Postgres not reachable ({exc.__class__.__name__})"
        if os.environ.get("CI") == "true":
            pytest.fail(message)
        pytest.skip(f"{message}; run `make up` first")
    return base.model_copy(
        update={
            "database_url": SecretStr(test_url),
            "migrations_dir": str(REPO_ROOT / "migrations"),
            # Integration tests never send traces, even if .env has Langfuse keys.
            "langfuse_public_key": None,
            "langfuse_secret_key": None,
        }
    )


@pytest.fixture
async def conn(test_settings: Settings) -> AsyncIterator[AsyncConnection]:
    url = test_settings.database_url.get_secret_value()
    async with await psycopg.AsyncConnection.connect(url) as c:
        await apply_migrations(c, Path(test_settings.migrations_dir))
        await register_vector_async(c)
        yield c


@pytest.fixture
async def empty_kb(conn: AsyncConnection) -> AsyncConnection:
    await conn.execute("TRUNCATE kb_documents, kb_chunks RESTART IDENTITY CASCADE")
    await conn.commit()
    return conn


@pytest.fixture(scope="session")
def corpus() -> list[KBDocument]:
    return load_corpus(REPO_ROOT / "kb")


@pytest.fixture
def embedder() -> HashingEmbedder:
    return HashingEmbedder(dim=768)


WEB_TEST_DB = "agentgate_web_test"


@pytest.fixture
def web_url(test_settings: Settings) -> Iterator[str]:
    """A fresh, empty website database (web/sql/), dropped afterwards."""
    url = test_settings.database_url.get_secret_value()
    admin = make_conninfo(url, dbname="postgres")
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(WEB_TEST_DB)))
        c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(WEB_TEST_DB)))
    yield make_conninfo(url, dbname=WEB_TEST_DB)
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(WEB_TEST_DB))
        )
