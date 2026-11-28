"""Static checks on action/action.yml and the workflows (no GitHub needed)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]


def _load(path: str) -> dict[str, Any]:
    data = yaml.safe_load((REPO / path).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _steps(path: str) -> list[dict[str, Any]]:
    data = _load(path)
    if "runs" in data:
        steps: list[dict[str, Any]] = data["runs"]["steps"]
        return steps
    return [s for job in data["jobs"].values() for s in job["steps"]]


def test_action_inputs_and_composite() -> None:
    action = _load("action/action.yml")
    assert action["runs"]["using"] == "composite"
    assert {"config", "repeats", "fail-on-warn", "github-token"} <= set(action["inputs"])
    assert action["inputs"]["fail-on-warn"]["default"] == "false"


def test_no_expressions_inside_run_scripts() -> None:
    """Script injection: `${{ }}` values must reach the shell through env, never inline."""
    for path in (
        "action/action.yml",
        ".github/workflows/ci.yml",
        ".github/workflows/agentgate.yml",
    ):
        for step in _steps(path):
            if "run" in step:
                assert "${{" not in step["run"], (path, step["run"][:60])


def test_every_composite_run_step_has_a_shell() -> None:
    for step in _steps("action/action.yml"):
        if "run" in step:
            assert step.get("shell") == "bash", step["run"][:60]


def test_the_gate_runs_from_the_base() -> None:
    checkouts = [
        s
        for s in _steps("action/action.yml")
        if str(s.get("uses", "")).startswith("actions/checkout")
    ]
    assert checkouts and checkouts[0]["with"]["ref"] == "${{ github.event.pull_request.base.sha }}"
    assert checkouts[0]["with"]["fetch-depth"] == 0
    workflow = _steps(".github/workflows/agentgate.yml")
    assert workflow[0]["with"]["ref"] == "${{ github.event.pull_request.base.sha }}"
    assert workflow[-1]["uses"] == "./action"


def test_the_checkout_token_is_dropped_before_the_candidate_runs() -> None:
    steps = _steps("action/action.yml")
    unset = next(i for i, s in enumerate(steps) if "extraheader" in s.get("run", ""))
    gate = next(i for i, s in enumerate(steps) if s.get("id") == "gate")
    assert unset < gate
    gate_env = steps[gate]["env"]
    assert "GITHUB_TOKEN" not in gate_env  # only the publish step gets the token


def test_gate_workflow_permissions_and_trigger() -> None:
    wf = _load(".github/workflows/agentgate.yml")
    raw: dict[Any, Any] = yaml.safe_load(
        (REPO / ".github/workflows/agentgate.yml").read_text(encoding="utf-8")
    )
    trigger: dict[str, Any] = raw[True]  # PyYAML reads the `on` key as the boolean True
    # No workflow-level paths filter: the action decides (a reverted change must still get a check).
    assert not (trigger["pull_request"] or {}).get("paths")
    assert "pull_request_target" not in trigger  # would hand secrets to fork code
    assert wf["permissions"] == {
        "contents": "read",
        "pull-requests": "write",
        "checks": "write",
    }
    assert wf["concurrency"]["cancel-in-progress"] is True
    assert wf["jobs"]["gate"]["timeout-minutes"] == 60


def test_ci_runs_lint_unit_and_integration() -> None:
    wf = _load(".github/workflows/ci.yml")
    runs = [s.get("run", "") for job in wf["jobs"].values() for s in job["steps"]]
    for command in ("make lint", "make test", "make test-integration"):
        assert any(r.startswith(command) for r in runs), command
    assert wf["permissions"] == {"contents": "read"}


def test_the_verdict_is_published_even_when_setup_failed() -> None:
    publish = _steps("action/action.yml")[-1]
    assert "ci-publish" in publish["run"]
    assert publish["if"].startswith("${{ !cancelled()")


def test_only_agent_changes_are_gated() -> None:
    steps = _steps("action/action.yml")
    assert _load("action/action.yml")["inputs"]["paths"]["default"] == "agents/"
    changes = next(s for s in steps if s.get("id") == "changes")
    assert '"$BASE_SHA...$HEAD_SHA"' in changes["run"]  # the PR's diff, from the merge base
    gate = next(s for s in steps if s.get("id") == "gate")
    assert "steps.changes.outputs.changed == 'true'" in gate["if"]
    publish = steps[-1]
    assert "--no-changes" in publish["run"]
