"""The gate's uploader (agentgate/upload.py) and the website's format (web/upload.py) agree.

The website can't import the gate, so its format is a separate copy. These tests fail when the
gate's report or run rows gain or lose a field the website doesn't know: update web/upload.py
(and its privacy reasoning) in the same change.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import pytest

from agentgate.demo import SCENARIOS
from agentgate.upload import build_payload
from tests.unit.upload_samples import demo_decision
from web.upload import FORMAT, MAX_BYTES, Upload

SHA = "a" * 40


def _payload(name: str) -> dict[str, Any]:
    report, runs = demo_decision(name)
    return build_payload(
        report,
        runs,
        pr_number=7,
        head_sha=SHA,
        base_sha="b" * 40,
        run_url="https://github.com/o/r/actions/runs/1",
    )


def _same_instant(a: str, b: str) -> bool:
    return datetime.fromisoformat(a) == datetime.fromisoformat(b)


@pytest.mark.parametrize("name", [s.name for s in SCENARIOS])
def test_every_field_the_gate_sends_is_kept_by_the_website(name: str) -> None:
    payload = _payload(name)
    assert payload["format"] == FORMAT
    upload = Upload.model_validate(payload)
    kept = upload.report.model_dump(mode="json")
    sent = dict(payload["report"])
    assert _same_instant(kept.pop("created_at"), sent.pop("created_at"))
    assert kept == sent  # nothing dropped, nothing invented
    for parsed, raw in zip(upload.runs, payload["runs"], strict=True):
        assert parsed.run.model_dump(mode="json") == raw["run"]
        assert [r.model_dump(mode="json") for r in parsed.rows] == raw["rows"]


def test_error_messages_never_leave_the_runner() -> None:
    report, runs = demo_decision("top-k-1")
    assert any(row.error for run in runs for row in run.rows)  # the sample has some
    text = json.dumps(_payload("top-k-1"))
    assert '"error"' not in text
    for run in runs:
        for row in run.rows:
            if row.error:
                assert row.error not in text


def test_a_realistic_upload_is_well_under_the_size_limit() -> None:
    size = len(json.dumps(_payload("top-k-1")).encode())
    assert size < MAX_BYTES / 5, size  # 450 case-runs: about 180 KB
