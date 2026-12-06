"""The Vercel deploy folder (web/tools/vercel.py): only the website's code and pinned
dependencies, an entry point that imports on its own without the agent stack, and a rebuild
that never empties a folder it didn't make. No network."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from web.tools.vercel import DEPENDENCIES, IMPORTABLE, ROOT, BundleError, build, locked_versions

FORBIDDEN = ("agentgate", "agents", "langgraph", "litellm", "deepeval", "langfuse")


@pytest.fixture(scope="module")
def bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("vercel") / "web-vercel"
    build(out)
    return out


def test_the_folder_holds_the_app_and_nothing_else(bundle: Path) -> None:
    files = {p.relative_to(bundle).as_posix() for p in bundle.rglob("*") if p.is_file()}
    for f in ("index.py", "pyproject.toml", ".python-version", "app/headers.py", "web/app.py"):
        assert f in files
    assert "web/tools/data/vo-full.json" in files
    assert not [f for f in files if f.startswith(("web/static/media/", "tests/", "agentgate/"))]
    assert not [f for f in files if f.startswith("web/tools/") and "/data/" not in f]
    assert not [f for f in files if ".env" in Path(f).name or "__pycache__" in f]
    assert set(f.split("/")[0] for f in files) == {
        ".agentgate-web-bundle",
        ".python-version",
        ".vercelignore",
        "app",
        "index.py",
        "pyproject.toml",
        "web",
    }
    assert {f for f in files if f.startswith("app/")} == {"app/__init__.py", "app/headers.py"}
    assert ".env*" in (bundle / ".vercelignore").read_text().splitlines()


def test_dependencies_are_pinned_to_uv_lock(bundle: Path) -> None:
    project = tomllib.loads((bundle / "pyproject.toml").read_text())
    locked = locked_versions(ROOT / "uv.lock")
    deps = project["project"]["dependencies"]
    assert deps == [f"{spec}=={locked[name]}" for name, spec in DEPENDENCIES.items()]
    assert project["project"]["requires-python"] == ">=3.12,<3.13"
    assert project["tool"]["vercel"]["entrypoint"] == "index:app"
    assert "build-system" not in project  # a plain app, not a package to build


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
    return names


def test_the_code_imports_only_what_the_folder_installs(bundle: Path) -> None:
    for path in bundle.rglob("*.py"):
        for name in _imports(path):
            top = name.split(".")[0]
            allowed = top in sys.stdlib_module_names or top in IMPORTABLE or top == "web"
            assert allowed, f"{path.relative_to(bundle)} imports {name}"
            if top == "app":
                assert name == "app.headers", f"{path.relative_to(bundle)} imports {name}"


def test_the_entry_point_imports_without_the_agent_stack(bundle: Path) -> None:
    probe = f"""
import importlib.abc, sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {FORBIDDEN!r}:
            raise ImportError("blocked: " + name)
        return None
sys.meta_path.insert(0, Block())
sys.path.insert(0, {str(bundle)!r})
import index, os, web
assert web.__file__.startswith({str(bundle)!r}), web.__file__
assert type(index.app).__name__ == "FastAPI"
print(os.environ["WEB_CLIENT_IP_HEADER"])
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("WEB_", "GITHUB_APP_"))}
    r = subprocess.run(  # noqa: S603 (our own interpreter and probe)
        [sys.executable, "-I", "-c", probe], cwd=bundle, env=env, capture_output=True, text=True
    )
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout.strip() == "x-forwarded-for"


def test_a_rebuild_keeps_the_project_link_and_refuses_other_folders(tmp_path: Path) -> None:
    out = tmp_path / "web-vercel"
    build(out)
    (out / ".vercel").mkdir()
    (out / ".vercel" / "project.json").write_text("{}")
    (out / "stale.txt").write_text("old")
    build(out)
    assert (out / ".vercel" / "project.json").exists() and not (out / "stale.txt").exists()
    other = tmp_path / "mine"
    other.mkdir()
    (other / "notes.txt").write_text("keep me")
    with pytest.raises(BundleError):
        build(other)
    assert (other / "notes.txt").read_text() == "keep me"
    with pytest.raises(BundleError):
        build(ROOT)
