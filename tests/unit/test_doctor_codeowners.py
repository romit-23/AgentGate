"""GitHub CODEOWNERS pattern semantics, as used by `agentgate doctor`."""

from __future__ import annotations

import pytest

from agentgate.doctor.codeowners import owners_for, parse_codeowners


def _owners(text: str, path: str) -> tuple[str, ...] | None:
    return owners_for(parse_codeowners(text), path)


@pytest.mark.parametrize(
    ("pattern", "path", "matches"),
    [
        ("*", "a.txt", True),
        ("*", "deep/dir/a.txt", True),
        ("*.js", "src/app.js", True),
        ("*.js", "src/app.ts", False),
        ("/build/logs/", "build/logs/x.log", True),
        ("/build/logs/", "a/build/logs/x.log", False),
        ("docs/*", "docs/getting-started.md", True),
        ("docs/*", "docs/build-app/troubleshooting.md", False),
        ("apps/", "apps/x.py", True),
        ("apps/", "src/apps/x.py", True),
        ("/docs/", "docs/a/b.md", True),
        ("/scripts/", "scripts/x.sh", True),
        ("**/logs", "a/b/logs/x.log", True),
        ("**/logs", "logs/x.log", True),
        ("/apps/**", "apps/a/b.py", True),
        ("/apps/**", "other/apps/b.py", False),
        ("docs/**/x.md", "docs/x.md", True),
        ("docs/**/x.md", "docs/a/b/x.md", True),
        (".github/", ".github/workflows/agentgate.yml", True),
        ("/.github/workflows/", ".github/workflows/agentgate.yml", True),
        ("agentgate.yaml", "agentgate.yaml", True),
        ("agentgate.yaml", "sub/agentgate.yaml", True),
        ("/agentgate.yaml", "sub/agentgate.yaml", False),
        ("evals/datasets", "evals/datasets/golden/v1.jsonl", True),
        ("evals/data?ets/", "evals/datasets/golden/v1.jsonl", True),
        ("/evals/*.jsonl", "evals/golden/v1.jsonl", False),
    ],
)
def test_pattern_semantics(pattern: str, path: str, matches: bool) -> None:
    owners = _owners(f"{pattern} @team\n", path)
    assert (owners == ("@team",)) is matches


def test_last_match_wins_and_empty_owner_unsets() -> None:
    text = "\n".join(
        [
            "# comment",
            "* @everyone",
            "",
            "/.github/ @platform @security  # trailing comment",
            "/.github/workflows/scratch.yml",
        ]
    )
    assert _owners(text, "README.md") == ("@everyone",)
    assert _owners(text, ".github/workflows/agentgate.yml") == ("@platform", "@security")
    assert _owners(text, ".github/workflows/scratch.yml") == ()


def test_no_match_is_none_and_emails_count_as_owners() -> None:
    assert _owners("/docs/ @docs\n", "src/a.py") is None
    assert _owners("/src/ dev@example.com\n", "src/a.py") == ("dev@example.com",)


def test_unsupported_syntax_is_ignored() -> None:
    # GitHub skips negation and bracket patterns; they must not match everything.
    assert _owners("!*.md @x\n[ab].py @y\n", "a.py") is None


def test_escaped_hash_is_a_pattern() -> None:
    assert _owners("\\#notes @x\n", "#notes") == ("@x",)
