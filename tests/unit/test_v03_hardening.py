"""Security-review fixes on the v0.3 branch: doctor output, headers_from_env, code_paths cap,
init path checks."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from agentgate.adapters import http as http_mod
from agentgate.adapters.http_config import HttpAgentConfig
from agentgate.config import ConfigError
from agentgate.doctor.commands import render_text
from agentgate.doctor.model import CheckResult, Report
from agentgate.scaffold import init as init_mod


def test_doctor_text_output_strips_terminal_escapes() -> None:
    report = Report(
        repo=Path("/r\x1b[2J"),
        config="agentgate.yaml",
        checks=[
            CheckResult("dataset-stable", "GAP", "x\x1b]0;title\x07 untracked", "fix\nPASS fake")
        ],
    )
    text = render_text(report)
    assert "\x1b" not in text and "\x07" not in text
    assert "PASS fake" in text and "\nPASS fake" not in text


@pytest.mark.parametrize(
    "env", ["DATABASE_URL", "OPENAI_API_KEY", "GITHUB_TOKEN", "ACTIONS_RUNTIME_TOKEN"]
)
def test_headers_never_forward_gate_or_ci_secrets(env: str) -> None:
    with pytest.raises(ValidationError, match="never sent to the agent"):
        HttpAgentConfig(
            url="http://127.0.0.1:9/run", version="v1", headers_from_env={"Authorization": env}
        )


def test_headers_from_an_agent_variable_are_fine() -> None:
    cfg = HttpAgentConfig(
        url="http://127.0.0.1:9/run",
        version="v1",
        headers_from_env={"Authorization": "AGENT_AUTH_HEADER"},
    )
    assert cfg.headers_from_env == {"Authorization": "AGENT_AUTH_HEADER"}


def test_code_paths_over_the_cap_fail_clearly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.py").write_bytes(b"x" * 100)
    (tmp_path / "b.py").write_bytes(b"y" * 100)
    monkeypatch.setattr(http_mod, "MAX_CODE_BYTES", 150)
    with pytest.raises(ConfigError, match="code_paths cover more than"):
        http_mod.hash_code_paths(tmp_path, ["."])


def test_code_paths_hash_is_unchanged_by_chunking(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_bytes(b"z" * (3 << 20))
    assert http_mod.hash_code_paths(tmp_path, ["a.py"]) == http_mod.hash_code_paths(tmp_path, ["."])


@pytest.mark.parametrize("bad", ["src/${{ github.token }}", "a b", "x$(id)", "a`b`", "a\tb"])
def test_init_rejects_paths_that_could_break_the_workflow(bad: str) -> None:
    with pytest.raises(init_mod.InitUsageError):
        init_mod._relative(bad, "--code-path")


def test_init_refuses_to_write_through_a_symlinked_directory(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".github").symlink_to(elsewhere)
    opts = init_mod.InitOptions("http://127.0.0.1:8000/run", None, "prompt.md", ())
    plan = init_mod.plan(root, opts)
    with pytest.raises(init_mod.InitUsageError, match="symlink"):
        init_mod.write(root, plan)
    assert not any(elsewhere.iterdir())


# Code-review fixes.


def test_command_needs_the_port_placeholder_in_its_urls() -> None:
    with pytest.raises(ValidationError, match="must use \\{port\\}"):
        HttpAgentConfig(url="http://127.0.0.1:8000/run", version="1", command=["python", "a.py"])
    with pytest.raises(ValidationError, match="must use \\{port\\}"):
        HttpAgentConfig(
            url="http://127.0.0.1:{port}/run",
            version_url="http://127.0.0.1:8000/version",
            command=["python", "a.py"],
        )
    ok = HttpAgentConfig(url="http://127.0.0.1:{port}/run", version="1", command=["a"])
    assert ok.command == ["a"]


def test_like_prefix_matches_literally() -> None:
    from agentgate.validation.headtohead import _like_prefix

    assert _like_prefix("ab%_\\") == "ab\\%\\_\\\\"
