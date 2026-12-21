"""`agentgate init`: scaffold a judge-free setup for an HTTP agent (agentgate/scaffold/init.py)."""

from agentgate.scaffold.commands import register
from agentgate.scaffold.init import (
    FILES,
    FilesExistError,
    InitOptions,
    InitUsageError,
    Plan,
    dry_run,
    plan,
    write,
)

__all__ = [
    "FILES",
    "FilesExistError",
    "InitOptions",
    "InitUsageError",
    "Plan",
    "dry_run",
    "plan",
    "register",
    "write",
]
