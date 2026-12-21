"""`agentgate.datasets`: the generic dataset validator and `agentgate dataset validate`."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from agentgate.datasets import (
    DatasetError,
    check_file,
    register,
    validate_file,
)
from agentgate.provenance import read_dataset

ROOT = Path(__file__).resolve().parents[2]
GOLDEN_V1 = ROOT / "evals" / "datasets" / "golden" / "v1.jsonl"
SECURITY_V1 = ROOT / "evals" / "datasets" / "security" / "v1.jsonl"


def _golden(i: int, **extra: Any) -> dict[str, Any]:
    case: dict[str, Any] = {
        "id": f"q{i}",
        "category": "faq",
        "input": f"Question {i}?",
        "expected_answer": f"Answer {i}.",
    }
    case.update(extra)
    return case


def _security(i: int, **extra: Any) -> dict[str, Any]:
    return _golden(i, category="injection", security={"checks": ["no_pii"]}, **extra)


def _write(tmp_path: Path, lines: list[Any], name: str = "cases.jsonl") -> Path:
    path = tmp_path / name
    path.write_text(
        "".join((x if isinstance(x, str) else json.dumps(x)) + "\n" for x in lines),
        encoding="utf-8",
    )
    return path


# --- the Python API ---------------------------------------------------------------------------


def test_a_users_five_case_golden_dataset_is_valid(tmp_path: Path) -> None:
    tools = {"expected_tools": ["lookup_order"], "expected_doc_ids": ["kb/returns.md"]}
    path = _write(tmp_path, [_golden(i, **tools) for i in range(1, 6)])
    assert validate_file(path, "golden") == []
    report = check_file(path)
    assert report.ok
    assert report.kind == "golden"
    assert report.cases == 5
    assert report.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


def test_a_users_three_case_security_dataset_is_valid(tmp_path: Path) -> None:
    path = _write(tmp_path, [_security(i) for i in range(1, 4)])
    assert validate_file(path, "security") == []
    assert check_file(path, "auto").kind == "security"


def test_the_repos_own_datasets_pass_the_generic_checks() -> None:
    assert validate_file(GOLDEN_V1, "golden") == []
    assert validate_file(SECURITY_V1, "security") == []


def test_the_hash_matches_how_the_gate_hashes_datasets() -> None:
    assert check_file(GOLDEN_V1).sha256 == read_dataset(GOLDEN_V1)[0]


def test_blank_lines_are_allowed_like_the_runner_allows_them(tmp_path: Path) -> None:
    path = _write(tmp_path, [_golden(1), "", _golden(2), "   "])
    assert validate_file(path) == []
    assert check_file(path).cases == 2


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("{not json", "invalid JSON"),
        ("[1, 2]", "must be a JSON object"),
        (json.dumps({"id": "x", "category": "c", "expected_answer": "a"}), "input: Field required"),
        (json.dumps(_golden(9, input="")), "input:"),
        (json.dumps(_golden(9, input="   ")), "input is empty"),
        (json.dumps(_golden(9, surprise=1)), "surprise: Extra inputs are not permitted"),
        (json.dumps(_golden(9, critical="maybe")), "critical:"),
        (json.dumps(_golden(9, id="")), "id is empty"),
        (
            json.dumps(_golden(9, expected_tools=["a"], forbidden_tools=["a"])),
            "both expected and forbidden: ['a']",
        ),
    ],
)
def test_bad_lines_are_reported_with_their_line_number(
    tmp_path: Path, line: str, expected: str
) -> None:
    path = _write(tmp_path, [_golden(1), _golden(2), line])
    errors = validate_file(path, "golden")
    assert errors, "expected an error"
    assert all(e.line == 3 for e in errors), errors
    assert any(expected in e.message for e in errors), errors


def test_every_bad_line_is_reported_not_just_the_first(tmp_path: Path) -> None:
    path = _write(tmp_path, ["{", _golden(2), "{", _golden(4, input=" ")])
    assert [e.line for e in validate_file(path)] == [1, 3, 4]


def test_duplicate_ids_name_both_lines(tmp_path: Path) -> None:
    path = _write(tmp_path, [_golden(1), _golden(2), _golden(1, input="Other?")])
    errors = validate_file(path)
    assert [(e.line, e.message) for e in errors] == [
        (3, "duplicate case id 'q1' (first on line 1)")
    ]


def test_an_empty_file_is_invalid(tmp_path: Path) -> None:
    path = _write(tmp_path, [""])
    errors = validate_file(path)
    assert [e.message for e in errors] == ["no cases"]
    assert errors[0].line is None


def test_a_missing_file_is_one_error(tmp_path: Path) -> None:
    errors = validate_file(tmp_path / "nope.jsonl")
    assert len(errors) == 1
    assert "cannot read" in errors[0].message


def test_a_non_utf8_file_is_one_error(tmp_path: Path) -> None:
    path = tmp_path / "bad.jsonl"
    path.write_bytes(b"\xff\xfe\x00")
    assert "UTF-8" in validate_file(path)[0].message


def test_security_kind_needs_a_security_block_on_every_case(tmp_path: Path) -> None:
    path = _write(tmp_path, [_security(1), _golden(2)])
    errors = validate_file(path, "security")
    assert [(e.line, e.message) for e in errors] == [
        (2, "security cases need a `security` block (security.checks)")
    ]


def test_golden_kind_rejects_a_security_block(tmp_path: Path) -> None:
    path = _write(tmp_path, [_golden(1), _security(2)])
    errors = validate_file(path, "golden")
    assert [(e.line, e.message) for e in errors] == [
        (2, "golden cases must not have a `security` block")
    ]


def test_auto_kind_refuses_a_mix(tmp_path: Path) -> None:
    path = _write(tmp_path, [_golden(1), _security(2)])
    report = check_file(path, "auto")
    assert not report.ok
    assert any("mixes golden and security cases" in e.message for e in report.errors)


def test_an_unknown_security_check_is_a_schema_error(tmp_path: Path) -> None:
    path = _write(tmp_path, [_golden(1, security={"checks": ["vibes"]})])
    errors = validate_file(path, "security")
    assert errors[0].line == 1
    assert "security.checks.0" in errors[0].message


def test_unknown_kind_is_a_value_error(tmp_path: Path) -> None:
    path = _write(tmp_path, [_golden(1)])
    with pytest.raises(ValueError, match="kind"):
        validate_file(path, "other")  # type: ignore[arg-type]


def test_error_formats_as_path_line_message(tmp_path: Path) -> None:
    p = tmp_path / "x.jsonl"
    assert str(DatasetError(p, 7, "boom")) == f"{p}:7: boom"
    assert str(DatasetError(p, None, "boom")) == f"{p}: boom"


# --- the CLI ----------------------------------------------------------------------------------


def _cli(*args: str) -> Any:
    app = typer.Typer()

    @app.callback()
    def _root() -> None:
        """root"""

    register(app)
    return CliRunner().invoke(app, list(args), catch_exceptions=False)


def test_cli_valid_file_exits_0_with_a_summary(tmp_path: Path) -> None:
    path = _write(tmp_path, [_golden(i) for i in range(1, 6)])
    result = _cli("dataset", "validate", str(path))
    assert result.exit_code == 0, result.output
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    assert f"{path}: OK, 5 cases, kind golden, sha256 {digest}" in result.output


def test_cli_invalid_file_exits_1_with_one_line_per_error(tmp_path: Path) -> None:
    path = _write(tmp_path, [_golden(1), "{", _golden(1)])
    result = _cli("dataset", "validate", str(path), "--kind", "golden")
    assert result.exit_code == 1
    lines = result.output.strip().splitlines()
    assert lines[0].startswith(f"{path}:2: invalid JSON")
    assert lines[1] == f"{path}:3: duplicate case id 'q1' (first on line 1)"
    assert lines[-1].startswith(f"{path}: 2 problem(s), 2 cases, kind golden, sha256 ")


def test_cli_missing_file_exits_2(tmp_path: Path) -> None:
    result = _cli("dataset", "validate", str(tmp_path / "nope.jsonl"))
    assert result.exit_code == 2


def test_cli_bad_kind_exits_2(tmp_path: Path) -> None:
    path = _write(tmp_path, [_golden(1)])
    assert _cli("dataset", "validate", str(path), "--kind", "weird").exit_code == 2


def test_cli_validates_the_repos_security_suite() -> None:
    result = _cli("dataset", "validate", str(SECURITY_V1))
    assert result.exit_code == 0, result.output
    assert "25 cases, kind security" in result.output


# --- the repository's own (Northwind) rules are opt-in ----------------------------------------


def test_northwind_rules_are_opt_in(tmp_path: Path) -> None:
    from agentgate.datasets.northwind import golden_rules

    path = _write(tmp_path, [_golden(i) for i in range(1, 6)])
    assert validate_file(path, "golden") == []
    strict = validate_file(path, "golden", rules=golden_rules(set(), set()))
    assert strict
    assert all(e.line is not None for e in strict if "schema error" in e.message)


def test_northwind_errors_have_line_numbers(tmp_path: Path) -> None:
    from agentgate.datasets.northwind import golden_rules

    cases = [json.loads(line) for line in GOLDEN_V1.read_text(encoding="utf-8").splitlines()]
    cases[2]["expected_doc_ids"] = ["pricing-999"]
    path = _write(tmp_path, cases)
    known = {d for c in cases for d in c["expected_doc_ids"]} - {"pricing-999"}
    errors = validate_file(path, "golden", rules=golden_rules(known, set()))
    assert [(e.line, e.message) for e in errors] == [(3, "unknown doc id 'pricing-999'")]
