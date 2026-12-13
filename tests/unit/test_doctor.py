"""`agentgate doctor`: checks on a temp git repo, with a fake `gh` (no network)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from agentgate.doctor import CommandResult, Report, register, run_doctor

REPO_ROOT = Path(__file__).resolve().parents[2]

CONFIG = """\
agent:
  adapter: agents.x.adapter:Adapter
dataset: evals/golden.jsonl
security_suite: evals/security.jsonl
repeats: 3
judge:
  model: openai/gpt-5.2
  version: judge-v1
  temperature: 0
gates:
  answer_correctness: { max_regression: 0.05 }
budget:
  max_usd_per_gate_run: 3.0
security:
  prompt_file: agents/x/prompt.md
  pii_patterns: { ssn: '\\d{3}-\\d{2}-\\d{4}' }
"""

GATE_WORKFLOW = """\
name: AgentGate
on:
  pull_request:
permissions:
  contents: read
jobs:
  gate:
    runs-on: ubuntu-latest
    env:
      OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
    steps:
      - uses: actions/checkout@v4
      - uses: romit-23/agentgate-action@v0
"""

CODEOWNERS = "* @owner\n/.github/ @owner\n"

CASE = '{"id": "c1", "question": "q?", "expected_answer": "a"}\n'


def _git(repo: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603
        ["git", "-c", "commit.gpgsign=false", "-c", "user.name=t", "-c", "user.email=t@t", *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_repo(tmp_path: Path, **overrides: str | None) -> Path:
    """A healthy repo; `overrides` maps a relative path to new text, or None to leave it out."""
    repo = tmp_path / "repo"
    repo.mkdir()
    files: dict[str, str | None] = {
        "agentgate.yaml": CONFIG,
        "evals/golden.jsonl": CASE,
        "evals/security.jsonl": CASE,
        ".github/workflows/agentgate.yml": GATE_WORKFLOW,
        ".github/CODEOWNERS": CODEOWNERS,
    }
    files.update(overrides)
    for rel, text in files.items():
        if text is not None:
            _write(repo, rel, text)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


class FakeGh:
    """Answers `gh` argv lists from a table; records every call."""

    def __init__(self, answers: dict[str, CommandResult] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.answers = answers or {}

    def __call__(self, argv: Sequence[str], cwd: Path) -> CommandResult:
        self.calls.append(list(argv))
        key = " ".join(argv[1:3])
        for prefix, result in self.answers.items():
            if " ".join(argv[1:]).startswith(prefix) or key == prefix:
                return result
        return CommandResult(1, "", "unexpected call")


def _ok(body: Any) -> CommandResult:
    return CommandResult(0, json.dumps(body), "")


def _gh(protection: CommandResult, rules: CommandResult) -> FakeGh:
    return FakeGh(
        {
            "auth status": CommandResult(0, "", "Logged in"),
            "repo view": _ok({"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}}),
            "api repos/o/r/branches/main/protection": protection,
            "api repos/o/r/rules/branches/main": rules,
        }
    )


def _status(report: Report, check_id: str) -> str:
    return next(c.status for c in report.checks if c.id == check_id)


def _check(report: Report, check_id: str) -> Any:
    return next(c for c in report.checks if c.id == check_id)


NOT_FOUND = CommandResult(1, json.dumps({"message": "Not Found"}), "gh: Not Found (HTTP 404)")
NOT_PROTECTED = CommandResult(
    1, json.dumps({"message": "Branch not protected"}), "gh: Branch not protected (HTTP 404)"
)


# --- whole report -------------------------------------------------------------------------


def test_healthy_repo_has_no_gaps(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    gh = _gh(_ok({"required_status_checks": {"contexts": ["AgentGate"]}}), _ok([]))
    report = run_doctor(repo, gh=gh)
    assert [c.status for c in report.checks if c.status == "GAP"] == [], report.checks
    assert report.exit_code == 0
    assert {c.id for c in report.checks} == {
        "config",
        "judge-pinned",
        "dataset-stable",
        "codeowners",
        "workflow-safety",
        "workflow-runs-gate",
        "required-check",
    }


def test_every_gap_has_a_fix_and_exit_code_is_1(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, **{".github/CODEOWNERS": None})
    report = run_doctor(repo, use_gh=False)
    gaps = [c for c in report.checks if c.status == "GAP"]
    assert [c.id for c in gaps] == ["codeowners"]
    assert all(c.fix for c in gaps)
    assert report.exit_code == 1


# --- config / judge -------------------------------------------------------------------------


def test_missing_config_is_a_gap_and_dependent_checks_skip(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, **{"agentgate.yaml": None})
    report = run_doctor(repo, use_gh=False)
    assert _status(report, "config") == "GAP"
    assert _status(report, "judge-pinned") == "SKIP"
    assert _status(report, "dataset-stable") == "SKIP"


def test_config_load_error_is_a_gap_but_raw_checks_still_run(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, **{"agentgate.yaml": CONFIG.replace("repeats: 3", "repeats: 0")})
    report = run_doctor(repo, use_gh=False)
    assert _status(report, "config") == "GAP"
    assert "repeats" in _check(report, "config").summary
    assert _status(report, "judge-pinned") == "PASS"
    assert _status(report, "dataset-stable") == "PASS"


def test_invalid_yaml_is_a_gap(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, **{"agentgate.yaml": "judge: [unclosed\n"})
    report = run_doctor(repo, use_gh=False)
    assert _status(report, "config") == "GAP"
    assert _status(report, "judge-pinned") == "SKIP"


def test_environment_does_not_change_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JUDGE_MODEL", "something/else")
    repo = make_repo(tmp_path)
    assert _status(run_doctor(repo, use_gh=False), "config") == "PASS"


@pytest.mark.parametrize(
    ("judge", "status"),
    [
        # temperature defaults to 0
        ("judge:\n  model: openai/gpt-5.2\n  version: judge-v1\n", "PASS"),
        ("judge: none\n", "PASS"),
        ("judge:\n  model: openai/gpt-5.2-latest\n  version: judge-v1\n", "GAP"),
        ("judge:\n  model: latest\n  version: judge-v1\n", "GAP"),
        ("judge:\n  model: ollama/llama3:latest\n  version: judge-v1\n", "GAP"),
        ("judge:\n  model: openai/gpt-5.2\n", "GAP"),
        ("judge:\n  model: openai/gpt-5.2\n  version: judge-v1\n  temperature: 0.7\n", "GAP"),
        ("judge:\n  model: ''\n  version: judge-v1\n", "GAP"),
        ("", "GAP"),
    ],
)
def test_judge_pinned(tmp_path: Path, judge: str, status: str) -> None:
    start = CONFIG.index("judge:")
    end = CONFIG.index("gates:")
    config = CONFIG[:start] + judge + CONFIG[end:]
    repo = make_repo(tmp_path, **{"agentgate.yaml": config})
    check = _check(run_doctor(repo, use_gh=False), "judge-pinned")
    assert check.status == status, check
    if status == "GAP":
        assert check.fix


# --- dataset hash stability ---------------------------------------------------------------


def test_untracked_dataset_is_a_gap(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    _git(repo, "rm", "-q", "--cached", "evals/security.jsonl")
    check = _check(run_doctor(repo, use_gh=False), "dataset-stable")
    assert check.status == "GAP"
    assert "evals/security.jsonl" in check.summary
    assert "not tracked" in check.summary


def test_modified_dataset_is_a_gap(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    _write(repo, "evals/golden.jsonl", CASE + CASE.replace("c1", "c2"))
    check = _check(run_doctor(repo, use_gh=False), "dataset-stable")
    assert check.status == "GAP"
    assert "uncommitted" in check.summary


def test_missing_dataset_is_a_gap(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, **{"evals/security.jsonl": None})
    check = _check(run_doctor(repo, use_gh=False), "dataset-stable")
    assert check.status == "GAP"
    assert "evals/security.jsonl" in check.summary


@pytest.mark.parametrize(
    ("attributes", "status"),
    [
        ("*.jsonl text\n", "GAP"),
        ("* text=auto\n", "GAP"),
        ("evals/** eol=lf\n", "GAP"),
        ("*.jsonl -text\n", "PASS"),
        ("*.jsonl binary\n", "PASS"),
        ("*.py text\n", "PASS"),
    ],
)
def test_gitattributes_eol_conversion(tmp_path: Path, attributes: str, status: str) -> None:
    repo = make_repo(tmp_path, **{".gitattributes": attributes})
    check = _check(run_doctor(repo, use_gh=False), "dataset-stable")
    assert check.status == status, check


def test_not_a_git_repo_is_a_gap(tmp_path: Path) -> None:
    repo = tmp_path / "plain"
    for rel, text in {
        "agentgate.yaml": CONFIG,
        "evals/golden.jsonl": CASE,
        "evals/security.jsonl": CASE,
    }.items():
        _write(repo, rel, text)
    check = _check(run_doctor(repo, use_gh=False), "dataset-stable")
    assert check.status == "GAP"


def test_config_in_a_subdirectory_resolves_datasets_relative_to_it(tmp_path: Path) -> None:
    config = CONFIG.replace("dataset: evals/", "dataset: ../evals/").replace(
        "security_suite: evals/", "security_suite: ../evals/"
    )
    repo = make_repo(tmp_path, **{"agentgate.yaml": None, "gate/agentgate.yaml": config})
    report = run_doctor(repo, repo / "gate/agentgate.yaml", use_gh=False)
    assert _status(report, "dataset-stable") == "PASS"
    assert _status(report, "codeowners") == "PASS"


def test_dataset_outside_the_repo_is_a_gap(tmp_path: Path) -> None:
    config = CONFIG.replace("dataset: evals/golden.jsonl", "dataset: ../../etc/passwd")
    repo = make_repo(tmp_path, **{"agentgate.yaml": config})
    check = _check(run_doctor(repo, use_gh=False), "dataset-stable")
    assert check.status == "GAP"
    assert "outside" in check.summary


# --- CODEOWNERS ---------------------------------------------------------------------------


@pytest.mark.parametrize("location", ["CODEOWNERS", "docs/CODEOWNERS", ".github/CODEOWNERS"])
def test_codeowners_locations(tmp_path: Path, location: str) -> None:
    repo = make_repo(tmp_path, **{".github/CODEOWNERS": None, location: CODEOWNERS})
    assert _status(run_doctor(repo, use_gh=False), "codeowners") == "PASS"


def test_codeowners_github_location_wins(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, **{"CODEOWNERS": "* @root\n", ".github/CODEOWNERS": "/docs/ @x\n"})
    check = _check(run_doctor(repo, use_gh=False), "codeowners")
    assert check.status == "GAP"
    assert ".github/CODEOWNERS" in check.summary


def test_codeowners_missing_paths_are_listed(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, **{".github/CODEOWNERS": "/.github/ @platform\n"})
    check = _check(run_doctor(repo, use_gh=False), "codeowners")
    assert check.status == "GAP"
    assert "agentgate.yaml" in check.summary
    assert "evals/golden.jsonl" in check.summary
    assert ".github/workflows" not in check.summary


def test_codeowners_unowned_by_a_later_rule(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, **{".github/CODEOWNERS": "* @owner\n/.github/workflows/\n"})
    check = _check(run_doctor(repo, use_gh=False), "codeowners")
    assert check.status == "GAP"
    assert ".github/workflows/agentgate.yml" in check.summary


def test_oversized_codeowners_is_a_gap(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, **{".github/CODEOWNERS": "* @owner\n" + "#" * 4_000_000})
    check = _check(run_doctor(repo, use_gh=False), "codeowners")
    assert check.status == "GAP"
    assert "too large" in check.summary


def test_symlinked_codeowners_outside_repo_is_not_read(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.write_text("* @owner\n", encoding="utf-8")
    repo = make_repo(tmp_path, **{".github/CODEOWNERS": None})
    (repo / ".github/CODEOWNERS").symlink_to(outside)
    check = _check(run_doctor(repo, use_gh=False), "codeowners")
    assert check.status == "GAP"


# --- workflows ----------------------------------------------------------------------------

PRT_SECRETS = """\
on: pull_request_target
jobs:
  x:
    runs-on: ubuntu-latest
    steps:
      - run: echo hi
        env:
          TOKEN: ${{ secrets.DEPLOY_TOKEN }}
"""

PRT_HEAD_CHECKOUT = """\
on:
  pull_request_target:
    types: [opened]
jobs:
  x:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          ref: ${{ github.event.pull_request.head.sha }}
"""

PRT_INHERIT = """\
"on": [push, pull_request_target]
jobs:
  x:
    uses: ./.github/workflows/reusable.yml
    secrets: inherit
"""

PRT_SAFE = """\
on: pull_request_target
permissions:
  pull-requests: write
jobs:
  label:
    runs-on: ubuntu-latest
    steps:
      # mentions secrets. only in a comment
      - uses: actions/labeler@v5
"""


@pytest.mark.parametrize(
    ("workflow", "status", "needle"),
    [
        (PRT_SECRETS, "GAP", "secrets"),
        (PRT_HEAD_CHECKOUT, "GAP", "PR head"),
        (PRT_INHERIT, "GAP", "secrets"),
        (PRT_SAFE, "PASS", ""),
    ],
)
def test_pull_request_target(tmp_path: Path, workflow: str, status: str, needle: str) -> None:
    repo = make_repo(tmp_path, **{".github/workflows/other.yaml": workflow})
    check = _check(run_doctor(repo, use_gh=False), "workflow-safety")
    assert check.status == status, check
    if needle:
        assert needle in check.summary
        assert "other.yaml" in check.summary


def test_unparseable_workflow_is_a_gap(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, **{".github/workflows/bad.yml": "on: [unclosed\n"})
    check = _check(run_doctor(repo, use_gh=False), "workflow-safety")
    assert check.status == "GAP"
    assert "bad.yml" in check.summary


def test_yaml_tags_are_not_executed(tmp_path: Path) -> None:
    evil = "on: !!python/object/apply:os.system ['touch pwned']\njobs: {}\n"
    repo = make_repo(tmp_path, **{".github/workflows/evil.yml": evil})
    run_doctor(repo, use_gh=False)
    assert not (repo / "pwned").exists()


def test_alias_bomb_is_bounded(tmp_path: Path) -> None:
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    for i in range(1, 25):
        prev = f"*a{i - 1}"
        lines.append(f"a{i}: &a{i} [{', '.join([prev] * 10)}]")
    bomb = "on: pull_request_target\n" + "\n".join(lines) + "\njobs: {}\n"
    repo = make_repo(tmp_path, **{".github/workflows/bomb.yml": bomb})
    check = _check(run_doctor(repo, use_gh=False), "workflow-safety")
    assert check.status in {"PASS", "GAP"}


def test_no_workflow_runs_the_gate(tmp_path: Path) -> None:
    other = "on: push\njobs:\n  x:\n    runs-on: ubuntu-latest\n    steps:\n      - run: make\n"
    repo = make_repo(tmp_path, **{".github/workflows/agentgate.yml": other})
    check = _check(run_doctor(repo, use_gh=False), "workflow-runs-gate")
    assert check.status == "GAP"
    assert check.fix


@pytest.mark.parametrize(
    "step",
    [
        "- run: uv run agentgate run --config agentgate.yaml",
        "- run: agentgate ci-publish --report-json r.json",
        "- uses: ./action",
    ],
)
def test_gate_found_via_run_or_local_action(tmp_path: Path, step: str) -> None:
    wf = f"on: pull_request\njobs:\n  x:\n    runs-on: ubuntu-latest\n    steps:\n      {step}\n"
    action = (
        "name: AgentGate\nruns:\n  using: composite\n  steps:\n    - run: uv run agentgate run\n"
    )
    repo = make_repo(
        tmp_path, **{".github/workflows/agentgate.yml": wf, "action/action.yml": action}
    )
    assert _status(run_doctor(repo, use_gh=False), "workflow-runs-gate") == "PASS"


def test_no_workflows_dir(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, **{".github/workflows/agentgate.yml": None})
    report = run_doctor(repo, use_gh=False)
    assert _status(report, "workflow-runs-gate") == "GAP"
    assert _status(report, "workflow-safety") == "PASS"


# --- required check via gh ----------------------------------------------------------------


def test_gh_disabled_is_skip(tmp_path: Path) -> None:
    check = _check(run_doctor(make_repo(tmp_path), use_gh=False), "required-check")
    assert check.status == "SKIP"


def test_gh_missing_is_skip(tmp_path: Path) -> None:
    def missing(argv: Sequence[str], cwd: Path) -> CommandResult:
        raise FileNotFoundError("gh")

    check = _check(run_doctor(make_repo(tmp_path), gh=missing), "required-check")
    assert check.status == "SKIP"
    assert "gh" in check.summary


def test_gh_timeout_is_skip(tmp_path: Path) -> None:
    def slow(argv: Sequence[str], cwd: Path) -> CommandResult:
        raise subprocess.TimeoutExpired(list(argv), 20)

    check = _check(run_doctor(make_repo(tmp_path), gh=slow), "required-check")
    assert check.status == "SKIP"


def test_gh_unauthenticated_is_skip(tmp_path: Path) -> None:
    gh = FakeGh({"auth status": CommandResult(1, "", "You are not logged in")})
    check = _check(run_doctor(make_repo(tmp_path), gh=gh), "required-check")
    assert check.status == "SKIP"
    assert "authenticated" in check.summary
    assert len(gh.calls) == 1


def test_required_via_classic_protection_checks_list(tmp_path: Path) -> None:
    protection = _ok({"required_status_checks": {"checks": [{"context": "AgentGate"}]}})
    gh = _gh(protection, _ok([]))
    assert _status(run_doctor(make_repo(tmp_path), gh=gh), "required-check") == "PASS"
    assert all(call[0] == "gh" for call in gh.calls)
    assert not any(a in {"-X", "--method", "-f", "-F", "--input"} for c in gh.calls for a in c)


def test_required_via_ruleset(tmp_path: Path) -> None:
    rules = _ok(
        [
            {"type": "pull_request"},
            {
                "type": "required_status_checks",
                "parameters": {"required_status_checks": [{"context": "AgentGate"}]},
            },
        ]
    )
    gh = _gh(NOT_FOUND, rules)
    assert _status(run_doctor(make_repo(tmp_path), gh=gh), "required-check") == "PASS"


def test_not_required_is_a_gap(tmp_path: Path) -> None:
    protection = _ok({"required_status_checks": {"contexts": ["ci / unit"]}})
    gh = _gh(protection, _ok([]))
    check = _check(run_doctor(make_repo(tmp_path), gh=gh), "required-check")
    assert check.status == "GAP"
    assert "AgentGate" in check.fix


def test_unprotected_branch_is_a_gap(tmp_path: Path) -> None:
    gh = _gh(NOT_PROTECTED, _ok([]))
    assert _status(run_doctor(make_repo(tmp_path), gh=gh), "required-check") == "GAP"


def test_protection_unreadable_and_no_ruleset_is_skip(tmp_path: Path) -> None:
    forbidden = CommandResult(1, json.dumps({"message": "Forbidden"}), "gh: (HTTP 403)")
    repo = make_repo(tmp_path)
    for protection in (NOT_FOUND, forbidden):
        gh = _gh(protection, _ok([]))
        check = _check(run_doctor(repo, gh=gh), "required-check")
        assert check.status == "SKIP", check
        assert "40" in check.summary


def test_both_endpoints_fail_is_skip(tmp_path: Path) -> None:
    gh = _gh(NOT_FOUND, NOT_FOUND)
    assert _status(run_doctor(make_repo(tmp_path), gh=gh), "required-check") == "SKIP"


def test_repo_view_failure_is_skip(tmp_path: Path) -> None:
    gh = FakeGh({"auth status": CommandResult(0, "", "")})
    check = _check(run_doctor(make_repo(tmp_path), gh=gh), "required-check")
    assert check.status == "SKIP"


def test_garbage_json_from_gh_is_skip(tmp_path: Path) -> None:
    gh = _gh(CommandResult(0, "not json", ""), CommandResult(0, "{", ""))
    assert _status(run_doctor(make_repo(tmp_path), gh=gh), "required-check") == "SKIP"


def test_branch_name_is_url_quoted(tmp_path: Path) -> None:
    gh = FakeGh(
        {
            "auth status": CommandResult(0, "", ""),
            "repo view": _ok({"nameWithOwner": "o/r", "defaultBranchRef": {"name": "rel/1.0"}}),
        }
    )
    run_doctor(make_repo(tmp_path), gh=gh)
    api_paths = [c[2] for c in gh.calls if c[1] == "api"]
    assert api_paths
    assert all("rel%2F1.0" in p for p in api_paths)


# --- CLI ----------------------------------------------------------------------------------


def _app() -> typer.Typer:
    app = typer.Typer()

    @app.callback()
    def _root() -> None:  # keep `doctor` a sub-command
        pass

    register(app)
    return app


def test_cli_text_output_and_exit_code(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, **{".github/CODEOWNERS": None})
    result = CliRunner().invoke(_app(), ["doctor", "--repo", str(repo), "--offline"])
    assert result.exit_code == 1, result.output
    assert "GAP" in result.output
    assert "fix:" in result.output
    assert "SKIP" in result.output


def test_cli_json_output(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    result = CliRunner().invoke(_app(), ["doctor", "--repo", str(repo), "--offline", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["ok"] is True
    assert data["gaps"] == 0
    assert {c["status"] for c in data["checks"]} <= {"PASS", "SKIP"}
    assert all({"id", "status", "summary", "fix"} <= set(c) for c in data["checks"])


def test_cli_usage_errors_exit_2(tmp_path: Path) -> None:
    app = _app()
    assert CliRunner().invoke(app, ["doctor", "--repo", str(tmp_path / "nope")]).exit_code == 2
    assert CliRunner().invoke(app, ["doctor", "--bogus"]).exit_code == 2


def test_cli_config_relative_to_repo(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, **{"agentgate.yaml": None, "ci/gate.yaml": CONFIG})
    args = ["doctor", "--repo", str(repo), "--config", "ci/gate.yaml", "--offline", "--json"]
    data = json.loads(CliRunner().invoke(_app(), args).output)
    assert data["config"] == "ci/gate.yaml"
    statuses = {c["id"]: c["status"] for c in data["checks"]}
    assert statuses["config"] == "GAP"  # datasets resolve next to ci/gate.yaml, so they're missing


def test_this_repo_runs_offline() -> None:
    report = run_doctor(REPO_ROOT, use_gh=False)
    assert _status(report, "config") == "PASS"
    assert _status(report, "judge-pinned") == "PASS"
    assert _status(report, "workflow-runs-gate") == "PASS"
    assert _status(report, "workflow-safety") == "PASS"
