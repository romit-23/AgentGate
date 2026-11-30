"""Small judge-validation samples for the labeler and agreement tests."""

from __future__ import annotations

from agentgate.validation.sample import Population, Sample, SampleItem

SAMPLE_ID = "s" * 64
RUN_SENTINEL = "run-id-sentinel"
VERSION_SENTINEL = "version-sentinel"


def make_item(number: int, correctness: float = 0.9, grounded: float | None = 1.0) -> SampleItem:
    return SampleItem(
        item_id=f"a{number:02d}",
        case_id=f"gold-{number:03d}",
        category="factual",
        question=f"Question {number}?",
        expected_answer=f"Expected {number}",
        answer=f"The price is $96. [pricing-00{number % 10}]",
        retrieved_context=[f"passage for {number}"] if grounded is not None else [],
        tools=["calculator(expression=1+1) [ok] -> 2"],
        run_id=RUN_SENTINEL,
        version_id=VERSION_SENTINEL,
        repeat_idx=0,
        judge_scores={"answer_correctness": correctness, "groundedness": grounded},
    )


def make_sample(items: list[SampleItem], fail_share: float = 0.1) -> Sample:
    pop = Population(scored=1000, failed=round(1000 * fail_share))
    return Sample(
        seed=1,
        judge_pass_threshold=0.7,
        dataset_id="d" * 64,
        judge_model="openai/judge",
        judge_fingerprint="fp",
        run_ids=["run-1"],
        git_sha="abc",
        population={"answer_correctness": pop, "groundedness": pop},
        items=items,
    )
