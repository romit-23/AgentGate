"""What a result is traceable to: the dataset's content hash and the git commit (CLAUDE.md)."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

from pydantic import ValidationError

from agentgate.adapters.base import Case
from agentgate.config import ConfigError

GIT_TIMEOUT_S = 10
GIT_SHA_ENV = "AGENTGATE_GIT_SHA"  # set at image build time; used only when git is unavailable
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")


def dataset_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_dataset(path: Path) -> tuple[str, list[Case]]:
    """(sha256 of the file, its cases), from ONE read, so the hash describes what actually ran."""
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest(), _parse_cases(path, data.decode("utf-8"))


def load_cases(path: Path) -> list[Case]:
    return read_dataset(path)[1]


def _parse_cases(path: Path, text: str) -> list[Case]:
    cases: list[Case] = []
    seen: set[str] = set()
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = Case.model_validate_json(line)
        except ValidationError as exc:
            fields = ", ".join(".".join(map(str, e["loc"])) or "?" for e in exc.errors())
            raise ConfigError(f"{path}: line {lineno} is not a valid case ({fields})") from None
        if case.id in seen:
            # Results are keyed by (run, case id, repeat): a duplicate would overwrite the first.
            raise ConfigError(f"{path}: line {lineno}: duplicate case id {case.id}")
        seen.add(case.id)
        cases.append(case)
    if not cases:
        raise ConfigError(f"{path}: no cases")
    return cases


def run_git(repo: Path, *args: str, timeout: float = GIT_TIMEOUT_S) -> str | None:
    """stdout of `git <args>` run in `repo`, or None if git failed, timed out or is missing."""
    try:
        # argv list, no shell. Callers pass user-given refs only after rejecting a leading "-".
        proc = subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def git_sha(repo: Path) -> str:
    """HEAD commit, with `-dirty` when the working tree has uncommitted changes."""
    head = run_git(repo, "rev-parse", "HEAD")
    if not head:
        # No git (the container image): the SHA baked in at build time, if any.
        baked = os.environ.get(GIT_SHA_ENV, "").strip().lower()
        return baked if FULL_SHA.fullmatch(baked) else "unknown"
    status = run_git(repo, "status", "--porcelain")
    return head.strip() + ("-dirty" if status else "")
