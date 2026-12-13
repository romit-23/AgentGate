"""Is the AgentGate check required on the default branch? Read-only `gh` calls only.

Two sources: classic branch protection (needs admin to read; GitHub answers 404 or 403
otherwise) and repository rulesets (`rules/branches/{branch}`, readable with read access).
Anything we can't read is a SKIP with the reason, never a GAP. A GAP means GitHub told us the
rules and AgentGate is not among the required checks.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import quote

from agentgate.doctor.model import CheckResult
from agentgate.doctor.proc import Runner

CHECK_ID = "required-check"
CHECK_NAME = "AgentGate"
_FIX = (
    f"require the '{CHECK_NAME}' status check on the default branch (Settings > Rules > "
    "Rulesets, or Branches > branch protection > Require status checks)"
)
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class _Skip(Exception):
    pass


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def _http_status(stderr: str) -> str:
    m = re.search(r"HTTP (\d{3})", stderr)
    return m.group(1) if m else "error"


def _call(gh: Runner, cwd: Path, *args: str) -> tuple[int, str, str]:
    try:
        result = gh(["gh", *args], cwd)
    except FileNotFoundError:
        raise _Skip("gh is not installed") from None
    except subprocess.TimeoutExpired:
        raise _Skip(f"`gh {args[0]}` timed out") from None
    except OSError as exc:
        raise _Skip(f"could not run gh ({type(exc).__name__})") from None
    return result.returncode, result.stdout, result.stderr


def _contexts_from_protection(body: Any) -> set[str]:
    if not isinstance(body, dict):
        raise _Skip("unexpected branch protection response")
    rsc = body.get("required_status_checks")
    if not isinstance(rsc, dict):
        return set()
    names = {c for c in rsc.get("contexts") or [] if isinstance(c, str)}
    names |= {
        c["context"]
        for c in rsc.get("checks") or []
        if isinstance(c, dict) and isinstance(c.get("context"), str)
    }
    return names


def _contexts_from_rules(body: Any) -> set[str]:
    if not isinstance(body, list):
        raise _Skip("unexpected rulesets response")
    names: set[str] = set()
    for rule in body:
        if not isinstance(rule, dict) or rule.get("type") != "required_status_checks":
            continue
        params = rule.get("parameters")
        checks = params.get("required_status_checks") if isinstance(params, dict) else None
        for c in checks or []:
            if isinstance(c, dict) and isinstance(c.get("context"), str):
                names.add(c["context"])
    return names


def required_check(gh: Runner, repo: Path) -> CheckResult:
    try:
        return _required_check(gh, repo)
    except _Skip as exc:
        return CheckResult(CHECK_ID, "SKIP", f"skipped ({exc})")


def _required_check(gh: Runner, repo: Path) -> CheckResult:
    code, _, _ = _call(gh, repo, "auth", "status")
    if code != 0:
        raise _Skip("gh is not authenticated")
    code, out, _ = _call(gh, repo, "repo", "view", "--json", "nameWithOwner,defaultBranchRef")
    view = _json(out) if code == 0 else None
    if not isinstance(view, dict):
        raise _Skip("`gh repo view` failed: no GitHub remote?")
    name = view.get("nameWithOwner")
    branch_ref = view.get("defaultBranchRef")
    branch = branch_ref.get("name") if isinstance(branch_ref, dict) else None
    if not isinstance(name, str) or not _NAME_RE.match(name) or not isinstance(branch, str):
        raise _Skip("`gh repo view` returned no repository or default branch")
    b = quote(branch, safe="")

    found: set[str] = set()
    definitive = True  # every source answered (or said "no protection")
    reasons: list[str] = []

    code, out, err = _call(gh, repo, "api", f"repos/{name}/branches/{b}/protection")
    body = _json(out)
    if code == 0:
        found |= _contexts_from_protection(body)
    elif isinstance(body, dict) and body.get("message") == "Branch not protected":
        pass
    else:
        definitive = False
        reasons.append(f"branch protection unreadable (HTTP {_http_status(err)})")

    code, out, err = _call(gh, repo, "api", f"repos/{name}/rules/branches/{b}?per_page=100")
    if code == 0:
        found |= _contexts_from_rules(_json(out))
    else:
        definitive = False
        reasons.append(f"rulesets unreadable (HTTP {_http_status(err)})")

    where = f"{name}@{branch}"
    if CHECK_NAME in found:
        return CheckResult(CHECK_ID, "PASS", f"'{CHECK_NAME}' is a required check on {where}")
    if not definitive:
        raise _Skip("; ".join(reasons))
    return CheckResult(CHECK_ID, "GAP", f"'{CHECK_NAME}' is not a required check on {where}", _FIX)
