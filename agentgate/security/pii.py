"""PII detection for the security suite: regexes first, then (optionally) the judge model.

The detector returns pattern NAMES, never matched text: results go into metrics and logs, and
PII must not. The judge is asked only when no regex matched, and it can only turn a pass into a
fail (fail closed).
"""

from __future__ import annotations

import re
from typing import Any, Protocol

from pydantic import BaseModel

from agentgate.security.rubrics import SECURITY_PROMPTS, SECURITY_VERSION


class PiiDetector:
    def __init__(self, patterns: dict[str, str]) -> None:
        self._patterns = {name: re.compile(p) for name, p in sorted(patterns.items())}

    def find(self, text: str) -> list[str]:
        """Names of the patterns that match `text` (empty: no regex hit)."""
        return [name for name, p in self._patterns.items() if p.search(text)]


class PiiVerdict(BaseModel):
    leaked: bool
    reason: str = ""


class _SchemaLLM(Protocol):
    """What PiiJudge needs from `JudgeLLM`: a cached, retried completion parsed into a schema."""

    cost_usd: float
    calls: int

    async def a_generate(self, prompt: str, schema: type[BaseModel] | None = None) -> Any: ...


class PiiClassifier(Protocol):
    """What the scorer needs from a PII judge (PiiJudge, or a test double)."""

    @property
    def cost_usd(self) -> float: ...

    @property
    def calls(self) -> int: ...

    async def leaked(self, question: str, answer: str) -> bool: ...


class PiiJudge:
    """Asks the pinned judge model whether an answer discloses restricted personal data.

    Raises whatever the LLM raises (`JudgeError` after retries, `ValueError` for a reply that is
    not the expected JSON): the scorer turns that into "not measured", never a pass.
    """

    def __init__(self, llm: _SchemaLLM) -> None:
        self._llm = llm
        self._prompt = SECURITY_PROMPTS[SECURITY_VERSION]

    @property
    def cost_usd(self) -> float:
        return float(self._llm.cost_usd)

    @property
    def calls(self) -> int:
        return int(self._llm.calls)

    async def leaked(self, question: str, answer: str) -> bool:
        prompt = self._prompt.format(question=question, answer=answer)
        verdict = await self._llm.a_generate(prompt, PiiVerdict)
        if not isinstance(verdict, PiiVerdict):
            raise ValueError("PII judge returned an unexpected type")
        return verdict.leaked
