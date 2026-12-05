"""Static checks on action/action.yml and the workflows (no GitHub needed)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any, cast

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


def test_no_cache_is_off_by_default_and_reaches_the_gate() -> None:
    action = _load("action/action.yml")
    assert action["inputs"]["no-cache"]["default"] == "false"
    gate = next(s for s in _steps("action/action.yml") if s.get("id") == "gate")
    assert gate["env"]["NO_CACHE"] == "${{ inputs.no-cache }}"
    assert 'if [ "$NO_CACHE" = "true" ]; then args+=(--no-cache); fi' in gate["run"]


def test_dashboard_upload_is_off_by_default_and_reaches_ci_publish() -> None:
    action = _load("action/action.yml")
    assert action["inputs"]["dashboard-url"]["default"] == ""
    assert "id-token: write" in action["inputs"]["dashboard-url"]["description"]
    publish = next(
        s for s in _steps("action/action.yml") if "agentgate ci-publish" in s.get("run", "")
    )
    assert publish["env"]["DASHBOARD_URL"] == "${{ inputs.dashboard-url }}"
    assert publish["env"]["BASE_SHA"] == "${{ github.event.pull_request.base.sha }}"
    assert (
        'if [ -n "$DASHBOARD_URL" ]; then args+=(--upload-url "$DASHBOARD_URL"); fi'
        in (publish["run"])
    )
    assert '[ -n "$BASE_SHA" ]; then args+=(--base-sha "$BASE_SHA"); fi' in publish["run"]


def test_no_expressions_inside_run_scripts() -> None:
    """Script injection: `${{ }}` values must reach the shell through env, never inline."""
    for path in (
        "action/action.yml",
        ".github/workflows/ci.yml",
        ".github/workflows/agentgate.yml",
        ".github/workflows/nightly-load.yml",
        ".github/workflows/release.yml",
        ".github/workflows/deploy.yml",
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


def test_the_load_test_is_manual_only() -> None:
    raw: dict[Any, Any] = yaml.safe_load(
        (REPO / ".github/workflows/nightly-load.yml").read_text(encoding="utf-8")
    )
    assert set(raw[True]) == {"workflow_dispatch"}  # no schedule: no recurring cost
    assert raw["permissions"] == {"contents": "read"}
    assert raw["jobs"]["load"]["timeout-minutes"] <= 20


def test_the_load_test_gives_the_model_key_only_to_the_steps_that_need_it() -> None:
    wf = _load(".github/workflows/nightly-load.yml")
    assert "OPENAI_API_KEY" not in wf["jobs"]["load"]["env"]
    with_key = [
        s["name"]
        for s in _steps(".github/workflows/nightly-load.yml")
        if "OPENAI_API_KEY" in s.get("env", {})
    ]
    assert with_key == ["Migrate and ingest the knowledge base", "Start the API"]
    # Scans the same database the API writes to, and lifts the 20/min default for 100 requests.
    assert int(wf["jobs"]["load"]["env"]["RATE_LIMIT_PER_MINUTE"]) >= 100
    load = next(
        s
        for s in _steps(".github/workflows/nightly-load.yml")
        if "agentgate load" in s.get("run", "")
    )
    assert "--sessions 50 --concurrency 25 --yes" in load["run"]


SHA_PIN = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")


def test_deploy_only_on_tags_in_the_protected_environment() -> None:
    wf = _load(".github/workflows/deploy.yml")
    triggers = cast(dict[Any, Any], wf)[True]  # PyYAML reads the bare key `on` as True
    assert set(triggers) == {"push"}
    assert triggers["push"] == {"tags": ["v*"]}
    assert wf["permissions"] == {"contents": "read"}
    (job,) = wf["jobs"].values()
    assert job["environment"] == "production"
    # Opt-in, so a release tag doesn't fail (or create an unprotected environment) before Fly
    # is set up.
    assert job["if"] == "vars.FLY_DEPLOY == 'true'"
    runs = " ".join(s.get("run", "") for s in job["steps"])
    assert 'merge-base --is-ancestor "$GITHUB_SHA" origin/main' in runs
    assert "sha256sum -c" in runs


def test_deploy_actions_are_pinned_by_commit() -> None:
    for step in _steps(".github/workflows/deploy.yml"):
        if "uses" in step:
            assert SHA_PIN.match(step["uses"]), step["uses"]


def test_image_scan_action_is_pinned_by_commit() -> None:
    steps = _load(".github/workflows/ci.yml")["jobs"]["image-scan"]["steps"]
    scans = [s for s in steps if "scan-action" in str(s.get("uses", ""))]
    assert len(scans) == 1 and SHA_PIN.match(scans[0]["uses"])
    assert scans[0]["with"]["fail-build"] is True


def test_fly_runs_dashboard_only_with_a_db_free_health_check() -> None:
    fly = tomllib.loads((REPO / "fly.toml").read_text(encoding="utf-8"))
    assert fly["env"]["AGENTGATE_SERVE_AGENT"] == "false"
    assert "DATABASE_URL" not in fly["env"]  # a secret: `fly secrets set`
    assert not any("KEY" in name for name in fly["env"])
    (check,) = fly["http_service"]["checks"]
    assert check["path"] == "/livez"


def test_dockerfile_base_images_are_pinned_by_digest() -> None:
    text = (REPO / "Dockerfile").read_text(encoding="utf-8")
    images = re.findall(r"^ARG \w+_IMAGE=(\S+)$", text, flags=re.MULTILINE)
    assert len(images) == 2
    assert all(re.search(r"@sha256:[0-9a-f]{64}$", image) for image in images), images
    assert "USER appuser" in text


def test_release_publishes_only_from_protected_environments() -> None:
    wf = _load(".github/workflows/release.yml")
    assert cast(dict[Any, Any], wf)[True] == {"push": {"tags": ["v*"]}}  # `on:` parses as True
    assert wf["permissions"] == {"contents": "read"}
    jobs = wf["jobs"]
    assert "id-token" not in str(jobs["build"])
    for name, env in (("testpypi", "testpypi"), ("pypi", "pypi")):
        assert jobs[name]["environment"] == env
        assert jobs[name]["permissions"] == {"id-token": "write"}
    assert jobs["pypi"]["needs"] == "testpypi"  # TestPyPI first
    uploads = [s for j in jobs.values() for s in j["steps"] if "pypi-publish" in s.get("uses", "")]
    assert len(uploads) == 2
    assert all("password" not in s.get("with", {}) for s in uploads)  # OIDC, no token


def test_release_actions_are_pinned_by_commit() -> None:
    for step in _steps(".github/workflows/release.yml"):
        if "uses" in step:
            assert SHA_PIN.match(step["uses"]), step["uses"]
