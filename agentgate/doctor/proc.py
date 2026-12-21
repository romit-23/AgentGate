"""Running `git` and `gh` for `doctor`: argv lists, no shell, a timeout, bounded output."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

TIMEOUT_S = 20.0
MAX_OUTPUT = 2_000_000  # characters kept from stdout / stderr


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


# (argv, cwd) -> result. Raises FileNotFoundError when the program is missing and
# subprocess.TimeoutExpired on a timeout; tests pass fakes.
Runner = Callable[[Sequence[str], Path], CommandResult]


def run_command(argv: Sequence[str], cwd: Path) -> CommandResult:
    env = dict(os.environ)
    env.update(
        {
            "GIT_OPTIONAL_LOCKS": "0",  # `git status` must not write the index
            "GIT_TERMINAL_PROMPT": "0",
            "GH_PROMPT_DISABLED": "1",
            "GH_NO_UPDATE_NOTIFIER": "1",
            "NO_COLOR": "1",
        }
    )
    proc = subprocess.run(  # noqa: S603 - argv list, no shell, fixed programs
        list(argv),
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_S,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    return CommandResult(proc.returncode, proc.stdout[:MAX_OUTPUT], proc.stderr[:MAX_OUTPUT])


def git_argv(*args: str) -> list[str]:
    # A repository's own config could name an fsmonitor program; never run it.
    return ["git", "-c", "core.fsmonitor=false", *args]
