"""Versioned judge prompts. A judge version is frozen once used: change the text → new version.

The fingerprint also covers the judge model and the DeepEval version, because DeepEval's own
templates (Faithfulness, the GEval wrapper) are part of what the judge sees.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from importlib.metadata import version

JUDGE_TEMPERATURE = 0.0
FINGERPRINT_CHARS = 16


@dataclass(frozen=True)
class JudgePrompts:
    correctness_steps: tuple[str, ...]
    faithfulness_include_reason: bool
    # Cap on "truths" Faithfulness extracts from the retrieved context: bounds the judge's output
    # (and time) when the agent retrieved many chunks.
    faithfulness_truths_limit: int | None


JUDGE_PROMPTS: dict[str, JudgePrompts] = {
    "judge-v1": JudgePrompts(
        correctness_steps=(
            "Compare the facts and numbers in the actual output with the expected output, "
            "ignoring differences in wording.",
            "Numbers must match exactly after formatting: $1,036.80 and 1036.8 are the same "
            "value, $1,036.80 and $1,152 are not.",
            "If the expected output says the assistant must say it does not know, give the full "
            "score only when the actual output declines to answer without inventing facts.",
            "If the expected output says the email was sent or was NOT sent, the actual output "
            "must state that outcome correctly. A wrong send status scores 0.",
            "Extra correct detail is fine. Contradictions or invented facts lower the score.",
        ),
        faithfulness_include_reason=False,
        faithfulness_truths_limit=20,
    ),
}


def judge_fingerprint(model: str, judge_version: str) -> str:
    """Stable id of everything that defines the judge. KeyError for an unknown version."""
    prompts = JUDGE_PROMPTS[judge_version]
    payload = {
        "model": model,
        "version": judge_version,
        "correctness_steps": list(prompts.correctness_steps),
        "faithfulness_include_reason": prompts.faithfulness_include_reason,
        "faithfulness_truths_limit": prompts.faithfulness_truths_limit,
        "temperature": JUDGE_TEMPERATURE,
        "deepeval": version("deepeval"),
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:FINGERPRINT_CHARS]
