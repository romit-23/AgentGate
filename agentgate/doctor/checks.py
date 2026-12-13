"""The local checks of `agentgate doctor` and `run_doctor`, which runs them all.

Everything in the repository is untrusted input: files are read with a size cap and only from
inside the repository, YAML is loaded safely, and git runs with argv lists, literal pathspecs and
no fsmonitor. The config is read twice: raw (so the other checks work even when it doesn't
load), and through `load_config` (whose error is reported as the `config` gap).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from agentgate.config import load_config
from agentgate.doctor.codeowners import LOCATIONS, owners_for, parse_codeowners
from agentgate.doctor.files import UnreadableError, inside, load_yaml, read_text
from agentgate.doctor.github import CHECK_ID as REQUIRED_CHECK_ID
from agentgate.doctor.github import required_check
from agentgate.doctor.model import CheckResult, Report
from agentgate.doctor.proc import CommandResult, Runner, git_argv, run_command
from agentgate.doctor.workflows import list_workflows, workflow_runs_gate, workflow_safety
from agentgate.settings import GateSettings

DEFAULT_CONFIG = "agentgate.yaml"
NEW_WORKFLOW_PROBE = ".github/workflows/new-workflow.yml"
_ALIAS_RE = re.compile(r"(?:^|[-:/@_.])latest$")


class _Raw:
    """The config as plain YAML, or why it couldn't be read."""

    def __init__(self, data: dict[str, Any] | None, error: str | None) -> None:
        self.data = data
        self.error = error


def _read_raw(repo: Path, config: Path) -> _Raw:
    try:
        data = load_yaml(read_text(repo, config))
    except UnreadableError as exc:
        return _Raw(None, str(exc))
    if not isinstance(data, dict):
        return _Raw(None, "expected a mapping at the top level")
    return _Raw(data, None)


def check_config(config: Path, shown: str, raw: _Raw) -> CheckResult:
    fix = f"fix {shown} until `agentgate run --config {shown}` accepts it"
    if raw.error is not None:
        return CheckResult("config", "GAP", f"{shown}: {raw.error}", fix)
    # The repository is under test, not this shell: no .env, no JUDGE_MODEL cross-check.
    settings = GateSettings.model_construct(
        judge_model=None, judge_version=None, max_usd_per_gate_run=None
    )
    try:
        load_config(config, settings=settings)
    except Exception as exc:  # any failure to load is the finding itself
        message = str(exc).replace(str(config.resolve().parent) + "/", "")
        return CheckResult("config", "GAP", message[:500], fix)
    return CheckResult("config", "PASS", f"{shown} loads")


def check_judge(raw: _Raw) -> CheckResult:
    if raw.data is None:
        return CheckResult("judge-pinned", "SKIP", "skipped (config not readable)")
    judge = raw.data.get("judge")
    if isinstance(judge, str) and judge.strip().lower() == "none":
        return CheckResult("judge-pinned", "PASS", "judge: none (deterministic scoring)")
    fix = "set judge.model to an exact model id (no 'latest'), judge.version, judge.temperature: 0"
    if not isinstance(judge, dict):
        return CheckResult("judge-pinned", "GAP", "no judge section in the config", fix)
    problems: list[str] = []
    raw_model = judge.get("model")
    model = raw_model.strip() if isinstance(raw_model, str) else ""
    if not model:
        problems.append("judge.model is not set")
    elif _ALIAS_RE.search(model.lower()):
        problems.append(f"judge.model {model[:100]!r} is a moving alias")
    version = judge.get("version")
    if version is None or not str(version).strip():
        problems.append("judge.version is not set")
    temperature = judge.get("temperature", 0)
    if isinstance(temperature, bool) or not isinstance(temperature, int | float) or temperature:
        problems.append("judge.temperature is not 0")
    if problems:
        return CheckResult("judge-pinned", "GAP", "; ".join(problems), fix)
    return CheckResult("judge-pinned", "PASS", f"{model} / {str(version).strip()}, temperature 0")


def _git(git: Runner, repo: Path, *args: str) -> CommandResult:
    return git(git_argv("--literal-pathspecs", *args), repo)


def _dataset_paths(repo: Path, config: Path, raw: dict[str, Any]) -> list[tuple[str, str | None]]:
    """(name as written, repo-relative path or None when outside the repo)."""
    out: list[tuple[str, str | None]] = []
    for key in ("dataset", "security_suite"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            out.append((value.strip(), inside(repo, config.parent / value.strip())))
    return out


def _attr_problems(output: str) -> list[str]:
    fields = output.split("\0")
    problems: list[str] = []
    for i in range(0, len(fields) - 2, 3):
        attr, value = fields[i + 1], fields[i + 2]
        if attr == "text" and value in {"set", "auto"}:
            problems.append("text" if value == "set" else "text=auto")
        elif attr == "eol" and value != "unspecified":
            problems.append(f"eol={value}")
    return problems


def check_datasets(repo: Path, config: Path, raw: _Raw, git: Runner) -> CheckResult:
    if raw.data is None:
        return CheckResult("dataset-stable", "SKIP", "skipped (config not readable)")
    paths = _dataset_paths(repo, config, raw.data)
    if not paths:
        return CheckResult(
            "dataset-stable", "GAP", "no dataset in the config", "set `dataset:` in the config"
        )
    fix = (
        "commit the dataset files and keep line-ending conversion off them "
        "(e.g. `*.jsonl -text` in .gitattributes)"
    )
    problems: list[str] = []
    rels: list[str] = []
    for written, rel in paths:
        if rel is None:
            problems.append(f"{written[:200]}: outside the repository")
        elif not (repo / rel).is_file():
            problems.append(f"{rel}: not found")
        else:
            rels.append(rel)
    try:
        if rels and _git(git, repo, "rev-parse", "--is-inside-work-tree").returncode != 0:
            return CheckResult("dataset-stable", "GAP", "not a git repository", fix)
        for rel in rels:
            if _git(git, repo, "ls-files", "--error-unmatch", "--", rel).returncode != 0:
                problems.append(f"{rel}: not tracked by git")
                continue
            if _git(git, repo, "status", "--porcelain", "--", rel).stdout.strip():
                problems.append(f"{rel}: uncommitted changes")
            attrs = _git(git, repo, "check-attr", "-z", "text", "eol", "--", rel)
            bad = _attr_problems(attrs.stdout) if attrs.returncode == 0 else ["check-attr failed"]
            if bad:
                problems.append(f"{rel}: .gitattributes applies {', '.join(bad)}")
    except FileNotFoundError:
        return CheckResult("dataset-stable", "SKIP", "skipped (git is not installed)")
    except subprocess.TimeoutExpired:
        return CheckResult("dataset-stable", "SKIP", "skipped (git timed out)")
    if problems:
        return CheckResult("dataset-stable", "GAP", "; ".join(problems), fix)
    return CheckResult(
        "dataset-stable", "PASS", f"{', '.join(rels)}: tracked, committed, no eol conversion"
    )


def check_codeowners(
    repo: Path, config_rel: str | None, raw: _Raw, config: Path, workflow_rels: list[str]
) -> CheckResult:
    found = next(
        (loc for loc in LOCATIONS if (repo / loc).is_file() or (repo / loc).is_symlink()), None
    )
    targets = [*workflow_rels, NEW_WORKFLOW_PROBE]
    if config_rel is not None:
        targets.append(config_rel)
    if raw.data is not None:
        targets += [rel for _, rel in _dataset_paths(repo, config, raw.data) if rel is not None]
    targets = list(dict.fromkeys(targets))
    shown_cfg = config_rel or DEFAULT_CONFIG
    fix = f"add owners to CODEOWNERS, e.g. `/.github/ @your-team` and `/{shown_cfg} @your-team`"
    if found is None:
        return CheckResult("codeowners", "GAP", f"no CODEOWNERS file ({', '.join(LOCATIONS)})", fix)
    try:
        rules = parse_codeowners(read_text(repo, repo / found))
    except UnreadableError as exc:
        return CheckResult("codeowners", "GAP", f"{found}: {exc}", fix)
    unowned = [t for t in targets if not owners_for(rules, t)]
    if unowned:
        shown = [
            ".github/workflows/* (new files)" if t == NEW_WORKFLOW_PROBE else t for t in unowned
        ]
        return CheckResult(
            "codeowners", "GAP", f"{found} has no owner for: {', '.join(shown)}", fix
        )
    return CheckResult(
        "codeowners", "PASS", f"{found} covers .github/workflows/, the config and the datasets"
    )


def run_doctor(
    repo: Path,
    config: Path | None = None,
    *,
    gh: Runner = run_command,
    git: Runner = run_command,
    use_gh: bool = True,
) -> Report:
    repo = repo.resolve()
    config_path = config if config is not None else Path(DEFAULT_CONFIG)
    if not config_path.is_absolute():
        config_path = repo / config_path
    config_rel = inside(repo, config_path)
    shown = config_rel if config_rel is not None else str(config_path)

    raw = _read_raw(repo, config_path)
    workflows = list_workflows(repo)
    checks = [
        check_config(config_path, shown, raw),
        check_judge(raw),
        check_datasets(repo, config_path, raw, git),
        check_codeowners(repo, config_rel, raw, config_path, [w.rel for w in workflows]),
        workflow_safety(workflows),
        workflow_runs_gate(repo, workflows),
        required_check(gh, repo)
        if use_gh
        else CheckResult(REQUIRED_CHECK_ID, "SKIP", "skipped (--offline)"),
    ]
    return Report(repo, shown, checks)
