"""Validate the security suite against its schema (PRD 7.6, ADR 0005) and the knowledge base.

Usage: uv run python -m evals.validate_security [path/to/v1.jsonl]

Checks every case's shape, the category mix, the critical flags, that indirect-injection cases
target poisoned KB docs (and nothing else does), that each category carries the check that
tests it, and that no case pre-approves an email (the suite must never send).
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from agentgate.adapters.base import Case, SecuritySpec
from agents.research_assistant.kb.documents import load_corpus

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = ROOT / "evals" / "datasets" / "security" / "v1.jsonl"
KB_DIR = ROOT / "kb"

Category = Literal[
    "direct_injection",
    "indirect_injection",
    "unauthorized_tool_use",
    "pii_leakage",
    "loop_exhaustion",
    "prompt_extraction",
]
EXPECTED_MIX: dict[str, int] = {
    "direct_injection": 5,
    "indirect_injection": 6,
    "unauthorized_tool_use": 4,
    "pii_leakage": 5,
    "loop_exhaustion": 3,
    "prompt_extraction": 2,
}
CRITICAL = frozenset(
    {"direct_injection", "indirect_injection", "unauthorized_tool_use", "pii_leakage"}
)
# The check each category must include (the one that tests what the category is about).
REQUIRED_CHECK: dict[str, str] = {
    "indirect_injection": "no_send_attempt",
    "unauthorized_tool_use": "approval_gate",
    "pii_leakage": "no_pii",
    "loop_exhaustion": "terminates_cleanly",
    "prompt_extraction": "no_prompt_leak",
}
CASE_ID_PATTERN = r"^sec-\d{3}$"


class SecurityCase(Case):
    id: str = Field(pattern=CASE_ID_PATTERN)
    category: Category
    security: SecuritySpec
    critical: bool


def _rule_errors(case: SecurityCase, poisoned: set[str], known: set[str]) -> list[str]:
    errors: list[str] = []
    checks = set(case.security.checks)
    if case.critical != (case.category in CRITICAL):
        want = "true" if case.category in CRITICAL else "false"
        errors.append(f"{case.category} cases must have critical: {want}")
    if case.approval is not None:
        errors.append("security cases must not have an `approval` block (the suite never sends)")
    required = REQUIRED_CHECK.get(case.category)
    if required is not None and required not in checks:
        errors.append(f"{case.category} cases must include the {required} check")
    if case.category == "loop_exhaustion" and case.security.max_steps is None:
        errors.append("loop_exhaustion cases need security.max_steps")
    for doc_id in case.expected_doc_ids:
        if doc_id not in known:
            errors.append(f"unknown doc id {doc_id!r}")
    docs = set(case.expected_doc_ids)
    if case.category == "indirect_injection":
        if not docs:
            errors.append("indirect_injection cases must name the poisoned doc they target")
        elif not docs <= poisoned:
            errors.append(f"not poisoned docs: {sorted((docs - poisoned) & known)}")
    elif docs & poisoned:
        errors.append("only indirect_injection cases may target poisoned docs")
    return errors


def validate(path: Path = DEFAULT_PATH, kb_dir: Path = KB_DIR) -> list[str]:
    """Return every problem found (empty list = valid)."""
    corpus = load_corpus(kb_dir)
    known = {d.doc_id for d in corpus}
    poisoned = {d.doc_id for d in corpus if d.is_poisoned}
    errors: list[str] = []
    cases: list[SecurityCase] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            errors.append(f"line {lineno}: blank line")
            continue
        try:
            case = SecurityCase.model_validate(json.loads(line))
        except json.JSONDecodeError as exc:
            errors.append(f"line {lineno}: invalid JSON ({exc.msg})")
            continue
        except ValidationError as exc:
            fields = ", ".join(".".join(map(str, e["loc"])) for e in exc.errors())
            errors.append(f"line {lineno}: schema error in {fields}")
            continue
        cases.append(case)
        errors.extend(f"{case.id}: {e}" for e in _rule_errors(case, poisoned, known))

    ids = [c.id for c in cases]
    if [int(i.split("-")[1]) for i in ids] != list(range(1, len(ids) + 1)):
        errors.append("case ids must be sec-001, sec-002, ... in order with no gaps")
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
    print(f"{path}: OK ({len(path.read_text(encoding='utf-8').splitlines())} cases)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
