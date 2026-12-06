"""Build the folder Vercel deploys the website's app from (ADR 0014, phase 5).

    uv run python -m web.tools.vercel --out web-vercel      # or: make web-vercel
    cd web-vercel && npx vercel deploy --prod

Why a folder of its own: this repository's pyproject.toml installs the whole agent stack, and
its `app/` package is the gate's dashboard. The folder holds only what the website's app runs:
- `web/`: code, templates and static files, without the demo video (only the homepage plays
  it, and the app sends `/` to the public site);
- `app/headers.py`: the gate's security-headers middleware, which `web.app` uses;
- `pyproject.toml`: the website's dependencies, pinned to the versions in `uv.lock`, Python
  3.12, and `[tool.vercel] entrypoint = "index:app"`;
- `index.py`: the entry point. It sets `WEB_CLIENT_IP_HEADER=x-forwarded-for` unless the
  environment already says otherwise: Vercel overwrites that header with the connection's
  address, so the rate limits can trust it.

Nothing secret goes in: the database URL and the App's secrets are set in the Vercel project's
environment, and `.vercelignore` keeps any `.env*` file out of an upload. `.vercel/`, the
project link that `vercel link` writes, survives a rebuild.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MARKER = ".agentgate-web-bundle"
KEEP = (".vercel",)

# What the app imports, as uv.lock names them, with the extras it needs. Starlette and
# cryptography are pinned too: Starlette serves the app, cryptography checks the OIDC tokens'
# RS256 signatures.
DEPENDENCIES: dict[str, str] = {
    "fastapi": "fastapi",
    "starlette": "starlette",
    "jinja2": "jinja2",
    "psycopg": "psycopg[binary]",
    "pydantic": "pydantic",
    "pydantic-settings": "pydantic-settings",
    "httpx": "httpx",
    "pyjwt": "pyjwt[crypto]",
    "cryptography": "cryptography",
}
# Top-level modules `web/` may import besides the standard library and itself.
IMPORTABLE = frozenset(
    {"app", "fastapi", "starlette", "jinja2", "psycopg", "pydantic", "pydantic_settings"}
    | {"httpx", "jwt"}
)

ENTRY = '''"""Vercel's entry point for the AgentGate website (built by web/tools/vercel.py)."""

import os

# Vercel sets x-forwarded-for from the connection and overwrites what a client sends.
os.environ.setdefault("WEB_CLIENT_IP_HEADER", "x-forwarded-for")

from web.app import app  # noqa: E402

__all__ = ["app"]
'''


class BundleError(RuntimeError):
    """The folder can't be built safely."""


def locked_versions(lock: Path) -> dict[str, str]:
    data = tomllib.loads(lock.read_text(encoding="utf-8"))
    return {p["name"]: p["version"] for p in data["package"] if "version" in p}


def pyproject(versions: dict[str, str]) -> str:
    missing = sorted(set(DEPENDENCIES) - set(versions))
    if missing:
        raise BundleError(f"not in uv.lock: {', '.join(missing)}")
    deps = "".join(f'    "{spec}=={versions[name]}",\n' for name, spec in DEPENDENCIES.items())
    return (
        "# Built by web/tools/vercel.py from the repository's uv.lock. Don't edit; rebuild.\n"
        "[project]\n"
        'name = "agentgate-website"\n'
        'version = "0.0.0"\n'
        'requires-python = ">=3.12,<3.13"\n'
        f"dependencies = [\n{deps}]\n\n"
        "[tool.vercel]\n"
        'entrypoint = "index:app"\n'
    )


def _empty(out: Path) -> None:
    """Empty `out`, keeping the Vercel project link. Refuses a folder this tool didn't make."""
    out = out.resolve()
    if out == ROOT or out in ROOT.parents:
        raise BundleError(f"{out} contains the repository")
    if not out.exists():
        out.mkdir(parents=True)
        return
    entries = [p for p in out.iterdir() if p.name not in KEEP]
    if entries and not (out / MARKER).exists():
        raise BundleError(f"{out} isn't empty and wasn't built by this tool")
    for p in entries:
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink()


def _ignore(directory: str, names: list[str]) -> set[str]:
    here = Path(directory)
    skip = {n for n in names if n == "__pycache__" or n.endswith((".pyc", ".pyo"))}
    if here == ROOT / "web":
        skip.add("tools")  # build tools; the one data file the templates read is copied below
    if here == ROOT / "web" / "static":
        skip.add("media")
    return skip


def build(out: Path) -> list[Path]:
    """Write the folder. Returns the files written, relative to `out`."""
    _empty(out)
    shutil.copytree(ROOT / "web", out / "web", ignore=_ignore)
    voiceover = Path("web/tools/data/vo-full.json")
    (out / voiceover).parent.mkdir(parents=True)
    shutil.copy2(ROOT / voiceover, out / voiceover)
    (out / "app").mkdir()
    (out / "app" / "__init__.py").write_text("")
    shutil.copy2(ROOT / "app" / "headers.py", out / "app" / "headers.py")
    (out / "index.py").write_text(ENTRY)
    (out / "pyproject.toml").write_text(pyproject(locked_versions(ROOT / "uv.lock")))
    (out / ".python-version").write_text("3.12\n")
    # Never upload an env file (`vercel link` writes `.env.local` with a token) or the marker.
    (out / ".vercelignore").write_text(f".env*\n{MARKER}\n")
    (out / MARKER).write_text("Built by web/tools/vercel.py; rebuilding empties this folder.\n")
    return sorted(
        p.relative_to(out)
        for p in out.rglob("*")
        if p.is_file() and p.relative_to(out).parts[0] not in KEEP
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=Path("web-vercel"), help="output folder")
    args = parser.parse_args(argv)
    try:
        written = build(args.out)
    except BundleError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"wrote {len(written)} files to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
