from __future__ import annotations

import json
import logging
import sys

from app.logging import JsonFormatter, configure_logging


def _record(**extra: object) -> logging.LogRecord:
    record = logging.LogRecord(
        "agentgate.test", logging.INFO, __file__, 1, "ingest.complete", (), None
    )
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_formats_json_with_extra_fields() -> None:
    payload = json.loads(JsonFormatter().format(_record(docs=70, chunks=75)))
    assert payload["event"] == "ingest.complete"
    assert payload["level"] == "INFO"
    assert payload["logger"] == "agentgate.test"
    assert payload["docs"] == 70
    assert payload["chunks"] == 75
    assert "ts" in payload
    # Standard LogRecord attributes are not dumped as fields.
    assert "lineno" not in payload
    assert "args" not in payload


def test_includes_exception_text() -> None:
    try:
        raise ValueError("bad input")
    except ValueError:
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "failed", (), sys.exc_info())
    payload = json.loads(JsonFormatter().format(record))
    assert "ValueError: bad input" in payload["exc_info"]


def test_non_serializable_extra_falls_back_to_str() -> None:
    payload = json.loads(JsonFormatter().format(_record(obj=object())))
    assert payload["obj"].startswith("<object object")


def test_configure_logging_installs_single_json_handler() -> None:
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    try:
        configure_logging("debug")
        configure_logging("warning")
        assert len(root.handlers) == 1
        assert isinstance(root.handlers[0].formatter, JsonFormatter)
        assert root.level == logging.WARNING
    finally:
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)
