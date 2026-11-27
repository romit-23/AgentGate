"""Materializing agent versions from git refs (real, local temp repos; no network)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from agentgate.config import ConfigError
from agentgate.gate.versions import materialize, resolve_commit

ADAPTER = "agents.research_assistant.adapter:ResearchAssistantAdapter"
ADAPTER_FILE = Path("agents/research_assistant/adapter.py")


def _git(repo: Path, *args: str) -> str:
    # Local git on a temp repo, fixed argv from this file only.
    out = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for var, value in {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    }.items():
        monkeypatch.setenv(var, value)
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "-c", "init.defaultBranch=main", "init", "-q")
    (root / ADAPTER_FILE).parent.mkdir(parents=True)
    (root / ADAPTER_FILE).write_text("# v1\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "v1")
    _git(root, "tag", "v1")
    _git(root, "switch", "-q", "-c", "feature")
    (root / ADAPTER_FILE).write_text("# v2\n")
    _git(root, "commit", "-q", "-am", "v2")
    _git(root, "switch", "-q", "main")
    return root


def _worktrees(repo: Path) -> list[str]:
    out = _git(repo, "worktree", "list", "--porcelain")
    return [line.split(" ", 1)[1] for line in out.splitlines() if line.startswith("worktree ")]


def test_resolve_branch_tag_and_short_sha(repo: Path) -> None:
    main = _git(repo, "rev-parse", "main")
    assert resolve_commit(repo, "main") == main
    assert resolve_commit(repo, "v1") == main
    assert resolve_commit(repo, main[:7]) == main
    assert resolve_commit(repo, "feature") == _git(repo, "rev-parse", "feature")


@pytest.mark.parametrize("ref", ["nope", "-h", "--output=/tmp/x", ""])
def test_unknown_or_option_like_refs_are_rejected(repo: Path, ref: str) -> None:
    with pytest.raises(ConfigError, match="git ref"):
        resolve_commit(repo, ref)


def test_two_refs_get_worktrees_that_are_removed(repo: Path) -> None:
    with materialize(repo, baseline="main", candidate="feature", adapter=ADAPTER) as (b, c):
        assert b.is_worktree and c.is_worktree
        assert b.root != c.root
        assert (b.root / ADAPTER_FILE).read_text() == "# v1\n"
        assert (c.root / ADAPTER_FILE).read_text() == "# v2\n"
        assert b.git_sha == _git(repo, "rev-parse", "main")
        assert (b.label, c.label) == ("main", "feature")
        assert len(_worktrees(repo)) == 3
        roots = (b.root, c.root)
    assert not any(r.exists() for r in roots)
    assert _worktrees(repo) == [str(repo)]


def test_identical_refs_share_one_worktree(repo: Path) -> None:
    with materialize(repo, baseline="main", candidate="v1", adapter=ADAPTER) as (b, c):
        assert b.root == c.root
        assert len(_worktrees(repo)) == 2
    assert _worktrees(repo) == [str(repo)]


def test_candidate_directory_is_used_as_is(repo: Path) -> None:
    (repo / "untracked.txt").write_text("x")
    with materialize(repo, baseline="main", candidate=str(repo), adapter=ADAPTER) as (b, c):
        assert not c.is_worktree
        assert c.root == repo.resolve()
        assert c.git_sha.endswith("-dirty")
        assert b.is_worktree


def test_baseline_must_be_a_ref(repo: Path) -> None:
    with (
        pytest.raises(ConfigError, match="--baseline must be a git ref"),
        materialize(repo, baseline=str(repo), candidate="main", adapter=ADAPTER),
    ):
        pass


def test_ref_without_the_adapter_is_rejected(repo: Path) -> None:
    _git(repo, "switch", "-q", "--orphan", "empty")
    (repo / "README").write_text("nothing\n")
    _git(repo, "add", "README")
    _git(repo, "commit", "-q", "-m", "empty")
    _git(repo, "switch", "-q", "main")
    with (
        pytest.raises(ConfigError, match="refs before Milestone 3"),
        materialize(repo, baseline="main", candidate="empty", adapter=ADAPTER),
    ):
        pass
    assert _worktrees(repo) == [str(repo)]


def test_cleanup_happens_when_the_body_raises(repo: Path) -> None:
    roots: list[Path] = []
    with (
        pytest.raises(RuntimeError, match="boom"),
        materialize(repo, baseline="main", candidate="feature", adapter=ADAPTER) as (b, c),
    ):
        roots += [b.root, c.root]
        raise RuntimeError("boom")
    assert not any(r.exists() for r in roots)
    assert _worktrees(repo) == [str(repo)]


def test_not_a_git_repo(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="unknown git ref"):
        resolve_commit(tmp_path, "main")
