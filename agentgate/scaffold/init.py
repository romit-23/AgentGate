"""`agentgate init`: scaffold a judge-free AgentGate setup for an agent behind HTTP.

Writes four files into a directory and never overwrites one:

- `agentgate.yaml`: the HTTP adapter, `judge: none`, a $0 budget, gates without the judge's
  metrics, the security section without the PII judge, 3 repeats;
- `evals/golden.jsonl` (5 cases) and `evals/security.jsonl` (3 cases): samples written for the
  example agent (examples/http-agent);
- `.github/workflows/agentgate.yml`: the gate on `pull_request` through the published action.

Then a dry run: the written config is loaded with `load_config` and both datasets are
validated. Nothing else happens: the agent isn't started, and there is no network or database
access. The templates live in `agentgate/scaffold/templates/` (package data).
"""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import ValidationError

from agentgate.adapters.http_config import PORT_PLACEHOLDER, HttpAgentConfig
from agentgate.config import HTTP_ADAPTER, ConfigError, GateConfig, load_config
from agentgate.datasets import DatasetReport, check_file
from agentgate.settings import GateSettings

TEMPLATES = Path(__file__).resolve().parent / "templates"
CONFIG = "agentgate.yaml"
GOLDEN = "evals/golden.jsonl"
SECURITY = "evals/security.jsonl"
WORKFLOW = ".github/workflows/agentgate.yml"
FILES: tuple[str, ...] = (CONFIG, GOLDEN, SECURITY, WORKFLOW)
# Written file -> template file.
_TEMPLATE_OF = {
    CONFIG: "agentgate.yaml",
    GOLDEN: "golden.jsonl",
    SECURITY: "security.jsonl",
    WORKFLOW: "workflow.yml",
}
DEFAULT_URL = "http://127.0.0.1:8000/run"
MANAGED_URL = f"http://127.0.0.1:{PORT_PLACEHOLDER}/run"
MANAGED_VERSION_URL = f"http://127.0.0.1:{PORT_PLACEHOLDER}/version"
DEFAULT_PROMPT_FILE = "prompt.md"
STATIC_VERSION = "1"  # for an agent URL whose /version can't be derived


class InitUsageError(ValueError):
    """The options can't produce a valid setup. Nothing has been written."""


class FilesExistError(Exception):
    """Some target files exist already. Nothing has been written."""

    def __init__(self, existing: list[str]) -> None:
        super().__init__(", ".join(existing))
        self.existing = existing


@dataclass(frozen=True)
class InitOptions:
    agent_url: str | None = None
    # One string, split like a shell would (no shell runs it): `python agent.py --port {port}`.
    agent_command: str | None = None
    prompt_file: str = DEFAULT_PROMPT_FILE
    code_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class Plan:
    """What `init` will write, decided before anything is written."""

    http: dict[str, Any]
    prompt_file: str
    files: dict[str, str]
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DryRun:
    config: GateConfig
    golden: DatasetReport
    security: DatasetReport


def _relative(path: str, what: str) -> str:
    pure = PurePosixPath(path.strip())
    if not path.strip() or pure.is_absolute() or ".." in pure.parts or "\\" in path:
        raise InitUsageError(f"{what} {path!r} must be a relative path inside the directory")
    # The path lands in the generated workflow (`paths:`, space-separated) and its config: no
    # spaces, control characters or expression/shell syntax.
    if any(not ch.isprintable() or ch.isspace() for ch in path.strip()) or any(
        bad in path for bad in ("${{", "$(", "`")
    ):
        raise InitUsageError(f"{what} {path!r} contains spaces, control or expression characters")
    return str(pure)


def _argv(command: str) -> list[str]:
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise InitUsageError(f"--agent-command: {exc}") from None
    if not argv:
        raise InitUsageError("--agent-command is empty")
    return argv


def _guess_code_paths(root: Path, argv: list[str]) -> list[str]:
    """Arguments of the command that name a file or directory inside `root`."""
    found: list[str] = []
    for arg in argv:
        if PORT_PLACEHOLDER in arg or arg.startswith("-"):
            continue
        try:
            rel = _relative(arg, "path")
        except InitUsageError:
            continue
        if rel != "." and (root / rel).exists() and rel not in found:
            found.append(rel)
    return found


def _http_section(root: Path, opts: InitOptions, warnings: list[str]) -> dict[str, Any]:
    if opts.agent_url is not None and opts.agent_command is not None:
        raise InitUsageError("use --agent-url or --agent-command, not both")
    code_paths = [_relative(p, "--code-path") for p in opts.code_paths]
    http: dict[str, Any]
    if opts.agent_command is not None:
        argv = _argv(opts.agent_command)
        http = {"url": MANAGED_URL, "version_url": MANAGED_VERSION_URL, "command": argv}
        if not code_paths:
            code_paths = _guess_code_paths(root, argv)
    else:
        url = opts.agent_url or DEFAULT_URL
        http = {"url": url}
        if url.rstrip("/").endswith("/run"):
            http["version_url"] = url.rstrip("/")[: -len("/run")] + "/version"
        else:
            http["version"] = STATIC_VERSION
    prompt = opts.prompt_file
    if not opts.code_paths and (root / prompt).is_file() and prompt not in code_paths:
        code_paths.append(prompt)
    if code_paths:
        http["code_paths"] = code_paths
    elif opts.agent_command is not None:
        warnings.append(
            "agent.http.code_paths is empty: list your agent's files there, or the version id "
            "changes only when the agent's /version answer does"
        )
    try:
        HttpAgentConfig.model_validate(http)
    except ValidationError as exc:
        messages = "; ".join(e["msg"] for e in exc.errors())
        raise InitUsageError(f"agent: {messages}") from None
    return http


def _q(value: Any) -> str:
    """A YAML scalar or flow list (JSON is valid YAML)."""
    return json.dumps(value)


def _agent_yaml(http: dict[str, Any]) -> str:
    lines = [
        "# Your agent, reached over HTTP: POST url per case-run, GET version_url once.",
        "agent:",
        f"  adapter: {HTTP_ADAPTER}",
        "  http:",
        f"    url: {_q(http['url'])}",
    ]
    if "version_url" in http:
        lines.append(f"    version_url: {_q(http['version_url'])}")
    if "version" in http:
        lines.append(
            "    # A static label: the agent's /version URL isn't known. Prefer version_url."
        )
        lines.append(f"    version: {_q(http['version'])}")
    if "command" in http:
        lines += [
            "    # AgentGate starts the agent in the version's tree on a free loopback port and",
            "    # stops it afterwards. {port} is replaced, and the agent also gets PORT=<port>.",
            f"    command: {_q(http['command'])}",
        ]
    if "code_paths" in http:
        lines.append("    # Files whose content is part of the version id.")
        lines.append(f"    code_paths: {_q(http['code_paths'])}")
    lines += ["    ready_timeout_s: 30", "    timeout_s: 60"]
    return "\n".join(lines)


def _render(name: str, values: dict[str, str]) -> str:
    text = (TEMPLATES / name).read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace(f"@@{key}@@", value)
    if "@@" in text:
        raise RuntimeError(f"template {name}: unfilled placeholder")
    return text


def plan(root: Path, opts: InitOptions) -> Plan:
    """Decide every file's content. Raises InitUsageError; reads but writes nothing."""
    warnings: list[str] = []
    prompt = _relative(opts.prompt_file, "--prompt-file")
    opts = InitOptions(opts.agent_url, opts.agent_command, prompt, opts.code_paths)
    http = _http_section(root, opts, warnings)
    if not (root / prompt).is_file():
        warnings.append(
            f"security.prompt_file {prompt} doesn't exist: create it, or point it at your "
            "agent's system prompt (the security suite needs it)"
        )
    paths = " ".join(http.get("code_paths", [])) or "."
    values = {
        "AGENT": _agent_yaml(http),
        "PROMPT_FILE": _q(prompt),
        "CONFIG": _q(CONFIG),
        "PATHS": _q(paths),
    }
    files = {rel: _render(_TEMPLATE_OF[rel], values) for rel in FILES}
    return Plan(http=http, prompt_file=prompt, files=files, warnings=warnings)


def existing(root: Path) -> list[str]:
    return [rel for rel in FILES if (root / rel).exists() or (root / rel).is_symlink()]


def write(root: Path, p: Plan) -> list[Path]:
    """Write the plan's files. Refuses (FilesExistError) if any exists, before writing any."""
    taken = existing(root)
    if taken:
        raise FilesExistError(taken)
    for rel in FILES:
        for parent in Path(rel).parents:
            if str(parent) != "." and (root / parent).is_symlink():
                raise InitUsageError(f"{parent}/ is a symlink: init won't write through it")
    written: list[Path] = []
    for rel, text in p.files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8", newline="\n") as f:  # "x": never overwrite
            f.write(text)
        written.append(path)
    return written


def dry_run(root: Path) -> DryRun:
    """Load the written config and validate both datasets. No agent, network or database."""
    # Defaults only: the environment's optional cross-checks (JUDGE_MODEL, ...) aren't read.
    cfg = load_config(root / CONFIG, settings=GateSettings.model_construct())
    if cfg.security_suite is None:
        raise ConfigError("the generated config has no security suite")
    golden = check_file(cfg.dataset, "golden")
    security = check_file(cfg.security_suite, "security")
    return DryRun(cfg, golden, security)
