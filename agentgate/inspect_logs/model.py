"""What the Inspect log comparison passes between its modules: reader -> compare -> report.

Plain data, no I/O, and no `inspect_ai` import.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel

SampleState = Literal["scored", "errored", "unscored"]
InspectVerdict = Literal["pass", "warn", "block", "no_verdict"]


class InspectLogError(ValueError):
    """A log that can't be read or used. The message is for the user, on one line."""


class NotComparableError(ValueError):
    """Two logs that must not be compared. `reasons` has one line per problem."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


@dataclass(frozen=True)
class EpochScore:
    """One (sample, epoch) of a log.

    - scored: a finite `value` from 0 to 1.
    - errored: the sample ended with an error. `value` is None, even if a partial score exists.
    - unscored: no error, but no usable score (missing, NaN, or the sample was invalidated).
    A sample stopped by a limit (time, tokens, messages) and scored anyway is `scored`.
    """

    epoch: int
    state: SampleState
    value: float | None = None


@dataclass(frozen=True)
class InspectSample:
    sample_id: str  # stable text form of the id: int 1 and str "1" must stay different
    content_hash: str  # of input + choices + target: the same id must be the same question
    epochs: tuple[EpochScore, ...]  # sorted by epoch, no duplicates


@dataclass(frozen=True)
class InspectRun:
    """One log, reduced to what a paired comparison needs. No prompts or answers are kept."""

    path: str
    eval_id: str
    task: str
    task_version: str
    model: str
    dataset: str | None
    created: str
    scorer: str  # the chosen score's name
    scorer_key: str | None  # the chosen key, when the score's value is a dict
    scorer_fingerprint: str  # stable JSON of the scorer's name, options and grader model(s)
    task_args: dict[str, str] = field(default_factory=dict)  # name -> JSON text
    epochs: int = 1  # configured epochs per sample
    git_commit: str | None = None
    inspect_version: str | None = None
    samples: tuple[InspectSample, ...] = ()  # sorted by sample_id


class SideCounts(BaseModel):
    """Samples of one log. matched + unmatched == total; errored + unscored <= matched.

    `errored`: a matched sample with no scored epoch and at least one errored one.
    `unscored`: a matched sample with no scored epoch and no errored one.
    `partial`: a matched sample with a scored epoch and at least one that is not scored.
    """

    total: int
    matched: int  # the id is in both logs
    unmatched: int  # the id is only in this log
    errored: int
    unscored: int
    partial: int


class IntervalResult(BaseModel):
    baseline: float | None  # None (with candidate and delta): no paired samples
    candidate: float | None
    delta: float | None  # candidate - baseline
    ci_low: float | None  # None: too few paired samples
    ci_high: float | None
    n: int  # paired samples


class LogRef(BaseModel):
    path: str
    eval_id: str
    model: str
    created: str
    git_commit: str | None
    inspect_version: str | None


class InspectComparison(BaseModel):
    task: str
    dataset: str | None
    scorer: str
    scorer_key: str | None
    baseline_log: LogRef
    candidate_log: LogRef
    baseline_counts: SideCounts
    candidate_counts: SideCounts
    # Samples scored on both sides; a sample's scored epochs are averaged first.
    result: IntervalResult
    # The same comparison over every matched sample, with each errored or unscored epoch counted
    # as 0 on both sides. None when no epoch of a matched sample is missing in either log.
    missing_as_zero: IntervalResult | None
    regressed: list[str]  # paired sample ids whose epoch mean fell, sorted
    improved: list[str]
    mde: float | None  # smallest drop caught 80% of the time (normal approximation)
    max_drop: float
    max_missing_rate: float  # limit on (errored + unscored) / matched, per side
    min_samples: int
    confidence: float
    resamples: int
    seed: int
    verdict: InspectVerdict
    reason: str  # one sentence
    notes: list[str]  # differences worth knowing that don't stop the comparison
