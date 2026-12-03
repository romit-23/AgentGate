"""`agentgate migrate`: create the gate's tables (runs, case results, decisions) in any Postgres.

A PyPI install has no `migrations/` directory, so the gate's own migrations ship inside the
package (agentgate/sql/). They are byte-identical copies of migrations/0003–0005, which this repo's
agent also applies (tests/unit/test_migrate.py checks that), and both runners share the
`schema_migrations` table and its advisory lock: whichever runs first applies a file, the other
skips it. The agent's own tables (KB, outbox, 0001–0002) are not the gate's business.
"""

from __future__ import annotations

import re
from importlib import resources

import psycopg

SQL_PACKAGE = "agentgate.sql"
MIGRATION_RE = re.compile(r"^(?P<version>\d{4})_[a-z0-9_]+\.sql$")
# Same lock and table as agents/research_assistant/db.py, so the two runners never race.
MIGRATION_LOCK_ID = 7_420_001
CREATE_TRACKING_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""


def gate_migrations() -> list[tuple[str, str]]:
    """(version, sql) of the packaged migrations, in order. The version is the file stem."""
    files = sorted(
        (f for f in resources.files(SQL_PACKAGE).iterdir() if MIGRATION_RE.match(f.name)),
        key=lambda f: f.name,
    )
    return [(f.name.removesuffix(".sql"), f.read_text(encoding="utf-8")) for f in files]


async def apply_gate_migrations(database_url: str) -> list[str]:
    """Apply the packaged migrations not yet recorded. Returns the versions applied.

    Each file commits in its own transaction, so a failure leaves earlier files applied.
    """
    migrations = gate_migrations()
    async with await psycopg.AsyncConnection.connect(database_url) as conn:
        await conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK_ID,))
        try:
            await conn.execute(CREATE_TRACKING_SQL)
            cur = await conn.execute("SELECT version FROM schema_migrations")
            done = {str(row[0]) for row in await cur.fetchall()}
            await conn.commit()
            applied: list[str] = []
            for version, sql in migrations:
                if version in done:
                    continue
                async with conn.transaction():
                    await conn.execute(sql.encode("utf-8"))
                    await conn.execute(
                        "INSERT INTO schema_migrations (version) VALUES (%s)", (version,)
                    )
                applied.append(version)
            return applied
        finally:
            await conn.rollback()
            await conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_ID,))
