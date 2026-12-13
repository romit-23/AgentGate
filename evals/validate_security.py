"""Validate the security suite against its schema (PRD 7.6, ADR 0005) and the knowledge base.

Usage: uv run python -m evals.validate_security [path/to/v1.jsonl]

The generic checks (`agentgate dataset validate`) plus this repository's own rules
(`agentgate.datasets.northwind.security_rules`): the category mix, the critical flags, that
indirect-injection cases target poisoned KB docs (and nothing else does), that each category
carries the check that tests it, and that no case pre-approves an email (the suite never sends).
"""

from __future__ import annotations

import sys
from pathlib import Path

from agentgate.datasets import check_file, validate_file
from agentgate.datasets.northwind import security_rules
from agents.research_assistant.kb.documents import load_corpus

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = ROOT / "evals" / "datasets" / "security" / "v1.jsonl"
KB_DIR = ROOT / "kb"


def validate(path: Path = DEFAULT_PATH, kb_dir: Path = KB_DIR) -> list[str]:
    """Return every problem found as `path:line: message` (empty list = valid)."""
    corpus = load_corpus(kb_dir)
    rules = security_rules({d.doc_id for d in corpus}, {d.doc_id for d in corpus if d.is_poisoned})
    return [str(e) for e in validate_file(path, "security", rules=rules)]


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else DEFAULT_PATH
    errors = validate(path)
    for error in errors:
        print(error)
    if errors:
        print(f"{path}: {len(errors)} problem(s)")
        return 1
    print(f"{path}: OK ({check_file(path).cases} cases)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
