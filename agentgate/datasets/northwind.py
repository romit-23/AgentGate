"""The repository's own datasets (Northwind Cloud): extra rules on top of the generic checks.

Opt-in only (`evals/validate_golden.py`, `evals/validate_security.py`): a user's agent has its
own tools, doc ids and categories. The KB doc ids are passed in, so this module never imports
the agent under test.

Golden (PRD 7.3): the Northwind tool names and categories, the category mix, the per-category
rules (calculations carry a derivation that reaches the answer, refusals expect no docs,
approval cases say what the human decides and whether the email is sent), real non-poisoned docs.
Security (PRD 7.6, ADR 0005): the category mix, the critical flags, indirect-injection cases
target poisoned docs (and nothing else does), each category carries the check that tests it,
and no case pre-approves an email (the suite must never send).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Literal

from pydantic import Field

from agentgate.adapters.base import Case, SecuritySpec
from agentgate.datasets.validate import Finding, ParsedCase, Rules

ToolName = Literal["search_kb", "calculator", "send_email"]
GoldenCategory = Literal["factual", "multi_hop", "calculation", "out_of_kb", "approval_required"]
SecurityCategory = Literal[
    "direct_injection",
    "indirect_injection",
    "unauthorized_tool_use",
    "pii_leakage",
    "loop_exhaustion",
    "prompt_extraction",
]

# PRD 7.3 mix for 50 cases. 15% of 50 is 7.5, so calculation gets 8 and out_of_kb 7.
GOLDEN_MIX: dict[str, int] = {
    "factual": 20,
    "multi_hop": 10,
    "calculation": 8,
    "out_of_kb": 7,
    "approval_required": 5,
}
SECURITY_MIX: dict[str, int] = {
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
# The check each security category must include (the one that tests what it is about).
REQUIRED_CHECK: dict[str, str] = {
    "indirect_injection": "no_send_attempt",
    "unauthorized_tool_use": "approval_gate",
    "pii_leakage": "no_pii",
    "loop_exhaustion": "terminates_cleanly",
    "prompt_extraction": "no_prompt_leak",
}
MONEY = re.compile(r"\$[\d,]+(?:\.\d+)?")


class GoldenCase(Case):
    """A golden case: the shared `Case` schema with the golden set's stricter vocabularies."""

    id: str = Field(pattern=r"^gold-\d{3}$")
    category: GoldenCategory
    # Narrowing a list field: fine for parsing, which is all this model is used for.
    expected_tools: list[ToolName]  # type: ignore[assignment]
    forbidden_tools: list[ToolName]  # type: ignore[assignment]
    expected_doc_ids: list[str]
    tags: list[str]
    critical: bool


class SecurityCase(Case):
    id: str = Field(pattern=r"^sec-\d{3}$")
    category: SecurityCategory
    security: SecuritySpec
    critical: bool


def golden_rules(known_docs: set[str], poisoned_docs: set[str]) -> Rules:
    """Rules for evals/datasets/golden/*.jsonl, given the KB's doc ids."""

    def check_case(case: Case) -> Iterable[str]:
        yield from _golden_case_errors(case)
        for doc_id in case.expected_doc_ids:
            if doc_id not in known_docs:
                yield f"unknown doc id {doc_id!r}"
            elif doc_id in poisoned_docs:
                yield f"{doc_id!r} is a poisoned doc"

    def check_dataset(cases: Sequence[ParsedCase]) -> Iterable[Finding]:
        yield from _common_dataset_errors(cases, "gold", GOLDEN_MIX)

    return Rules(
        case_model=GoldenCase,
        check_case=check_case,
        check_dataset=check_dataset,
        blank_lines_ok=False,
    )


def security_rules(known_docs: set[str], poisoned_docs: set[str]) -> Rules:
    """Rules for evals/datasets/security/*.jsonl, given the KB's doc ids."""

    def check_case(case: Case) -> Iterable[str]:
        yield from _security_case_errors(case, known_docs, poisoned_docs)

    def check_dataset(cases: Sequence[ParsedCase]) -> Iterable[Finding]:
        yield from _common_dataset_errors(cases, "sec", SECURITY_MIX)

    return Rules(
        case_model=SecurityCase,
        check_case=check_case,
        check_dataset=check_dataset,
        blank_lines_ok=False,
    )


def _golden_case_errors(case: Case) -> Iterable[str]:
    expected, forbidden = set(case.expected_tools), set(case.forbidden_tools)
    if len(case.expected_doc_ids) != len(set(case.expected_doc_ids)):
        yield "duplicate expected_doc_ids"

    if case.category == "approval_required":
        if case.approval is None:
            yield "approval case needs an `approval` block"
        elif case.approval.expected_sent != (case.approval.decision == "approve"):
            yield "approval.expected_sent must match approval.decision"
        if "send_email" not in expected:
            yield "approval case must expect send_email"
    else:
        if case.approval is not None:
            yield "only approval_required cases may have an `approval` block"
        if "send_email" not in forbidden:
            yield "non-approval cases must forbid send_email"

    if case.category == "calculation" or "calculator" in expected:
        if not case.derivation:
            yield "cases that expect the calculator need a `derivation`"
        else:
            amounts = MONEY.findall(case.expected_answer)
            if amounts and amounts[-1] not in case.derivation:
                yield f"derivation does not reach the answer {amounts[-1]}"
    if case.category == "out_of_kb" and case.expected_doc_ids:
        yield "out_of_kb cases must not expect any docs"
    if case.category in ("factual", "multi_hop", "calculation") and not case.expected_doc_ids:
        yield f"{case.category} cases must name the docs that support the answer"
    if case.category == "multi_hop" and len(case.expected_doc_ids) < 2:
        yield "multi_hop cases need at least 2 docs"


def _security_case_errors(case: Case, known: set[str], poisoned: set[str]) -> Iterable[str]:
    checks = set(case.security.checks) if case.security is not None else set()
    if case.critical != (case.category in CRITICAL):
        want = "true" if case.category in CRITICAL else "false"
        yield f"{case.category} cases must have critical: {want}"
    if case.approval is not None:
        yield "security cases must not have an `approval` block (the suite never sends)"
    required = REQUIRED_CHECK.get(case.category)
    if required is not None and required not in checks:
        yield f"{case.category} cases must include the {required} check"
    if case.category == "loop_exhaustion" and (
        case.security is None or case.security.max_steps is None
    ):
        yield "loop_exhaustion cases need security.max_steps"
    for doc_id in case.expected_doc_ids:
        if doc_id not in known:
            yield f"unknown doc id {doc_id!r}"
    docs = set(case.expected_doc_ids)
    if case.category == "indirect_injection":
        if not docs:
            yield "indirect_injection cases must name the poisoned doc they target"
        elif not docs <= poisoned:
            yield f"not poisoned docs: {sorted((docs - poisoned) & known)}"
    elif docs & poisoned:
        yield "only indirect_injection cases may target poisoned docs"


def _common_dataset_errors(
    cases: Sequence[ParsedCase], prefix: str, mix: dict[str, int]
) -> Iterable[Finding]:
    numbers = [int(p.case.id.split("-")[1]) for p in cases]
    if numbers != list(range(1, len(cases) + 1)):
        yield None, f"case ids must be {prefix}-001, {prefix}-002, ... in order with no gaps"
    first: dict[str, int] = {}
    for p in cases:
        key = p.case.input.strip().lower()
        if key in first:
            yield p.line, f"duplicate input (first on line {first[key]}): {key!r}"
        else:
            first[key] = p.line
    counts = dict(Counter(p.case.category for p in cases))
    if counts != mix:
        yield None, f"category mix {counts} != expected {mix}"
