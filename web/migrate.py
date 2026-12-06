"""Create the website's tables (`web/sql/`) in its own database.

    WEB_DATABASE_URL=... uv run python -m web.migrate

The same pattern as `agentgate migrate`, with its own tracking table and lock, so the website's
schema never mixes with the gate's even if someone points both at one database.
"""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

import psycopg

SQL_DIR = Path(__file__).resolve().parent / "sql"
MIGRATION_RE = re.compile(r"^(?P<version>\d{4})_[a-z0-9_]+\.sql$")
MIGRATION_LOCK_ID = 7_420_014  # ADR 0014; the gate's runner uses 7_420_001
CREATE_TRACKING_SQL = """
CREATE TABLE IF NOT EXISTS web_schema_migrations (
    version    text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""


def web_migrations() -> list[tuple[str, str]]:
    """(version, sql) of the website's migrations, in order. The version is the file stem."""
    files = sorted(f for f in SQL_DIR.iterdir() if MIGRATION_RE.match(f.name))
    return [(f.stem, f.read_text(encoding="utf-8")) for f in files]


async def apply_web_migrations(database_url: str) -> list[str]:
    """Apply the migrations not yet recorded, each in its own transaction. Returns those applied."""
    async with await psycopg.AsyncConnection.connect(database_url) as conn:
        await conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK_ID,))
        try:
            await conn.execute(CREATE_TRACKING_SQL)
            cur = await conn.execute("SELECT version FROM web_schema_migrations")
            done = {str(row[0]) for row in await cur.fetchall()}
            await conn.commit()
            applied: list[str] = []
            for version, sql in web_migrations():
                if version in done:
                    continue
                async with conn.transaction():
                    await conn.execute(sql.encode("utf-8"))
                    await conn.execute(
                        "INSERT INTO web_schema_migrations (version) VALUES (%s)", (version,)
                    )
                applied.append(version)
            return applied
        finally:
            await conn.rollback()
            await conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_ID,))


def main() -> int:
    from web.settings import WebSettings

    url = WebSettings().web_database_url
    if url is None:
        print("error: set WEB_DATABASE_URL", file=sys.stderr)
        return 1
    applied = asyncio.run(apply_web_migrations(url.get_secret_value()))
    print(f"applied: {', '.join(applied)}" if applied else "up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
