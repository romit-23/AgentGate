"""Materialize the two agent versions a gate run compares.

A git ref becomes a detached `git worktree` in a temp directory, so its agent code (prompts,
tools, settings defaults) can be imported by a scoring worker without touching the user's
checkout. Identical commits share one worktree. A candidate may also be a directory (`.` for the
working tree, uncommitted changes included); a baseline must be a commit, so it is reproducible.
Worktrees are always removed on exit, including on errors and Ctrl-C.
"""

from __future__ import annotations

import contextlib
import logging
import shutil
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from agentgate.config import HTTP_ADAPTER, ConfigError
from agentgate.provenance import git_sha, run_git

logger = logging.getLogger(__name__)

WORKTREE_TIMEOUT_S = 120.0


@dataclass(frozen=True)
class Materialized:
    label: str  # what the user typed
    root: Path  # directory whose `agents/` package the worker imports
    git_sha: str  # resolved commit; a directory candidate gets git_sha(dir), maybe `-dirty`
    is_worktree: bool


def resolve_commit(repo: Path, ref: str) -> str:
    """Full SHA of the commit `ref` names. A leading "-" is rejected (never parsed as an option)."""
    if not ref or ref.startswith("-"):
        raise ConfigError(f"not a git ref: {ref!r}")
    out = run_git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if not out or not out.strip():
        raise ConfigError(f"unknown git ref {ref!r}")
    return out.strip()


def _adapter_file(adapter: str) -> Path:
    module = adapter.partition(":")[0]
    return Path(*module.split(".")).with_suffix(".py")


def _check_adapter(m: Materialized, adapter: str) -> None:
    if adapter == HTTP_ADAPTER:
        # The adapter ships with agentgate; the agent's own code is the version's tree, started
        # there by agent.http.command and hashed through agent.http.code_paths.
        return
    rel = _adapter_file(adapter)
    if not (m.root / rel).is_file():
        raise ConfigError(
            f"{m.label} ({m.git_sha[:7]}) has no {rel}: refs before Milestone 3 can't be scored"
        )


def _remove(repo: Path, path: Path) -> None:
    if run_git(repo, "worktree", "remove", "--force", str(path)) is None:
        logger.warning("gate.worktree_remove_failed", extra={"path": str(path)})
        shutil.rmtree(path, ignore_errors=True)


@contextlib.contextmanager
def materialize(
    repo: Path, *, baseline: str, candidate: str, adapter: str
) -> Iterator[tuple[Materialized, Materialized]]:
    if Path(baseline).is_dir():
        raise ConfigError("--baseline must be a git ref (a directory can't be reproduced)")
    tmp = Path(tempfile.mkdtemp(prefix="agentgate-wt-"))
    by_sha: dict[str, Path] = {}
    try:

        def worktree(ref: str) -> Materialized:
            sha = resolve_commit(repo, ref)
            if sha not in by_sha:
                path = tmp / sha[:12]
                added = run_git(
                    repo,
                    "worktree",
                    "add",
                    "--detach",
                    "--quiet",
                    str(path),
                    sha,
                    timeout=WORKTREE_TIMEOUT_S,
                )
                if added is None:
                    raise ConfigError(f"git worktree add failed for {ref!r}")
                by_sha[sha] = path
            return Materialized(label=ref, root=by_sha[sha], git_sha=sha, is_worktree=True)

        base = worktree(baseline)
        if Path(candidate).is_dir():
            root = Path(candidate).resolve()
            cand = Materialized(
                label=candidate, root=root, git_sha=git_sha(root), is_worktree=False
            )
        else:
            cand = worktree(candidate)
        for m in (base, cand):
            _check_adapter(m, adapter)
        yield base, cand
    finally:
        for path in by_sha.values():
            _remove(repo, path)
        run_git(repo, "worktree", "prune")
        shutil.rmtree(tmp, ignore_errors=True)
