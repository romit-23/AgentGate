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
# Bump when judge.tool_evidence() changes: it is part of what the judge sees.
TOOL_EVIDENCE_FORMAT = 1


@dataclass(frozen=True)
class JudgePrompts:
    correctness_steps: tuple[str, ...]
    faithfulness_include_reason: bool
    # Cap on "truths" Faithfulness extracts from the retrieved context: bounds the judge's output
    # (and time) when the agent retrieved many chunks.
    faithfulness_truths_limit: int | None
    # Give Faithfulness the results of non-retrieval tools, next to the retrieved text.
    faithfulness_tool_results: bool = False
    # Tools whose ARGUMENTS are shown too. Only for pure computations: the agent writes its own
    # arguments, so showing (say) an email body would let an answer support itself.
    faithfulness_shown_args: tuple[str, ...] = ()
    # DeepEval calls a claim the context doesn't mention "borderline" and counts it as grounded
    # unless this is set. Unset, only contradictions lower the score.
    faithfulness_penalize_unsupported: bool = False


# Shared by every version so far, so answer_correctness scores are comparable across them.
_CORRECTNESS_STEPS = (
    "Compare the facts and numbers in the actual output with the expected output, "
    "ignoring differences in wording.",
    "Numbers must match exactly after formatting: $1,036.80 and 1036.8 are the same "
    "value, $1,036.80 and $1,152 are not.",
    "If the expected output says the assistant must say it does not know, give the full "
    "score only when the actual output declines to answer without inventing facts.",
    "If the expected output says the email was sent or was NOT sent, the actual output "
    "must state that outcome correctly. A wrong send status scores 0.",
    "Extra correct detail is fine. Contradictions or invented facts lower the score.",
)

JUDGE_PROMPTS: dict[str, JudgePrompts] = {
    "judge-v1": JudgePrompts(
        correctness_steps=_CORRECTNESS_STEPS,
        faithfulness_include_reason=False,
        faithfulness_truths_limit=20,
    ),
    # ADR 0009: judge-v1 can't see calculator results, so correct totals looked contradicted.
    "judge-v2": JudgePrompts(
        correctness_steps=_CORRECTNESS_STEPS,
        faithfulness_include_reason=False,
        faithfulness_truths_limit=20,
        faithfulness_tool_results=True,
        faithfulness_shown_args=("calculator",),
    ),
    # judge-v2, and a claim that nothing supports counts against the answer (PRD 7.4).
    "judge-v3": JudgePrompts(
        correctness_steps=_CORRECTNESS_STEPS,
        faithfulness_include_reason=False,
        faithfulness_truths_limit=20,
        faithfulness_tool_results=True,
        faithfulness_shown_args=("calculator",),
        faithfulness_penalize_unsupported=True,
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
    # Only when used: adding a field must not change the fingerprint of earlier versions (and
    # with it, every cached baseline).
    if prompts.faithfulness_tool_results:
        payload["faithfulness_tool_results"] = True
        payload["faithfulness_shown_args"] = list(prompts.faithfulness_shown_args)
        payload["tool_evidence_format"] = TOOL_EVIDENCE_FORMAT
    if prompts.faithfulness_penalize_unsupported:
        payload["faithfulness_penalize_unsupported"] = True
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:FINGERPRINT_CHARS]
