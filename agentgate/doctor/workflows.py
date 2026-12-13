"""Workflow checks: unsafe `pull_request_target`, and whether any workflow runs the gate.

`pull_request_target` runs with the base repository's secrets and a write token, on events from
forks. Exposing secrets to it, or checking out the PR's head in it, lets a fork's code run with
those secrets ("pwn request"). The checks read the parsed YAML, so comments don't count.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agentgate.doctor.files import UnreadableError, load_yaml, read_text, walk
from agentgate.doctor.model import CheckResult

MAX_WORKFLOWS = 200
_SECRETS_RE = re.compile(r"\$\{\{[^}]*\bsecrets\b")
_HEAD_RE = re.compile(
    r"github\.event\.pull_request\.head\.(?:sha|ref)|github\.head_ref|GITHUB_HEAD_REF|refs/pull/"
)
_GIT_FETCH_RE = re.compile(r"\bgit\b[^\n]*\b(?:fetch|checkout|switch|pull|worktree)\b")
_GH_PR_CHECKOUT_RE = re.compile(r"\bgh\s+pr\s+checkout\b")
GATE_CMD_RE = re.compile(r"\bagentgate\s+(?:run|ci-publish)\b")


@dataclass
class Workflow:
    rel: str
    data: dict[Any, Any] | None = None
    error: str | None = None
    values: list[Any] = field(default_factory=list)


def list_workflows(repo: Path) -> list[Workflow]:
    wf_dir = repo / ".github" / "workflows"
    if not wf_dir.is_dir():
        return []
    paths = sorted(p for p in wf_dir.iterdir() if p.suffix in {".yml", ".yaml"} and not p.is_dir())
    out: list[Workflow] = []
    for path in paths[:MAX_WORKFLOWS]:
        rel = f".github/workflows/{path.name}"
        try:
            data = load_yaml(read_text(repo, path))
            if not isinstance(data, dict):
                raise UnreadableError("not a mapping")
            out.append(Workflow(rel, data, values=walk(data)))
        except UnreadableError as exc:
            out.append(Workflow(rel, error=str(exc)))
    return out


def triggers(data: dict[Any, Any]) -> set[str]:
    # YAML 1.1 reads the bare key `on` as the boolean True.
    on = data["on"] if "on" in data else data.get(True)
    if isinstance(on, str):
        return {on}
    if isinstance(on, list):
        return {t for t in on if isinstance(t, str)}
    if isinstance(on, dict):
        return {t for t in on if isinstance(t, str)}
    return set()


def _steps(data: dict[str, Any]) -> list[dict[str, Any]]:
    jobs = data.get("jobs")
    if not isinstance(jobs, dict):
        return []
    steps: list[dict[str, Any]] = []
    for job in jobs.values():
        if isinstance(job, dict) and isinstance(job.get("steps"), list):
            steps.extend(s for s in job["steps"] if isinstance(s, dict))
    return steps


def _jobs(data: dict[str, Any]) -> list[dict[str, Any]]:
    jobs = data.get("jobs")
    return [j for j in jobs.values() if isinstance(j, dict)] if isinstance(jobs, dict) else []


def _uses_secrets(wf: Workflow) -> bool:
    data = wf.data or {}
    if any(isinstance(v, str) and _SECRETS_RE.search(v) for v in wf.values):
        return True
    return any("secrets" in job for job in _jobs(data))  # reusable workflow call


def _checks_out_head(wf: Workflow) -> bool:
    data = wf.data or {}
    for step in _steps(data):
        uses = step.get("uses")
        with_ = step.get("with")
        if isinstance(uses, str) and uses.lower().startswith("actions/checkout"):
            refs = [with_.get("ref"), with_.get("repository")] if isinstance(with_, dict) else []
            if any(isinstance(r, str) and _HEAD_RE.search(r) for r in refs):
                return True
        run = step.get("run")
        if isinstance(run, str) and (
            _GH_PR_CHECKOUT_RE.search(run) or (_HEAD_RE.search(run) and _GIT_FETCH_RE.search(run))
        ):
            return True
    return False


def workflow_safety(workflows: list[Workflow]) -> CheckResult:
    problems: list[str] = []
    for wf in workflows:
        if wf.data is None:
            problems.append(f"{wf.rel}: can't check ({wf.error})")
            continue
        if "pull_request_target" not in triggers(wf.data):
            continue
        if _uses_secrets(wf):
            problems.append(f"{wf.rel}: pull_request_target with secrets")
        if _checks_out_head(wf):
            problems.append(f"{wf.rel}: pull_request_target checks out the PR head")
    if not problems:
        n = len(workflows)
        return CheckResult(
            "workflow-safety", "PASS", f"{n} workflow(s), no unsafe pull_request_target"
        )
    return CheckResult(
        "workflow-safety",
        "GAP",
        "; ".join(problems),
        "use `pull_request` for anything that runs PR code or needs secrets "
        "(AgentGate's workflow runs on pull_request from the base checkout)",
    )


def _local_action_runs_gate(repo: Path, uses: str) -> bool:
    base = repo / uses[2:].split("@", 1)[0]
    for name in ("action.yml", "action.yaml"):
        try:
            text = read_text(repo, base / name)
        except UnreadableError:
            continue
        if GATE_CMD_RE.search(text):
            return True
    return False


def _runs_gate(repo: Path, wf: Workflow) -> bool:
    data = wf.data or {}
    candidates: list[dict[str, Any]] = [*_jobs(data), *_steps(data)]
    for item in candidates:
        uses = item.get("uses")
        if isinstance(uses, str):
            if "agentgate" in uses.lower():
                return True
            if uses.startswith("./") and _local_action_runs_gate(repo, uses):
                return True
        run = item.get("run")
        if isinstance(run, str) and GATE_CMD_RE.search(run):
            return True
    return False


def workflow_runs_gate(repo: Path, workflows: list[Workflow]) -> CheckResult:
    found = [wf.rel for wf in workflows if wf.data is not None and _runs_gate(repo, wf)]
    if found:
        return CheckResult("workflow-runs-gate", "PASS", f"the gate runs in {', '.join(found)}")
    return CheckResult(
        "workflow-runs-gate",
        "GAP",
        "no workflow in .github/workflows runs AgentGate",
        "add a workflow on `pull_request` with `uses: romit-23/agentgate-action@v0` "
        "(see the README's quick start)",
    )
