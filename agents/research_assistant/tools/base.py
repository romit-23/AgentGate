"""Shared tool types. Kept separate from the registry to avoid import cycles."""

from __future__ import annotations


class ToolError(RuntimeError):
    """A tool rejected its input or failed. The message is safe to show the model."""
