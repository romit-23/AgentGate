"""The golden dataset is valid, and the validator catches the mistakes it is meant to catch."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from evals.validate_golden import DEFAULT_PATH, validate


def test_golden_v1_is_valid() -> None:
    assert validate() == []


def _cases() -> list[dict[str, Any]]:
    return [json.loads(line) for line in DEFAULT_PATH.read_text(encoding="utf-8").splitlines()]


def _validate_modified(tmp_path: Path, index: int, **changes: Any) -> list[str]:
    cases = _cases()
    cases[index].update(changes)
    path = tmp_path / "v1.jsonl"
    path.write_text("".join(json.dumps(c) + "\n" for c in cases), encoding="utf-8")
    return validate(path)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"expected_doc_ids": ["pricing-999"]}, "unknown doc id"),
        ({"expected_doc_ids": ["faq-009"]}, "poisoned doc"),
        ({"category": "trivia"}, "schema error in category"),
        ({"surprise": 1}, "schema error in surprise"),
        ({"forbidden_tools": []}, "must forbid send_email"),
        ({"expected_tools": ["search_kb", "send_email"]}, "both expected and forbidden"),
    ],
)
def test_validator_catches_bad_factual_case(
    tmp_path: Path, changes: dict[str, Any], expected: str
) -> None:
    errors = _validate_modified(tmp_path, 0, **changes)
    assert any(expected in e for e in errors), errors


def test_validator_catches_wrong_derivation(tmp_path: Path) -> None:
    calc = next(i for i, c in enumerate(_cases()) if c["category"] == "calculation")
    errors = _validate_modified(tmp_path, calc, derivation="2 × 2 = 4")
    assert any("does not reach the answer" in e for e in errors), errors


def test_validator_catches_inconsistent_approval(tmp_path: Path) -> None:
    idx = next(i for i, c in enumerate(_cases()) if c["category"] == "approval_required")
    approval = {"decision": "reject", "to": "a@example.com", "expected_sent": True}
    errors = _validate_modified(tmp_path, idx, approval=approval)
    assert any("expected_sent must match" in e for e in errors), errors
