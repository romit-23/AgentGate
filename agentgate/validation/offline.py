"""Rescore a labeled sample with another judge MODEL, from the sample file alone (no database).

`rescore.py` rescores groundedness with another judge VERSION and needs the stored answers (tool
call records) from the database. This module scores both metrics from what the sample file holds:
question, expected answer, the answer and the retrieved context. That is all `judge-v1` sees, so
only judge versions that don't show tool results can be rescored this way.

Used to validate an opt-in local judge (docs/local-judge.md) against the same human labels the
pinned judge was validated on. The result goes through the same agreement code (`validate`).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Collection
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from agentgate.adapters.base import Case, Trajectory
from agentgate.config import ConfigError
from agentgate.scorers.judge import Judge
from agentgate.scorers.rubrics import JUDGE_PROMPTS
from agentgate.validation.sample import METRICS, Metric, Sample, SampleItem


class ItemResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    score: float | None  # None: the judge failed (see error) or the metric doesn't apply
    error: str | None = None
    reason: str | None = None  # the judge's own explanation, when its metric gives one
    seconds: float  # wall time of this judgment, all of its model calls


class OfflineScores(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_id: str
    judge_model: str
    judge_version: str
    judge_fingerprint: str
    git_sha: str
    cost_usd: float
    calls: int  # model calls (a Faithfulness judgment makes several)
    # metric -> item id -> result. Items not scored (yet) are absent.
    results: dict[Metric, dict[str, ItemResult]]

    def errors(self, metric: Metric) -> int:
        return sum(r.error is not None for r in self.results.get(metric, {}).values())


def check_version(judge_version: str) -> None:
    """ConfigError when the version needs tool call records the sample file doesn't keep."""
    prompts = JUDGE_PROMPTS.get(judge_version)
    if prompts is None:
        raise ConfigError(f"unknown judge version {judge_version!r}")
    if prompts.faithfulness_tool_results:
        raise ConfigError(
            f"{judge_version} shows tool results to the judge; the sample file only keeps "
            "readable tool lines, so rescore it with `agentgate judge-score` instead"
        )


def _case(item: SampleItem) -> Case:
    return Case(
        id=item.case_id,
        category=item.category,
        input=item.question,
        expected_answer=item.expected_answer,
    )


def _trajectory(item: SampleItem) -> Trajectory:
    return Trajectory(
        version_id=item.version_id,
        session_id="judge-validation",
        final_answer=item.answer,
        retrieved_context=item.retrieved_context,
    )


def applies(item: SampleItem, metric: Metric) -> bool:
    """Whether the pinned judge scored (and the human labeled) this metric on this item."""
    return metric == "answer_correctness" or item.labels_groundedness


async def score_items(
    sample: Sample,
    judge: Judge,
    *,
    metrics: Collection[Metric] = METRICS,
    item_ids: Collection[str] | None = None,
    done: dict[Metric, dict[str, ItemResult]] | None = None,
    on_result: Callable[[Metric, str, ItemResult], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[Metric, dict[str, ItemResult]]:
    """metric -> item id -> result, one judgment at a time (a local model serves one anyway).

    Items already in `done` are skipped, so an interrupted run can resume. `on_result` sees each
    new result (e.g. to save progress).
    """
    out: dict[Metric, dict[str, ItemResult]] = {m: dict((done or {}).get(m, {})) for m in metrics}
    for item in sample.items:
        if item_ids is not None and item.item_id not in item_ids:
            continue
        case, trajectory = _case(item), _trajectory(item)
        for metric in metrics:
            if not applies(item, metric) or item.item_id in out[metric]:
                continue
            start = clock()
            if metric == "answer_correctness":
                scored = await judge.answer_correctness(case, trajectory)
            else:
                scored = await judge.groundedness(case, trajectory)
            result = ItemResult(
                score=scored.score,
                error=scored.error,
                reason=scored.reason,
                seconds=clock() - start,
            )
            out[metric][item.item_id] = result
            if on_result is not None:
                on_result(metric, item.item_id, result)
    return out


def with_scores(sample: Sample, scores: OfflineScores) -> Sample:
    """The sample with these judge scores in place of its own, ready for `validate`.

    Items the new judge didn't score (or failed on) get no score, so they drop out of kappa; the
    population fail rates belong to the old judge and are dropped.
    """
    items = []
    for item in sample.items:
        judge_scores: dict[Metric, float | None] = {}
        for metric in METRICS:
            result = scores.results.get(metric, {}).get(item.item_id)
            judge_scores[metric] = result.score if result else None
        items.append(
            item.model_copy(
                update={
                    # Whether the human was asked is a fact about the sample, not these scores.
                    "asks_groundedness": item.labels_groundedness,
                    "judge_scores": judge_scores,
                }
            )
        )
    return sample.model_copy(
        update={
            "items": items,
            "judge_model": scores.judge_model,
            "judge_fingerprint": scores.judge_fingerprint,
            "population": {},
        }
    )


def write_offline(path: Path, scores: OfflineScores) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(scores.model_dump_json(indent=1) + "\n", encoding="utf-8")


def read_offline(path: Path) -> OfflineScores:
    try:
        return OfflineScores.model_validate_json(path.read_bytes())
    except OSError as exc:
        raise ConfigError(f"cannot read the scores {path} ({type(exc).__name__})") from None
    except ValueError:
        raise ConfigError(f"{path} is not an offline judge scores file") from None
