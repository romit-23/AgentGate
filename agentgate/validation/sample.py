"""The answers a human labels to validate the judge (PRD 8, ADR 0008).

The judge passes about 90% of answers, so a simple random sample of 35 would hold ~3 failures and
Cohen's kappa would mean little. The sample therefore over-represents answers the judge FAILED
(at most one answer per case) and keeps the judge's population fail rates, so the report can also
give numbers re-weighted to what the judge really sees.

Judge scores are in the sample file, so labels can be validated later without the database. The
labeling helper never shows them.
"""

from __future__ import annotations

import hashlib
import random
from collections import Counter, defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agentgate.adapters.base import Case
from agentgate.config import ConfigError

Metric = Literal["answer_correctness", "groundedness"]
METRICS: tuple[Metric, ...] = ("answer_correctness", "groundedness")

# Fixed before any label existed (ADR 0008). Changing one means a new sample and new labels.
JUDGE_PASS_THRESHOLD = 0.7
MIN_LABELS = 30  # usable labels per metric (PRD 8)
# Above MIN_LABELS, so a few "unsure" labels don't make the groundedness result incomplete.
MIN_GROUNDEDNESS_ANSWERS = 33
MAX_GROUNDEDNESS_FAILS = 8
MAX_CORRECTNESS_FAILS = 12
TOOL_OUTPUT_CHARS = 200


class StoredAnswer(BaseModel):
    """One judged answer of a stored run."""

    run_id: str
    version_id: str
    dataset_id: str
    judge_fingerprint: str
    case_id: str
    repeat_idx: int
    metrics: dict[str, float | None]
    answer: str
    retrieved_context: list[str] = Field(default_factory=list)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)

    def score(self, metric: Metric) -> float | None:
        return self.metrics.get(metric)

    def passes(self, metric: Metric) -> bool | None:
        score = self.score(metric)
        return None if score is None else score >= JUDGE_PASS_THRESHOLD


class SampleItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    case_id: str
    category: str
    question: str
    expected_answer: str
    answer: str
    retrieved_context: list[str]
    tools: list[str]  # one readable line per tool call
    # Hidden from the labeler:
    run_id: str
    version_id: str
    repeat_idx: int
    judge_scores: dict[Metric, float | None] = Field(default_factory=dict)
    # How the stored answer was altered to make a likely-ungrounded one (ADR 0009); None: as stored.
    corruption: str | None = None
    # Samples without judge scores say so here; otherwise a judge score decides.
    asks_groundedness: bool | None = None

    @property
    def labels_groundedness(self) -> bool:
        if self.asks_groundedness is not None:
            return self.asks_groundedness
        return self.judge_scores.get("groundedness") is not None


class Population(BaseModel):
    """All answers the sample was drawn from, as the judge scored one metric."""

    model_config = ConfigDict(extra="forbid")

    scored: int
    failed: int

    @property
    def fail_share(self) -> float:
        return self.failed / self.scored if self.scored else 0.0


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    seed: int
    judge_pass_threshold: float
    dataset_id: str
    judge_model: str
    judge_fingerprint: str
    run_ids: list[str]
    git_sha: str
    population: dict[Metric, Population]
    # What the human is asked. A sample that asks one metric only holds no judge scores: they
    # come from a scores file (agentgate/validation/rescore.py).
    metrics: list[Metric] = Field(default_factory=lambda: list(METRICS))
    items: list[SampleItem]


def _tool_line(call: dict[str, Any]) -> str:
    name, status = str(call.get("name", "?")), str(call.get("status", "?"))
    args = call.get("args") or {}
    shown = ", ".join(f"{k}={v}" for k, v in args.items()) if isinstance(args, dict) else ""
    line = f"{name}({shown}) [{status}]"
    if name != "search_kb":  # search results are shown in full as the retrieved context
        line += f" -> {str(call.get('output_preview', ''))[:TOOL_OUTPUT_CHARS]}"
    return line


def _check_comparable(answers: Sequence[StoredAnswer]) -> tuple[str, str]:
    datasets = {a.dataset_id for a in answers}
    judges = {a.judge_fingerprint for a in answers}
    if len(datasets) > 1 or len(judges) > 1:
        raise ConfigError("the runs mix datasets or judges: pick runs scored by ONE judge")
    return datasets.pop(), judges.pop()


class _Draw:
    """Picks answers, at most one per case, within the no-groundedness cap."""

    def __init__(self, rng: random.Random, max_without_groundedness: int) -> None:
        self._rng = rng
        self._cap = max_without_groundedness
        self._without = 0
        self.chosen: dict[str, StoredAnswer] = {}

    def add(self, rows: Sequence[StoredAnswer]) -> bool:
        """Pick one of a case's rows. False when the case is used or the cap would be exceeded."""
        if not rows or rows[0].case_id in self.chosen:
            return False
        options = [r for r in rows if r.score("groundedness") is not None]
        if not options:
            if self._without >= self._cap:
                return False
            options = list(rows)
            self._without += 1
        self.chosen[rows[0].case_id] = self._rng.choice(options)
        return True

    def count_failed(self, metric: Metric) -> int:
        return sum(1 for a in self.chosen.values() if a.passes(metric) is False)

    def add_failed(
        self, answers: Sequence[StoredAnswer], metric: Metric, target: int, size: int
    ) -> None:
        by_case = _by_case([a for a in answers if a.passes(metric) is False])
        cases = sorted(by_case)
        self._rng.shuffle(cases)
        for case_id in cases:
            if self.count_failed(metric) >= target or len(self.chosen) >= size:
                return
            self.add(by_case[case_id])


def _by_case(answers: Sequence[StoredAnswer]) -> dict[str, list[StoredAnswer]]:
    out: dict[str, list[StoredAnswer]] = defaultdict(list)
    for a in sorted(answers, key=lambda a: (a.case_id, a.run_id, a.repeat_idx)):
        out[a.case_id].append(a)
    return dict(out)


def draw_sample(
    answers: Sequence[StoredAnswer],
    cases: Sequence[Case],
    *,
    size: int,
    seed: int,
    judge_model: str,
    git_sha: str,
) -> Sample:
    """A seeded sample: judge-failed answers first, then judge-passed ones by category mix."""
    if size < MIN_GROUNDEDNESS_ANSWERS:
        raise ConfigError(f"the sample needs at least {MIN_GROUNDEDNESS_ANSWERS} answers")
    # Empty answers are scored 0 without calling the judge: nothing to validate there.
    judged = [a for a in answers if a.answer.strip() and a.score("answer_correctness") is not None]
    if not judged:
        raise ConfigError("the runs hold no judged answers")
    dataset_id, fingerprint = _check_comparable(judged)
    by_id = {c.id: c for c in cases}
    unknown = sorted({a.case_id for a in judged} - by_id.keys())
    if unknown:
        raise ConfigError(f"cases not in the dataset: {', '.join(unknown[:5])}")

    rng = random.Random(seed)  # noqa: S311 - reproducible sampling, not crypto
    draw = _Draw(rng, max_without_groundedness=size - MIN_GROUNDEDNESS_ANSWERS)
    draw.add_failed(judged, "groundedness", MAX_GROUNDEDNESS_FAILS, size)
    draw.add_failed(judged, "answer_correctness", MAX_CORRECTNESS_FAILS, size)

    passed = _by_case([a for a in judged if all(a.passes(m) is not False for m in METRICS)])
    share = Counter(by_id[c].category for c in by_id)
    unused: dict[str, list[str]] = defaultdict(list)
    for case_id in sorted(passed):
        if case_id not in draw.chosen:
            unused[by_id[case_id].category].append(case_id)
    for ids in unused.values():
        rng.shuffle(ids)
    while len(draw.chosen) < size and any(unused.values()):
        have = Counter(by_id[c].category for c in draw.chosen)
        # The category furthest below its share of the dataset goes next.
        category = max(
            (c for c in sorted(unused) if unused[c]),
            key=lambda c: share[c] / len(by_id) * size - have[c],
        )
        draw.add(passed[unused[category].pop()])
    if len(draw.chosen) < size:
        raise ConfigError(f"only {len(draw.chosen)} answers available for a sample of {size}")

    ordered = [draw.chosen[c] for c in sorted(draw.chosen)]
    rng.shuffle(ordered)
    return Sample(
        seed=seed,
        judge_pass_threshold=JUDGE_PASS_THRESHOLD,
        dataset_id=dataset_id,
        judge_model=judge_model,
        judge_fingerprint=fingerprint,
        run_ids=sorted({a.run_id for a in judged}),
        git_sha=git_sha,
        population={m: _population(judged, m) for m in METRICS},
        items=[_item(i, a, by_id[a.case_id]) for i, a in enumerate(ordered, start=1)],
    )


def _population(answers: Sequence[StoredAnswer], metric: Metric) -> Population:
    verdicts = [v for a in answers if (v := a.passes(metric)) is not None]
    return Population(scored=len(verdicts), failed=verdicts.count(False))


def _item(number: int, a: StoredAnswer, case: Case) -> SampleItem:
    return SampleItem(
        item_id=f"a{number:02d}",
        case_id=a.case_id,
        category=case.category,
        question=case.input,
        expected_answer=case.expected_answer,
        answer=a.answer,
        retrieved_context=a.retrieved_context,
        tools=[_tool_line(c) for c in a.tool_calls],
        run_id=a.run_id,
        version_id=a.version_id,
        repeat_idx=a.repeat_idx,
        judge_scores={m: a.score(m) for m in METRICS},
    )


def write_sample(path: Path, sample: Sample) -> str:
    """Write a NEW sample file and return its id. Never overwrites: labels refer to it by hash."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as fh:
            fh.write(sample.model_dump_json(indent=1) + "\n")
    except FileExistsError:
        raise ConfigError(f"{path} already exists: labels may refer to it") from None
    return read_sample(path)[0]


def read_sample(path: Path) -> tuple[str, Sample]:
    """(sample id, sample). The id is the file's content hash."""
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"cannot read the sample {path} ({type(exc).__name__})") from None
    try:
        sample = Sample.model_validate_json(data)
    except ValidationError:
        raise ConfigError(f"{path} is not a judge-validation sample") from None
    return hashlib.sha256(data).hexdigest(), sample
