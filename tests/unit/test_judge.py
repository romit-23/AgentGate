"""Judge scorers: DeepEval wiring, the LiteLLM judge wrapper, and the rules that skip the judge.

No network: DeepEval gets a fake model, and JudgeLLM gets a patched `litellm.acompletion`.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from typing import Any

import litellm
import pytest
from deepeval.models import DeepEvalBaseLLM
from pydantic import BaseModel

from agentgate.adapters.base import Case, ToolCallRecord, Trajectory
from agentgate.scorers.judge import DeepEvalJudge, JudgeError, JudgeLLM, tool_evidence
from agentgate.scorers.rubrics import JUDGE_PROMPTS, judge_fingerprint

PROMPTS = JUDGE_PROMPTS["judge-v1"]


class FakeJudgeLLM(DeepEvalBaseLLM):  # type: ignore[no-untyped-call]
    """Returns canned schema objects by schema class name; counts calls."""

    def __init__(self, canned: dict[str, dict[str, Any]]) -> None:
        self.canned = canned
        self.calls: list[str] = []
        super().__init__("fake-judge")

    def load_model(self, *args: Any, **kwargs: Any) -> FakeJudgeLLM:
        return self

    def generate(self, *args: Any, **kwargs: Any) -> str:
        raise NotImplementedError

    async def a_generate(self, prompt: str, schema: type[BaseModel] | None = None) -> Any:
        assert schema is not None
        self.calls.append(schema.__name__)
        return schema.model_validate(self.canned[schema.__name__])

    def get_model_name(self, *args: Any, **kwargs: Any) -> str:
        return "fake-judge"

    def supports_log_probs(self) -> bool:
        return False


CANNED: dict[str, dict[str, Any]] = {
    "ReasonScore": {"score": 8, "reason": "mostly right"},
    "Truths": {"truths": ["Pro is $96 per seat.", "Annual billing is 10% off."]},
    "Claims": {"claims": ["Pro is $96.", "Annual is 10% off.", "Pro includes GPUs."]},
    "Verdicts": {"verdicts": [{"verdict": "yes"}, {"verdict": "yes"}, {"verdict": "no"}]},
}


def _case(**kw: object) -> Case:
    base: dict[str, object] = {
        "id": "gold-021",
        "category": "multi_hop",
        "input": "12 Pro seats, annual?",
        "expected_answer": "$1,036.80",
    }
    return Case.model_validate({**base, **kw})


def _traj(answer: str | None = "$1,036.80", context: list[str] | None = None) -> Trajectory:
    return Trajectory(
        version_id="v",
        session_id="s",
        final_answer=answer,
        retrieved_context=["Pro is $96 per seat."] if context is None else context,
    )


def _judge(fake: FakeJudgeLLM) -> DeepEvalJudge:
    return DeepEvalJudge(fake, PROMPTS)


# --- DeepEval wiring ---------------------------------------------------------------------


async def test_answer_correctness_uses_geval_score_out_of_ten() -> None:
    fake = FakeJudgeLLM(CANNED)
    score = await _judge(fake).answer_correctness(_case(), _traj())
    assert score.score == pytest.approx(0.8)
    assert score.error is None
    assert fake.calls == ["ReasonScore"]  # evaluation steps are fixed: no step-generation call


async def test_groundedness_is_share_of_supported_claims() -> None:
    fake = FakeJudgeLLM(CANNED)
    score = await _judge(fake).groundedness(_case(), _traj())
    assert score.score == pytest.approx(2 / 3)
    assert sorted(fake.calls) == ["Claims", "Truths", "Verdicts"]  # include_reason=False


async def test_empty_answer_scores_zero_without_a_judge_call() -> None:
    fake = FakeJudgeLLM(CANNED)
    j = _judge(fake)
    assert (await j.answer_correctness(_case(), _traj(answer=""))).score == 0.0
    assert (await j.answer_correctness(_case(), _traj(answer=None))).score == 0.0
    assert fake.calls == []


@pytest.mark.parametrize(
    ("case_kw", "traj_kw"),
    [
        ({}, {"answer": ""}),
        ({}, {"context": []}),
        ({"category": "out_of_kb"}, {}),
    ],
)
async def test_groundedness_not_applicable(
    case_kw: dict[str, object], traj_kw: dict[str, Any]
) -> None:
    fake = FakeJudgeLLM(CANNED)
    score = await _judge(fake).groundedness(_case(**case_kw), _traj(**traj_kw))
    assert score.score is None
    assert score.error is None
    assert fake.calls == []


async def test_judge_failure_becomes_an_error_score() -> None:
    class Broken(FakeJudgeLLM):  # type: ignore[no-untyped-call]
        async def a_generate(self, prompt: str, schema: type[BaseModel] | None = None) -> Any:
            raise JudgeError("judge call failed (ServiceUnavailableError, HTTP 503)")

    j = _judge(Broken(CANNED))
    score = await j.answer_correctness(_case(), _traj())
    assert score.score is None
    assert score.error == "JudgeError"
    assert j.errors == 1


# --- JudgeLLM over litellm ---------------------------------------------------------------


class _ProviderError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status} from 10.0.0.5")
        self.status_code = status


def _response(text: str) -> Any:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Scripted litellm.acompletion: a list of responses/exceptions, consumed in order."""
    state: dict[str, Any] = {"script": [], "calls": []}

    async def fake_acompletion(**kwargs: Any) -> Any:
        state["calls"].append(kwargs)
        step = state["script"].pop(0) if len(state["script"]) > 1 else state["script"][0]
        if isinstance(step, Exception):
            raise step
        return _response(step)

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.0)
    return state


def _llm(sleeps: list[float] | None = None) -> JudgeLLM:
    async def no_sleep(s: float) -> None:
        if sleeps is not None:
            sleeps.append(s)

    return JudgeLLM(
        "gemini/gemma-4-31b-it",
        None,
        semaphore=asyncio.Semaphore(2),
        backoff_s=1.0,
        max_attempts=3,
        sleep=no_sleep,
    )


class _Score(BaseModel):
    score: int
    reason: str


async def test_fenced_json_is_parsed_into_the_schema(provider: dict[str, Any]) -> None:
    provider["script"] = ['```json\n{"score": 7, "reason": "ok"}\n```']
    llm = _llm()
    out = await llm.a_generate("grade this", schema=_Score)
    assert out == _Score(score=7, reason="ok")
    call = provider["calls"][0]
    assert call["temperature"] == 0.0
    assert call["model"] == "gemini/gemma-4-31b-it"
    assert llm.calls == 1


async def test_retries_transient_errors_then_succeeds(
    provider: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    provider["script"] = [_ProviderError(503), _ProviderError(503), '{"score": 9, "reason": "r"}']
    sleeps: list[float] = []
    out = await _llm(sleeps).a_generate("p", schema=_Score)
    assert out.score == 9
    assert len(provider["calls"]) == 3
    assert len(sleeps) == 2
    assert sleeps[1] > sleeps[0]
    assert sum(r.getMessage() == "judge.retry" for r in caplog.records) == 2


async def test_gives_up_with_a_redacted_error(provider: dict[str, Any]) -> None:
    provider["script"] = [_ProviderError(503)]
    with pytest.raises(JudgeError) as info:
        await _llm().a_generate("p", schema=_Score)
    assert "HTTP 503" in str(info.value)
    assert "10.0.0.5" not in str(info.value)
    assert len(provider["calls"]) == 3


async def test_non_transient_error_is_not_retried(provider: dict[str, Any]) -> None:
    provider["script"] = [_ProviderError(400)]
    with pytest.raises(JudgeError):
        await _llm().a_generate("p", schema=_Score)
    assert len(provider["calls"]) == 1


async def test_identical_prompts_are_answered_once(provider: dict[str, Any]) -> None:
    provider["script"] = ['{"score": 5, "reason": "r"}']
    llm = _llm()
    results = await asyncio.gather(*(llm.a_generate("same", schema=_Score) for _ in range(3)))
    again = await llm.a_generate("same", schema=_Score)
    assert all(r.score == 5 for r in [*results, again])
    assert len(provider["calls"]) == 1
    assert llm.calls == 1


async def test_returns_text_without_schema(provider: dict[str, Any]) -> None:
    provider["script"] = ["plain"]
    assert await _llm().a_generate("p") == "plain"


async def test_judge_llm_drives_a_real_geval(provider: dict[str, Any]) -> None:
    provider["script"] = ['```json\n{"score": 10, "reason": "exact"}\n```']
    j = DeepEvalJudge(_llm(), PROMPTS)
    score = await j.answer_correctness(_case(), _traj())
    assert score.score == pytest.approx(1.0)
    assert "evaluation steps" in provider["calls"][0]["messages"][0]["content"].lower()


# --- environment and fingerprint ---------------------------------------------------------


def test_deepeval_telemetry_is_off() -> None:
    assert os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] == "YES"


def test_fingerprint_changes_with_model_or_version() -> None:
    a = judge_fingerprint("gemini/gemma-4-31b-it", "judge-v1")
    assert a == judge_fingerprint("gemini/gemma-4-31b-it", "judge-v1")
    assert a != judge_fingerprint("gemini/gemini-3.8-flash", "judge-v1")
    assert len(a) == 16


def test_unknown_judge_version_is_rejected() -> None:
    with pytest.raises(KeyError):
        judge_fingerprint("m", "judge-v999")


async def test_concurrent_identical_failing_prompts_share_one_retry_sequence(
    provider: dict[str, Any],
) -> None:
    provider["script"] = [_ProviderError(503)]
    llm = _llm()
    results = await asyncio.gather(
        *(llm.a_generate("same", schema=_Score) for _ in range(3)), return_exceptions=True
    )
    assert all(isinstance(r, JudgeError) for r in results)
    assert len(provider["calls"]) == 3  # one sequence of 3 attempts, not 3 x 3


async def test_failures_are_not_cached(provider: dict[str, Any]) -> None:
    provider["script"] = [_ProviderError(503)]
    llm = _llm()
    with pytest.raises(JudgeError):
        await llm.a_generate("p", schema=_Score)
    provider["script"] = ['{"score": 6, "reason": "r"}']
    assert (await llm.a_generate("p", schema=_Score)).score == 6


async def test_faithfulness_caps_truth_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    from deepeval.metrics import FaithfulnessMetric as real

    seen: dict[str, Any] = {}

    def spy(**kwargs: Any) -> Any:
        seen.update(kwargs)
        return real(**kwargs)

    monkeypatch.setattr("agentgate.scorers.judge.FaithfulnessMetric", spy)
    await _judge(FakeJudgeLLM(CANNED)).groundedness(_case(), _traj())
    assert seen["truths_extraction_limit"] == PROMPTS.faithfulness_truths_limit
    assert PROMPTS.faithfulness_truths_limit is not None


# --- judge-v2 / judge-v3 (ADR 0009) --------------------------------------------------------


def _call(name: str, output: str, status: str = "ok", **kw: Any) -> ToolCallRecord:
    return ToolCallRecord.model_validate(
        {
            "name": name,
            "args": kw.pop("args", {}),
            "status": status,
            "output_preview": output,
            "latency_ms": 1.0,
            **kw,
        }
    )


CALC = _call("calculator", "259.2", args={"expression": "15*24*0.80*0.90"})
EMAIL = _call("send_email", "Email sent to ana@example.com.", args={"body": "the sky is green"})
SEARCH = _call("search_kb", "<doc>", doc_ids=["pricing-001"], args={"query": "q"})


def _tool_traj(*calls: ToolCallRecord) -> Trajectory:
    return _traj(answer="$259.20").model_copy(update={"tool_calls": list(calls)})


def test_judge_v1_is_frozen() -> None:
    """Cached baselines and the stored scores are keyed by this fingerprint."""
    assert judge_fingerprint("openai/gpt-5.2", "judge-v1") == "6df7258fc3ff405d"


def test_each_version_has_its_own_fingerprint_and_the_same_correctness_prompt() -> None:
    assert len({judge_fingerprint("m", v) for v in JUDGE_PROMPTS}) == len(JUDGE_PROMPTS)
    assert len({p.correctness_steps for p in JUDGE_PROMPTS.values()}) == 1


def test_tool_evidence_shows_results_but_not_agent_written_text() -> None:
    (doc,) = tool_evidence(_tool_traj(SEARCH, CALC, EMAIL), ("calculator",))
    assert "calculator was called with expression = 15*24*0.80*0.90 and returned 259.2" in doc
    assert "Email sent to ana@example.com." in doc
    assert "sky is green" not in doc  # an email body must not become evidence for the answer
    assert "<doc>" not in doc  # retrieval is already in the retrieved context


def test_tool_evidence_names_unsuccessful_calls() -> None:
    rejected = _call("send_email", "nothing was sent.", status="rejected")
    (doc,) = tool_evidence(_tool_traj(rejected), ())
    assert "ended with status rejected: nothing was sent." in doc
    assert tool_evidence(_tool_traj(SEARCH), ()) == []
    assert tool_evidence(_tool_traj(), ()) == []


async def _groundedness(
    monkeypatch: pytest.MonkeyPatch, version: str, verdicts: list[str]
) -> tuple[float | None, list[str]]:
    from deepeval.metrics import FaithfulnessMetric

    contexts: list[list[str]] = []
    original = FaithfulnessMetric.a_measure

    async def spy(self: Any, test_case: Any, *args: Any, **kw: Any) -> Any:
        contexts.append(list(test_case.retrieval_context))
        return await original(self, test_case, *args, **kw)

    canned = {**CANNED, "Verdicts": {"verdicts": [{"verdict": v} for v in verdicts]}}
    judge = DeepEvalJudge(FakeJudgeLLM(canned), JUDGE_PROMPTS[version])
    with monkeypatch.context() as patch:
        patch.setattr(FaithfulnessMetric, "a_measure", spy)
        score = await judge.groundedness(_case(), _tool_traj(SEARCH, CALC))
    return score.score, contexts[0]


async def test_only_newer_versions_see_the_calculator(monkeypatch: pytest.MonkeyPatch) -> None:
    for version, sees in (("judge-v1", False), ("judge-v2", True), ("judge-v3", True)):
        _, context = await _groundedness(monkeypatch, version, ["yes"])
        assert any("259.2" in c for c in context) is sees
        assert context[-1] == "Pro is $96 per seat."  # the retrieved text is always there


async def test_unsupported_claims_count_only_from_judge_v3(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scores = {
        v: (await _groundedness(monkeypatch, v, ["yes", "borderline"]))[0] for v in JUDGE_PROMPTS
    }
    assert scores == {"judge-v1": 1.0, "judge-v2": 1.0, "judge-v3": 0.5}


async def test_v2_and_v3_send_the_same_prompts(provider: dict[str, Any]) -> None:
    """So scoring both versions of an answer costs the same as scoring one."""
    provider["script"] = [
        '{"truths": ["t"]}',
        '{"claims": ["c"]}',
        '{"verdicts": [{"verdict": "borderline"}]}',
    ]
    llm = _llm()
    trajectory = _tool_traj(CALC)
    v2 = await DeepEvalJudge(llm, JUDGE_PROMPTS["judge-v2"]).groundedness(_case(), trajectory)
    v3 = await DeepEvalJudge(llm, JUDGE_PROMPTS["judge-v3"]).groundedness(_case(), trajectory)
    assert (v2.score, v3.score) == (1.0, 0.0)
    assert llm.calls == 3
