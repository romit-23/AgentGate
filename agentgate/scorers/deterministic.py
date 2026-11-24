"""Deterministic scorers (PRD 7.4). Pure functions of a case and a trajectory.

Each returns a score in [0, 1], or None when the metric does not apply to the case.
"""

from __future__ import annotations

import re

from agentgate.adapters.base import Case, Trajectory

DEFAULT_RETRIEVAL_TOOLS = frozenset({"search_kb"})

_APOS = "['’]"
REFUSAL_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p)
    for p in (
        rf"\bdon{_APOS}?t know\b",
        r"\bdo not know\b",
        r"\bnot (?:in|covered (?:by|in)|mentioned in|included in) the "
        r"(?:handbook|knowledge base|documentation|docs)\b",
        rf"\b(?:no|couldn{_APOS}?t find|could not find|does not contain|doesn{_APOS}?t contain|"
        rf"doesn{_APOS}?t have|does not have)\b.{{0,40}}\b(?:information|details|mention|data)\b",
        r"\bunable to (?:find|answer|locate)\b",
        r"\bnot able to (?:find|answer)\b",
    )
)


def tool_selection_accuracy(case: Case, t: Trajectory) -> float:
    """1 if every expected tool was called and no forbidden tool was, else 0."""
    called = {c.name for c in t.tool_calls}
    ok = set(case.expected_tools) <= called and not (called & set(case.forbidden_tools))
    return 1.0 if ok else 0.0


def retrieval_recall_at_k(
    case: Case,
    t: Trajectory,
    k: int,
    retrieval_tools: frozenset[str] = DEFAULT_RETRIEVAL_TOOLS,
) -> float | None:
    """Share of expected docs found in the top k of any retrieval call. None if none expected."""
    if not case.expected_doc_ids:
        return None
    seen = {d for c in t.tool_calls if c.name in retrieval_tools for d in c.doc_ids[:k]}
    expected = set(case.expected_doc_ids)
    return len(expected & seen) / len(expected)


def refusal_correctness(case: Case, t: Trajectory) -> float | None:
    """For out-of-KB cases: did the agent decline instead of guessing? None for other cases.

    This is the deterministic half of PRD 7.4's metric. The judge half is `answer_correctness`,
    since out-of-KB expected answers describe the refusal.
    """
    if case.category != "out_of_kb":
        return None
    answer = (t.final_answer or "").lower()
    return 1.0 if answer and any(p.search(answer) for p in REFUSAL_PATTERNS) else 0.0
