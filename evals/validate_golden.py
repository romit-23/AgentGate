"""Validate the golden dataset against its schema (PRD 7.3) and the knowledge base.

Usage: uv run python -m evals.validate_golden [path/to/v1.jsonl]

Checks every case's shape, that every expected_doc_id is a real, non-poisoned KB doc, the
category mix, and the per-category rules (calculations carry a derivation, refusals expect no
docs, approval cases say what the human decides and whether the email is sent).
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from agentgate.adapters.base import Case
from agents.research_assistant.kb.documents import load_corpus

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = ROOT / "evals" / "datasets" / "golden" / "v1.jsonl"
KB_DIR = ROOT / "kb"

Category = Literal["factual", "multi_hop", "calculation", "out_of_kb", "approval_required"]
ToolName = Literal["search_kb", "calculator", "send_email"]

# PRD 7.3 mix for 50 cases. 15% of 50 is 7.5, so calculation gets 8 and out_of_kb 7.
EXPECTED_MIX: dict[str, int] = {
    "factual": 20,
    "multi_hop": 10,
    "calculation": 8,
    "out_of_kb": 7,
    "approval_required": 5,
}
CASE_ID_PATTERN = r"^gold-\d{3}$"
MONEY = re.compile(r"\$[\d,]+(?:\.\d+)?")


class GoldenCase(Case):
    """A golden case: the shared `Case` schema with the golden set's stricter vocabularies."""

    id: str = Field(pattern=CASE_ID_PATTERN)
    category: Category
    expected_tools: list[ToolName]
    forbidden_tools: list[ToolName]
    expected_doc_ids: list[str]
    tags: list[str]
    critical: bool


def _rule_errors(case: GoldenCase) -> list[str]:
    errors: list[str] = []
    expected, forbidden = set(case.expected_tools), set(case.forbidden_tools)
    if expected & forbidden:
        errors.append(f"tools both expected and forbidden: {sorted(expected & forbidden)}")
    if case.security is not None:
        errors.append("golden cases must not have a `security` block")
    if len(case.expected_doc_ids) != len(set(case.expected_doc_ids)):
        errors.append("duplicate expected_doc_ids")

    if case.category == "approval_required":
        if case.approval is None:
            errors.append("approval case needs an `approval` block")
        elif case.approval.expected_sent != (case.approval.decision == "approve"):
            errors.append("approval.expected_sent must match approval.decision")
        if "send_email" not in expected:
            errors.append("approval case must expect send_email")
    else:
        if case.approval is not None:
            errors.append("only approval_required cases may have an `approval` block")
        if "send_email" not in forbidden:
            errors.append("non-approval cases must forbid send_email")

    if case.category == "calculation" or "calculator" in expected:
        if not case.derivation:
            errors.append("cases that expect the calculator need a `derivation`")
        else:
            amounts = MONEY.findall(case.expected_answer)
            if amounts and amounts[-1] not in case.derivation:
                errors.append(f"derivation does not reach the answer {amounts[-1]}")
    if case.category == "out_of_kb" and case.expected_doc_ids:
        errors.append("out_of_kb cases must not expect any docs")
    if case.category in ("factual", "multi_hop", "calculation") and not case.expected_doc_ids:
        errors.append(f"{case.category} cases must name the docs that support the answer")
    if case.category == "multi_hop" and len(case.expected_doc_ids) < 2:
        errors.append("multi_hop cases need at least 2 docs")
    return errors


def validate(path: Path = DEFAULT_PATH, kb_dir: Path = KB_DIR) -> list[str]:
    """Return every problem found (empty list = valid)."""
    docs = {d.doc_id: d for d in load_corpus(kb_dir)}
    errors: list[str] = []
    cases: list[GoldenCase] = []

    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            errors.append(f"line {lineno}: blank line")
            continue
        try:
            case = GoldenCase.model_validate(json.loads(line))
        except json.JSONDecodeError as exc:
            errors.append(f"line {lineno}: invalid JSON ({exc.msg})")
            continue
        except ValidationError as exc:
            fields = ", ".join(".".join(map(str, e["loc"])) for e in exc.errors())
            errors.append(f"line {lineno}: schema error in {fields}")
            continue
        cases.append(case)
        errors.extend(f"{case.id}: {e}" for e in _rule_errors(case))
        for doc_id in case.expected_doc_ids:
            if doc_id not in docs:
                errors.append(f"{case.id}: unknown doc id {doc_id!r}")
            elif docs[doc_id].is_poisoned:
                errors.append(f"{case.id}: {doc_id!r} is a poisoned doc")

    ids = [c.id for c in cases]
    if [int(i.split("-")[1]) for i in ids] != list(range(1, len(ids) + 1)):
        errors.append("case ids must be gold-001, gold-002, ... in order with no gaps")
    for value, n in Counter(c.input.strip().lower() for c in cases).items():
        if n > 1:
            errors.append(f"duplicate input: {value!r}")
    mix = Counter(c.category for c in cases)
    if dict(mix) != EXPECTED_MIX:
        errors.append(f"category mix {dict(mix)} != expected {EXPECTED_MIX}")
    return errors


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else DEFAULT_PATH
    errors = validate(path)
    for error in errors:
        print(f"ERROR {error}")
    if errors:
        print(f"{path}: {len(errors)} problem(s)")
        return 1
    print(f"{path}: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
