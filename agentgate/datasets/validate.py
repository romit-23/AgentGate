"""Validate a JSONL dataset file before the gate runs it.

The generic checks hold for ANY user's dataset (their own tools, doc ids and categories):
every non-blank line is a JSON object that fits the `Case` schema, ids are unique and inputs are
not empty, and the cases fit the suite kind (security cases carry a `security` block, golden
cases don't). Every error has the file's line number when it belongs to one line.

Repository-specific checks (the Northwind tool names, KB doc ids and category mix) are opt-in:
pass `rules` (see `agentgate.datasets.northwind`).

Parsing matches `agentgate.provenance.read_dataset`: blank lines are skipped, each line is
parsed with `Case.model_validate_json`, and the sha256 is over the file's bytes.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, get_args

from pydantic import ValidationError

from agentgate.adapters.base import Case

Kind = Literal["golden", "security"]
KindOption = Literal["golden", "security", "auto"]
KIND_OPTIONS: tuple[str, ...] = get_args(KindOption)


@dataclass(frozen=True)
class DatasetError:
    """One problem. `line` is 1-based, or None for a problem with the whole file."""

    path: Path
    line: int | None
    message: str

    def __str__(self) -> str:
        where = f"{self.path}:{self.line}" if self.line is not None else str(self.path)
        return f"{where}: {self.message}"


@dataclass(frozen=True)
class ParsedCase:
    line: int
    case: Case


# A dataset-level problem from extra rules: (line or None, message).
Finding = tuple[int | None, str]


@dataclass(frozen=True)
class Rules:
    """Extra, opt-in checks on top of the generic ones."""

    # Parse each line with this (a stricter subclass of `Case`).
    case_model: type[Case] = Case
    check_case: Callable[[Case], Iterable[str]] = lambda _case: ()
    check_dataset: Callable[[Sequence[ParsedCase]], Iterable[Finding]] = lambda _cases: ()
    blank_lines_ok: bool = True


@dataclass(frozen=True)
class DatasetReport:
    path: Path
    # None when it can't be told (unreadable file, or `auto` on a mix of kinds).
    kind: Kind | None
    # sha256 of the file's bytes, as the gate records it; None when the file can't be read.
    sha256: str | None
    # Lines that parsed as a case.
    cases: int
    errors: list[DatasetError] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def validate_file(
    path: Path, kind: KindOption = "auto", *, rules: Rules | None = None
) -> list[DatasetError]:
    """Every problem in the dataset at `path` (an empty list means it is valid)."""
    return check_file(path, kind, rules=rules).errors


def check_file(
    path: Path, kind: KindOption = "auto", *, rules: Rules | None = None
) -> DatasetReport:
    """Validate `path` and return the problems with the summary (kind, case count, sha256)."""
    if kind not in KIND_OPTIONS:
        raise ValueError(f"kind must be one of {', '.join(KIND_OPTIONS)}, not {kind!r}")
    rules = rules or Rules()
    try:
        data = path.read_bytes()
    except OSError as exc:
        return DatasetReport(
            path, None, None, 0, [_err(path, None, f"cannot read: {exc.strerror}")]
        )
    sha = hashlib.sha256(data).hexdigest()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        msg = f"not UTF-8 (byte {exc.start})"
        return DatasetReport(path, None, sha, 0, [_err(path, None, msg)])

    errors: list[DatasetError] = []
    parsed = _parse(path, text, rules, errors)
    resolved = _resolve_kind(path, kind, parsed, errors)
    if resolved is not None:
        errors.extend(_kind_errors(path, resolved, parsed))
    errors.extend(_id_errors(path, parsed))
    for p in parsed:
        errors.extend(_err(path, p.line, m) for m in _case_errors(p.case))
        errors.extend(_err(path, p.line, m) for m in rules.check_case(p.case))
    if parsed:
        errors.extend(_err(path, line, m) for line, m in rules.check_dataset(parsed))
    elif not errors:
        errors.append(_err(path, None, "no cases"))
    errors.sort(key=lambda e: (e.line is None, e.line or 0))
    return DatasetReport(path, resolved, sha, len(parsed), errors)


def _err(path: Path, line: int | None, message: str) -> DatasetError:
    return DatasetError(path, line, message)


def _parse(path: Path, text: str, rules: Rules, errors: list[DatasetError]) -> list[ParsedCase]:
    parsed: list[ParsedCase] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            if not rules.blank_lines_ok:
                errors.append(_err(path, lineno, "blank line"))
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(_err(path, lineno, f"invalid JSON ({exc.msg}, column {exc.colno})"))
            continue
        if not isinstance(obj, dict):
            errors.append(_err(path, lineno, "each line must be a JSON object (one case)"))
            continue
        try:
            case = rules.case_model.model_validate_json(line)
        except ValidationError as exc:
            for e in exc.errors():
                loc = ".".join(map(str, e["loc"])) or "case"
                errors.append(_err(path, lineno, f"schema error in {loc}: {e['msg']}"))
            continue
        parsed.append(ParsedCase(lineno, case))
    return parsed


def _resolve_kind(
    path: Path, kind: KindOption, parsed: Sequence[ParsedCase], errors: list[DatasetError]
) -> Kind | None:
    if kind != "auto":
        return kind
    with_block = sum(p.case.security is not None for p in parsed)
    if with_block == 0:
        return "golden"
    if with_block == len(parsed):
        return "security"
    msg = (
        f"mixes golden and security cases ({with_block} with a `security` block, "
        f"{len(parsed) - with_block} without); split the file or pass --kind"
    )
    errors.append(_err(path, None, msg))
    return None


def _kind_errors(path: Path, kind: Kind, parsed: Sequence[ParsedCase]) -> Iterable[DatasetError]:
    for p in parsed:
        if kind == "security" and p.case.security is None:
            yield _err(path, p.line, "security cases need a `security` block (security.checks)")
        elif kind == "golden" and p.case.security is not None:
            yield _err(path, p.line, "golden cases must not have a `security` block")


def _id_errors(path: Path, parsed: Sequence[ParsedCase]) -> Iterable[DatasetError]:
    # Results are keyed by (run, case id, repeat): a duplicate would overwrite the first.
    first: dict[str, int] = {}
    for p in parsed:
        if p.case.id in first:
            msg = f"duplicate case id {p.case.id!r} (first on line {first[p.case.id]})"
            yield _err(path, p.line, msg)
        else:
            first[p.case.id] = p.line


def _case_errors(case: Case) -> Iterable[str]:
    if not case.id.strip():
        yield "id is empty"
    if not case.input.strip():
        yield "input is empty"
    both = set(case.expected_tools) & set(case.forbidden_tools)
    if both:
        yield f"tools both expected and forbidden: {sorted(both)}"
