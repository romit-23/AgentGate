"""Reading repository files as untrusted input: inside the repo, regular files, bounded size."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

MAX_FILE_BYTES = 1_000_000
MAX_NODES = 200_000  # YAML values visited per document (aliases are visited once)

# libyaml's safe loader when available; both build only plain Python types.
_Loader: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class UnreadableError(Exception):
    """The file can't be checked; the message says why (no file content in it)."""


def inside(repo: Path, path: Path) -> str | None:
    """`path` relative to `repo` as POSIX text, or None when it resolves outside the repo."""
    try:
        return path.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        return None


def read_text(repo: Path, path: Path) -> str:
    resolved = path.resolve()
    if inside(repo, resolved) is None:
        raise UnreadableError("points outside the repository")
    if not resolved.is_file():
        raise UnreadableError("not found")
    if resolved.stat().st_size > MAX_FILE_BYTES:
        raise UnreadableError(f"too large (over {MAX_FILE_BYTES // 1_000_000} MB)")
    with resolved.open("rb") as fh:
        data = fh.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise UnreadableError(f"too large (over {MAX_FILE_BYTES // 1_000_000} MB)")
    return data.decode("utf-8", errors="replace")


def load_yaml(text: str) -> Any:
    """Safe YAML only (no tags that build objects). Raises UnreadableError on bad YAML."""
    try:
        return yaml.load(text, Loader=_Loader)  # noqa: S506 - a SafeLoader subclass
    except yaml.YAMLError as exc:
        raise UnreadableError(f"invalid YAML ({type(exc).__name__})") from None
    except RecursionError:
        raise UnreadableError("YAML nested too deeply") from None


def walk(node: Any) -> list[Any]:
    """Every value in a loaded YAML document (keys included), each container once, bounded."""
    seen: set[int] = set()
    out: list[Any] = []
    stack = [node]
    while stack:
        if len(out) >= MAX_NODES:
            raise UnreadableError("YAML document too large")
        cur = stack.pop()
        out.append(cur)
        if isinstance(cur, dict | list):
            if id(cur) in seen:
                continue
            seen.add(id(cur))
            if isinstance(cur, dict):
                for k, v in cur.items():
                    stack.append(k)
                    stack.append(v)
            else:
                stack.extend(cur)
    return out
