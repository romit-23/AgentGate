"""GitHub CODEOWNERS parsing and matching, close enough to GitHub's rules for `doctor`.

GitHub's rules (docs: "About code owners"): the last matching line wins; a line with a pattern
and no owners leaves the path without an owner; `*` and `?` don't cross `/`; `**` does; a
leading `/` (or a `/` inside the pattern) anchors it at the repository root, otherwise it
matches at any depth; a trailing `/` (or a plain name) also covers everything below that
directory; `docs/*` covers only files directly in docs/. Negation (`!`) and `[...]` ranges are
not supported by GitHub, so those lines are skipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

LOCATIONS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")  # GitHub's search order


@dataclass(frozen=True)
class Rule:
    pattern: str
    owners: tuple[str, ...]
    regex: re.Pattern[str]


def _segment(seg: str) -> str:
    out = []
    i = 0
    while i < len(seg):
        ch = seg[i]
        if ch == "\\" and i + 1 < len(seg):
            out.append(re.escape(seg[i + 1]))
            i += 2
            continue
        if ch == "*":
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(ch))
        i += 1
    return "".join(out)


def compile_pattern(pattern: str) -> re.Pattern[str] | None:
    """A regex over repo-relative POSIX paths, or None for syntax GitHub doesn't support."""
    if not pattern or pattern.startswith("!") or "[" in pattern:
        return None
    dir_only = pattern.endswith("/")
    body = pattern.strip("/")
    if not body:
        return None
    anchored = pattern.startswith("/") or "/" in body
    parts = body.split("/")
    out = ""
    for i, seg in enumerate(parts):
        last = i == len(parts) - 1
        if seg == "**":
            out += ".*" if last else "(?:[^/]+/)*"
        else:
            out += _segment(seg) + ("" if last else "/")
    if parts[0] == "**":
        anchored = True  # `**/x` already matches at any depth
    prefix = "" if anchored else "(?:.*/)?"
    last_seg = parts[-1]
    if dir_only:
        suffix = "/.+"
    elif last_seg == "**" or "*" in last_seg or "?" in last_seg:
        suffix = ""  # `docs/*` covers files directly in docs/ only
    else:
        suffix = "(?:/.+)?"  # a plain name may be a file or a directory
    return re.compile(f"^{prefix}{out}{suffix}$")


def _strip_comment(line: str) -> str:
    # `#` starts a comment unless escaped (`\#`).
    out = []
    i = 0
    while i < len(line):
        if line[i] == "\\" and i + 1 < len(line):
            out.append(line[i : i + 2])
            i += 2
            continue
        if line[i] == "#":
            break
        out.append(line[i])
        i += 1
    return "".join(out)


def parse_codeowners(text: str) -> list[Rule]:
    rules: list[Rule] = []
    for raw in text.splitlines():
        line = _strip_comment(raw).strip()
        if not line:
            continue
        pattern, *owners = line.split()
        regex = compile_pattern(pattern)
        if regex is None:
            continue
        valid = tuple(o for o in owners if "@" in o)
        rules.append(Rule(pattern, valid, regex))
    return rules


def owners_for(rules: list[Rule], path: str) -> tuple[str, ...] | None:
    """Owners of `path` (repo-relative, POSIX): None if no line matches, () if explicitly none."""
    match: Rule | None = None
    for rule in rules:
        if rule.regex.match(path):
            match = rule
    return None if match is None else match.owners
