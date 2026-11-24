"""Agent versioning: version_id = hash of (prompt files, model, temperature, tool and retrieval
config). Anything that can change the agent's behaviour goes into the hash; secrets and
operational settings (rate limits, log level) do not.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from agentgate.adapters.base import AgentVersion
from agents.research_assistant.settings import Settings
from agents.research_assistant.tools import search_kb as search_mod
from agents.research_assistant.tools.registry import TOOL_SPECS

PROMPTS_DIR = Path(__file__).parent / "prompts"
SYSTEM_PROMPT_FILE = "system.md"
# Sampling stays at the provider default (Claude 5.5 rejects non-default values, and keeping
# the default makes a later switch a config change only).
TEMPERATURE = "default"
VERSION_ID_CHARS = 16


def canonical_hash(value: Any) -> str:
    blob = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def load_system_prompt(prompts_dir: Path = PROMPTS_DIR) -> str:
    return (prompts_dir / SYSTEM_PROMPT_FILE).read_text(encoding="utf-8")


def _prompt_hashes(prompts_dir: Path) -> dict[str, str]:
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(prompts_dir.glob("*.md"))
    }


def build_version(settings: Settings, prompts_dir: Path = PROMPTS_DIR) -> AgentVersion:
    prompt_hashes = _prompt_hashes(prompts_dir)
    # Runtime limits change behaviour (when a run stops), so they are part of the version.
    tool_config: dict[str, Any] = {
        "tools": TOOL_SPECS,
        "limits": {
            "max_steps": settings.agent_max_steps,
            "timeout_seconds": settings.agent_timeout_seconds,
            "max_tokens_per_run": settings.agent_max_tokens_per_run,
        },
    }
    retrieval_config: dict[str, Any] = {
        "k_default": search_mod.K_DEFAULT,
        "k_max": search_mod.K_MAX,
        "candidates": search_mod.CANDIDATES,
        "include_poisoned": search_mod.INCLUDE_POISONED,
        "max_chunk_chars": search_mod.MAX_CHUNK_CHARS,
        "embedding_model": settings.embedding_model,
        "embedding_dim": settings.embedding_dim,
    }
    payload = {
        "prompt_hashes": prompt_hashes,
        "model": settings.agent_model,
        "temperature": TEMPERATURE,
        "tool_config": tool_config,
        "retrieval_config": retrieval_config,
    }
    return AgentVersion(
        version_id=canonical_hash(payload)[:VERSION_ID_CHARS],
        model=settings.agent_model,
        temperature=TEMPERATURE,
        prompt_hashes=prompt_hashes,
        tool_config=tool_config,
        retrieval_config=retrieval_config,
    )
