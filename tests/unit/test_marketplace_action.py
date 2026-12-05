"""The Marketplace wrapper (marketplace/agentgate-action) forwards to action/action.yml."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
WRAPPER = REPO / "marketplace" / "agentgate-action" / "action.yml"
INNER = REPO / "action" / "action.yml"


def _load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _step() -> dict[str, Any]:
    (step,) = _load(WRAPPER)["runs"]["steps"]
    assert isinstance(step, dict)
    return step


def test_same_inputs_and_defaults_as_the_action() -> None:
    wrapper, inner = _load(WRAPPER)["inputs"], _load(INNER)["inputs"]
    assert list(wrapper) == list(inner)
    for name in inner:
        assert wrapper[name].get("default") == inner[name].get("default"), name
        assert wrapper[name]["description"] == inner[name]["description"], name


def test_every_input_is_forwarded_explicitly() -> None:
    forwarded = _step()["with"]
    inputs = _load(INNER)["inputs"]
    assert forwarded == {name: f"${{{{ inputs.{name} }}}}" for name in inputs}
    assert "github-token" in forwarded  # a nested default would resolve in the wrong context


def test_every_output_is_passed_through() -> None:
    wrapper, inner = _load(WRAPPER)["outputs"], _load(INNER)["outputs"]
    assert list(wrapper) == list(inner)
    step_id = _step()["id"]
    for name in inner:
        assert wrapper[name]["value"] == f"${{{{ steps.{step_id}.outputs.{name} }}}}"
        assert wrapper[name]["description"] == inner[name]["description"]


def test_pins_this_repository_at_the_package_version() -> None:
    version = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    match = re.fullmatch(r"romit-23/AgentGate/action@(v[\d.]+)", _step()["uses"])
    assert match is not None, _step()["uses"]
    assert match.group(1) == f"v{version}"


def test_listing_files_are_complete() -> None:
    folder = WRAPPER.parent
    assert sorted(p.name for p in folder.iterdir()) == ["LICENSE", "README.md", "action.yml"]
    assert (folder / "LICENSE").read_text() == (REPO / "LICENSE").read_text()
    wrapper = _load(WRAPPER)
    assert wrapper["runs"]["using"] == "composite"
    assert {"name", "description", "author", "branding"} <= set(wrapper)
    # The Marketplace refuses to publish a listing whose description is 125 characters or more.
    assert len(wrapper["description"]) < 125, len(wrapper["description"])
    readme = (folder / "README.md").read_text(encoding="utf-8")
    assert "romit-23/agentgate-action@v" in readme


def test_this_repo_passes_its_own_setup_explicitly() -> None:
    """The action's default setup is generic; this repo also needs its agent's DB and KB."""
    steps = _load(REPO / ".github" / "workflows" / "agentgate.yml")["jobs"]["gate"]["steps"]
    (action,) = [s for s in steps if s.get("uses") == "./action"]
    setup = action["with"]["setup-command"]
    assert "agents.research_assistant.db" in setup and "kb.ingest" in setup
    assert _load(INNER)["inputs"]["setup-command"]["default"] == "uv run agentgate migrate"
