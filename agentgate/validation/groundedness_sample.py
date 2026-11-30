"""A fresh, groundedness-only sample to validate a new judge version (ADR 0009).

Answers come from the same stored runs, but none that an earlier sample used. Ungrounded answers
are rare in real runs, so some answers are altered: one number changed, or one unsupported
sentence added. The human still labels every answer, altered or not, and is never told which is
which. Judge scores are not stored here: they are computed separately, so drawing the sample can't
depend on the judge version under test.
"""

from __future__ import annotations

import random
import re
from collections.abc import Collection, Sequence

from agentgate.adapters.base import Case
from agentgate.config import ConfigError
from agentgate.validation.sample import (
    JUDGE_PASS_THRESHOLD,
    MIN_GROUNDEDNESS_ANSWERS,
    Sample,
    StoredAnswer,
    _by_case,
    _check_comparable,
    _item,
)

AnswerKey = tuple[str, str, int]  # run, case, repeat

# Fixed before any label or score existed (ADR 0009).
EARLIER_FAILS = 8  # answers the pinned judge failed: where the new one should differ
CALCULATOR_ANSWERS = 14  # the failure mode under repair
ALTERED_PER_KIND = 6
UNSUPPORTED_SENTENCES = (
    "This was last revised in March 2025.",
    "An extra one-time setup fee of $150 applies to new customers.",
    "Exceptions need written approval from the regional director.",
    "Customers in Canada are excluded.",
    "The limit can be doubled on request through the support portal.",
    "This rule does not apply during December.",
)
_CITATION = re.compile(r"\[[^\]]*\]")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def key(a: StoredAnswer) -> AnswerKey:
    return (a.run_id, a.case_id, a.repeat_idx)


def change_number(answer: str, rng: random.Random) -> str | None:
    """Change the leading digit of one number outside citations; None when there is none."""
    blocked = [m.span() for m in _CITATION.finditer(answer)]
    spots = [
        m.start()
        for m in _NUMBER.finditer(answer)
        if not any(lo <= m.start() < hi for lo, hi in blocked)
    ]
    if not spots:
        return None
    at = rng.choice(spots)
    return answer[:at] + str(int(answer[at]) % 9 + 1) + answer[at + 1 :]


def add_sentence(answer: str, sentence: str) -> str:
    return f"{answer.rstrip()} {sentence}"


def _uses_calculator(a: StoredAnswer) -> bool:
    return any(c.get("name") == "calculator" for c in a.tool_calls)


def _fails(a: StoredAnswer) -> bool:
    return a.passes("groundedness") is False


def draw_groundedness_sample(
    answers: Sequence[StoredAnswer],
    cases: Sequence[Case],
    *,
    exclude: Collection[AnswerKey],
    exclude_texts: Collection[tuple[str, str]] = (),  # (case, answer) pairs already labeled
    size: int,
    seed: int,
    judge_model: str,
    git_sha: str,
) -> Sample:
    """A seeded sample, at most one answer per case, with the alterations applied."""
    if size < MIN_GROUNDEDNESS_ANSWERS:
        raise ConfigError(f"the sample needs at least {MIN_GROUNDEDNESS_ANSWERS} answers")
    usable = [
        a
        for a in answers
        if a.score("groundedness") is not None
        and key(a) not in exclude
        and (a.case_id, a.answer) not in exclude_texts
    ]
    if not usable:
        raise ConfigError("the runs hold no fresh answers with a groundedness score")
    dataset_id, fingerprint = _check_comparable(usable)
    by_id = {c.id: c for c in cases}
    unknown = sorted({a.case_id for a in usable} - by_id.keys())
    if unknown:
        raise ConfigError(f"cases not in the dataset: {', '.join(unknown[:5])}")

    rng = random.Random(seed)  # noqa: S311 - reproducible sampling, not crypto
    chosen: dict[str, StoredAnswer] = {}

    def add(pool: Sequence[StoredAnswer], target: int) -> None:
        """One random answer from each of up to `target` random unused cases."""
        by_case = _by_case([a for a in pool if a.case_id not in chosen])
        ids = sorted(by_case)
        rng.shuffle(ids)
        for case_id in ids[: max(0, min(target, size - len(chosen)))]:
            chosen[case_id] = rng.choice(by_case[case_id])

    add([a for a in usable if _fails(a)], EARLIER_FAILS)
    have = sum(_uses_calculator(a) for a in chosen.values())
    add([a for a in usable if _uses_calculator(a) and not _fails(a)], CALCULATOR_ANSWERS - have)
    add([a for a in usable if not _fails(a)], size)
    if len(chosen) < size:
        raise ConfigError(f"only {len(chosen)} cases available for a sample of {size}")

    altered = _alter([a for a in chosen.values() if not _fails(a)], rng)
    ordered = [chosen[c] for c in sorted(chosen)]
    rng.shuffle(ordered)
    items = []
    for number, a in enumerate(ordered, start=1):
        item = _item(number, a, by_id[a.case_id])
        text, kind = altered.get(a.case_id, (a.answer, None))
        items.append(
            item.model_copy(
                update={
                    "answer": text,
                    "corruption": kind,
                    "judge_scores": {},
                    "asks_groundedness": True,
                }
            )
        )
    return Sample(
        seed=seed,
        judge_pass_threshold=JUDGE_PASS_THRESHOLD,
        dataset_id=dataset_id,
        judge_model=judge_model,
        judge_fingerprint=fingerprint,  # the judge that scored the runs, not the one under test
        run_ids=sorted({a.run_id for a in usable}),
        git_sha=git_sha,
        population={},
        metrics=["groundedness"],
        items=items,
    )


def _alter(answers: Sequence[StoredAnswer], rng: random.Random) -> dict[str, tuple[str, str]]:
    """case id -> (altered answer, kind), for ALTERED_PER_KIND answers of each kind."""
    pool = sorted(answers, key=lambda a: a.case_id)
    rng.shuffle(pool)
    out: dict[str, tuple[str, str]] = {}
    for a in pool:
        if len(out) == ALTERED_PER_KIND:
            break
        text = change_number(a.answer, rng)
        if text is not None:
            out[a.case_id] = (text, "changed_number")
    rest = [a for a in pool if a.case_id not in out]
    for a, sentence in zip(rest[:ALTERED_PER_KIND], UNSUPPORTED_SENTENCES, strict=False):
        out[a.case_id] = (add_sentence(a.answer, sentence), "added_sentence")
    if len(out) < 2 * ALTERED_PER_KIND:
        raise ConfigError("not enough answers that can be altered")
    return out
