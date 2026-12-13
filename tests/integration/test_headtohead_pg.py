"""`agentgate edge-test` reads stored runs through a read-only connection."""

from __future__ import annotations

import uuid

import psycopg
import pytest
from psycopg import AsyncConnection

from agentgate.store import open_store
from agentgate.validation import headtohead as h2h
from agents.research_assistant.settings import Settings
from tests.integration.test_gate_store import FP, _run

pytestmark = pytest.mark.integration


async def test_loads_the_version_with_most_runs_read_only(
    conn: AsyncConnection, test_settings: Settings
) -> None:
    url = test_settings.database_url.get_secret_value()
    golden, security = uuid.uuid4().hex * 2, uuid.uuid4().hex * 2
    vid, other = f"v-{uuid.uuid4().hex[:12]}", f"v-{uuid.uuid4().hex[:12]}"
    async with open_store(url) as store:
        first = await _run(store, vid, golden)
        sec = await _run(store, vid, security, dataset_name="security/v1")
        second = await _run(store, vid, golden)
        await _run(store, vid, golden, status="failed")
        await _run(store, vid, golden, case_limit=1, run_case_count=1)
        await _run(store, other, golden)

    runs = await h2h.load_db_runs(
        url, dataset_id=golden, security_dataset_id=security, judge_fingerprint=FP, version=None
    )
    assert [r.run.run_id for r in runs] == [first, sec, second]
    chosen, pairs = h2h.select_runs(
        runs,
        dataset_id=golden,
        security_dataset_id=security,
        judge_fingerprint=FP,
        version=None,
    )
    assert chosen == vid
    assert [(p.golden.run.run_id, p.security and p.security.run.run_id) for p in pairs] == [
        (first, sec),
        (second, None),
    ]
    only_other = await h2h.load_db_runs(
        url, dataset_id=golden, security_dataset_id=None, judge_fingerprint=FP, version=other
    )
    assert len(only_other) == 1

    async with h2h.read_only_pool(url) as pool, pool.connection() as c:
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            await c.execute("CREATE TABLE edge_test_must_not_exist (x int)")
