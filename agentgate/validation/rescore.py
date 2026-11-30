"""Score a sample's answers with another judge version, for validation (ADR 0009).

Only groundedness: every judge version so far has the same correctness prompt. The scores go to
their own file, tied to the sample by its hash, so the sample file (and the labels that refer to
it) never change. This calls the judge model, so it costs money.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from agentgate.adapters.base import Case, ToolCallRecord, Trajectory
from agentgate.config import ConfigError
from agentgate.scorers.judge import Judge
from agentgate.validation.groundedness_sample import AnswerKey, key
from agentgate.validation.sample import Sample, SampleItem, StoredAnswer


class Scores(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_id: str
    judge_model: str
    judge_version: str
    judge_fingerprint: str
    git_sha: str
    cost_usd: float
    groundedness: dict[str, float | None]  # item id -> score; None: the judge failed


def _trajectory(item: SampleItem, stored: StoredAnswer) -> Trajectory:
    """The stored turn, with the sample's (possibly altered) answer."""
    return Trajectory(
        version_id=item.version_id,
        session_id="judge-validation",
        final_answer=item.answer,
        retrieved_context=stored.retrieved_context,
        tool_calls=[ToolCallRecord.model_validate(c) for c in stored.tool_calls],
    )


async def score_groundedness(
    sample: Sample,
    answers: Sequence[StoredAnswer],
    cases: Mapping[str, Case],
    judges: Mapping[str, Judge],
    *,
    max_usd: float,
    concurrency: int,
) -> dict[str, dict[str, float | None]]:
    """judge name -> item id -> score. `judges` are scored in order, item by item, so judges that
    share a model wrapper (and its cache) pay once for identical prompts.

    Raises ConfigError when the budget runs out: a partly scored sample can't be validated.
    """
    stored: dict[AnswerKey, StoredAnswer] = {key(a): a for a in answers}
    out: dict[str, dict[str, float | None]] = {name: {} for name in judges}
    semaphore = asyncio.Semaphore(concurrency)

    def spent() -> float:
        # The judges share one model wrapper, so each reports the same total: count it once.
        return max((j.cost_usd for j in judges.values()), default=0.0)

    async def one(item: SampleItem) -> None:
        answer = stored.get((item.run_id, item.case_id, item.repeat_idx))
        if answer is None:
            raise ConfigError(f"{item.item_id}: its stored answer is not in the database")
        async with semaphore:
            if spent() >= max_usd:
                raise ConfigError(f"stopped: the judge spend reached ${max_usd:.2f}")
            trajectory = _trajectory(item, answer)
            for name, judge in judges.items():
                result = await judge.groundedness(cases[item.case_id], trajectory)
                out[name][item.item_id] = result.score

    tasks = [asyncio.create_task(one(i)) for i in sample.items if i.labels_groundedness]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    return out


def write_scores(path: Path, scores: Scores) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(scores.model_dump_json(indent=1) + "\n", encoding="utf-8")


def apply_scores(path: Path, sample_id: str, sample: Sample) -> Sample:
    """The sample with a scores file's groundedness scores (and judge) in place of its own."""
    try:
        scores = Scores.model_validate_json(path.read_bytes())
    except OSError as exc:
        raise ConfigError(f"cannot read the scores {path} ({type(exc).__name__})") from None
    except ValidationError:
        raise ConfigError(f"{path} is not a judge scores file") from None
    if scores.sample_id != sample_id:
        raise ConfigError(f"{path} scores another sample")
    expected = {i.item_id for i in sample.items if i.labels_groundedness}
    if scores.groundedness.keys() != expected:
        raise ConfigError(f"{path} doesn't score every answer of the sample")
    items = [
        i.model_copy(
            update={
                # Whether the human was asked is a fact about the sample, not about these scores.
                "asks_groundedness": i.labels_groundedness,
                "judge_scores": {
                    **i.judge_scores,
                    "groundedness": scores.groundedness.get(i.item_id),
                },
            }
        )
        for i in sample.items
    ]
    return sample.model_copy(
        update={
            "items": items,
            "judge_model": scores.judge_model,
            "judge_fingerprint": scores.judge_fingerprint,
            # The old judge's fail rates don't describe this judge.
            "population": {m: p for m, p in sample.population.items() if m != "groundedness"},
        }
    )
