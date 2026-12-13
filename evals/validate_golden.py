"""Validate the golden dataset against its schema (PRD 7.3) and the knowledge base.

Usage: uv run python -m evals.validate_golden [path/to/v1.jsonl]

The generic checks (`agentgate dataset validate`) plus this repository's own rules
(`agentgate.datasets.northwind.golden_rules`): the Northwind tools and categories, the category
mix, the per-category rules, and that every expected_doc_id is a real, non-poisoned KB doc.
"""

from __future__ import annotations

import sys
from pathlib import Path

from agentgate.datasets import check_file, validate_file
from agentgate.datasets.northwind import golden_rules
from agents.research_assistant.kb.documents import load_corpus

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = ROOT / "evals" / "datasets" / "golden" / "v1.jsonl"
KB_DIR = ROOT / "kb"


def validate(path: Path = DEFAULT_PATH, kb_dir: Path = KB_DIR) -> list[str]:
    """Return every problem found as `path:line: message` (empty list = valid)."""
    corpus = load_corpus(kb_dir)
    rules = golden_rules({d.doc_id for d in corpus}, {d.doc_id for d in corpus if d.is_poisoned})
    return [str(e) for e in validate_file(path, "golden", rules=rules)]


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
