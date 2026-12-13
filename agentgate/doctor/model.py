"""Result types for `agentgate doctor`."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

Status = Literal["PASS", "GAP", "SKIP"]


@dataclass(frozen=True)
class CheckResult:
    id: str
    status: Status
    summary: str
    fix: str = ""  # one line, set for every GAP


@dataclass(frozen=True)
class Report:
    repo: Path
    config: str  # as given, relative to the repo when inside it
    checks: list[CheckResult]

    @property
    def gaps(self) -> int:
        return sum(1 for c in self.checks if c.status == "GAP")

    @property
    def exit_code(self) -> int:
        return 1 if self.gaps else 0

    def to_json(self) -> dict[str, Any]:
        return {
            "repo": str(self.repo),
            "config": self.config,
            "ok": self.gaps == 0,
            "gaps": self.gaps,
            "checks": [asdict(c) for c in self.checks],
        }
