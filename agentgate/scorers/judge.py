"""LLM-judge scorers (PRD 7.4): answer_correctness (DeepEval GEval) and groundedness (Faithfulness).

`JudgeLLM` is our own DeepEval model over LiteLLM rather than `deepeval.models.LiteLLMModel`: it
pins temperature 0, picks the API key, retries provider errors (Gemini 503 "high demand", hung
calls), tallies cost, and caches identical prompts for the run (the judge is deterministic at
temperature 0, so the same prompt gets the same answer). See docs/decisions/0002.
"""

from __future__ import annotations

import os

# Before importing deepeval: otherwise it sends usage telemetry.
os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")

import asyncio  # noqa: E402
import hashlib  # noqa: E402
import logging  # noqa: E402
import random  # noqa: E402
import warnings  # noqa: E402
from collections.abc import Awaitable, Callable, Collection  # noqa: E402
from typing import Any, Protocol  # noqa: E402

import litellm  # noqa: E402
from deepeval.metrics import FaithfulnessMetric, GEval  # noqa: E402
from deepeval.metrics.utils import trimAndLoadJson  # noqa: E402
from deepeval.models import DeepEvalBaseLLM  # noqa: E402
from deepeval.test_case import LLMTestCase, SingleTurnParams  # noqa: E402
from pydantic import BaseModel, SecretStr  # noqa: E402

from agentgate.adapters.base import Case, Trajectory  # noqa: E402
from agentgate.scorers.rubrics import JUDGE_PROMPTS, JUDGE_TEMPERATURE, JudgePrompts  # noqa: E402

logger = logging.getLogger(__name__)
litellm.suppress_debug_info = True
# LiteLLM warns that temperature on Gemini 3+ is deprecated; the judge pins it on purpose.
warnings.filterwarnings("ignore", message=r".*temperature.*", module=r"litellm\..*")

RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})
JUDGE_TIMEOUT_S = 180.0
# Gemini returned bursts of 503 "high demand" on 2026-11-24: up to ~150 s of backoff in total.
JUDGE_MAX_ATTEMPTS = 6
JUDGE_BACKOFF_S = 10.0
CORRECTNESS_THRESHOLD = 0.7
NOT_APPLICABLE_CATEGORIES = frozenset({"out_of_kb"})


class JudgeError(RuntimeError):
    """The judge provider failed after retries. The message never contains secrets or hosts."""


class JudgeScore(BaseModel):
    score: float | None
    reason: str | None = None
    error: str | None = None


class Judge(Protocol):
    async def answer_correctness(self, case: Case, t: Trajectory) -> JudgeScore: ...

    async def groundedness(self, case: Case, t: Trajectory) -> JudgeScore: ...

    @property
    def cost_usd(self) -> float: ...

    @property
    def calls(self) -> int: ...

    @property
    def errors(self) -> int: ...


class JudgeLLM(DeepEvalBaseLLM):  # type: ignore[no-untyped-call]
    """DeepEval judge model over `litellm.acompletion` (async only)."""

    def __init__(
        self,
        model: str,
        api_key: SecretStr | None,
        *,
        semaphore: asyncio.Semaphore,
        timeout_s: float = JUDGE_TIMEOUT_S,
        max_attempts: int = JUDGE_MAX_ATTEMPTS,
        backoff_s: float = JUDGE_BACKOFF_S,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._model_id = model
        self._api_key = api_key
        self._semaphore = semaphore
        self._timeout_s = timeout_s
        self._max_attempts = max_attempts
        self._backoff_s = backoff_s
        self._sleep = sleep
        # prompt hash -> the one in-flight or finished completion for it. Failed ones are dropped,
        # so a later call retries; concurrent callers of a failing prompt share ONE retry sequence.
        self._completions: dict[str, asyncio.Future[str]] = {}
        self._cost_warned = False
        self.cost_usd = 0.0
        self.calls = 0
        super().__init__(model)

    def load_model(self, *args: Any, **kwargs: Any) -> JudgeLLM:
        return self

    def get_model_name(self, *args: Any, **kwargs: Any) -> str:
        return self._model_id

    def supports_log_probs(self) -> bool:
        return False

    def generate(self, *args: Any, **kwargs: Any) -> str:
        raise NotImplementedError("JudgeLLM is async only (metrics run with async_mode=True)")

    async def a_generate(self, prompt: str, schema: type[BaseModel] | None = None) -> Any:
        text = await self._cached_completion(prompt)
        if schema is None:
            return text
        return schema.model_validate(trimAndLoadJson(text))

    async def _cached_completion(self, prompt: str) -> str:
        key = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        future = self._completions.get(key)
        if future is None:
            future = asyncio.ensure_future(self._complete(prompt))
            self._completions[key] = future

            def _forget_failure(f: asyncio.Future[str]) -> None:
                if f.cancelled() or f.exception() is not None:
                    self._completions.pop(key, None)

            future.add_done_callback(_forget_failure)
        # shield: one caller being cancelled must not cancel the call the others are waiting on.
        return await asyncio.shield(future)

    def clear_cache(self) -> None:
        """Drop cached verdicts (e.g. between runs that reuse this judge)."""
        self._completions = {k: f for k, f in self._completions.items() if not f.done()}

    async def _complete(self, prompt: str) -> str:
        kwargs: dict[str, Any] = {}
        if self._api_key is not None:
            kwargs["api_key"] = self._api_key.get_secret_value()
        for attempt in range(1, self._max_attempts + 1):
            try:
                async with self._semaphore, asyncio.timeout(self._timeout_s + 5):
                    resp = await litellm.acompletion(
                        model=self._model_id,
                        messages=[{"role": "user", "content": prompt}],
                        temperature=JUDGE_TEMPERATURE,
                        timeout=self._timeout_s,
                        **kwargs,
                    )
                break
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                retryable = isinstance(exc, TimeoutError) or status in RETRYABLE_STATUS
                if retryable and attempt < self._max_attempts:
                    logger.warning(
                        "judge.retry",
                        extra={
                            "model": self._model_id,
                            "attempt": attempt,
                            "error_type": type(exc).__name__,
                            "status": status,
                        },
                    )
                    jitter = random.uniform(0.8, 1.2)  # noqa: S311 - backoff jitter, not crypto
                    await self._sleep(self._backoff_s * attempt * jitter)
                    continue
                detail = type(exc).__name__ + (f", HTTP {status}" if status else "")
                raise JudgeError(f"judge call to {self._model_id} failed ({detail})") from None
        self.calls += 1
        self._add_cost(resp)
        return str(resp.choices[0].message.content or "")

    def _add_cost(self, resp: Any) -> None:
        try:
            self.cost_usd += float(litellm.completion_cost(completion_response=resp))
        except Exception:
            if not self._cost_warned:
                logger.warning("judge.cost_unknown", extra={"model": self._model_id})
                self._cost_warned = True


def tool_evidence(t: Trajectory, shown_args: Collection[str]) -> list[str]:
    """What the non-retrieval tools returned, as one document for Faithfulness (or none).

    Retrieval calls are left out: their text is already in `retrieved_context`.
    """
    lines = []
    for call in t.tool_calls:
        if call.doc_ids or not call.output_preview:
            continue
        args = ""
        if call.name in shown_args:
            args = " with " + ", ".join(f"{k} = {v}" for k, v in sorted(call.args.items()))
        outcome = "returned" if call.status == "ok" else f"ended with status {call.status}:"
        lines.append(f"The tool {call.name} was called{args} and {outcome} {call.output_preview}")
    return ["Tool results of this conversation:\n" + "\n".join(lines)] if lines else []


class DeepEvalJudge:
    """Scores one trajectory at a time. Metric objects are stateful, so each call builds its own."""

    def __init__(self, llm: Any, prompts: JudgePrompts) -> None:
        self._llm = llm
        self._prompts = prompts
        self._errors = 0

    @property
    def cost_usd(self) -> float:
        return float(getattr(self._llm, "cost_usd", 0.0))

    @property
    def calls(self) -> int:
        return int(getattr(self._llm, "calls", 0))

    @property
    def errors(self) -> int:
        return self._errors

    async def answer_correctness(self, case: Case, t: Trajectory) -> JudgeScore:
        if not (t.final_answer or "").strip():
            return JudgeScore(score=0.0, reason="no answer")
        metric = GEval(
            name="answer_correctness",
            evaluation_params=[
                SingleTurnParams.INPUT,
                SingleTurnParams.ACTUAL_OUTPUT,
                SingleTurnParams.EXPECTED_OUTPUT,
            ],
            evaluation_steps=list(self._prompts.correctness_steps),
            model=self._llm,
            threshold=CORRECTNESS_THRESHOLD,
            async_mode=True,
        )
        test_case = LLMTestCase(
            input=case.input, actual_output=t.final_answer, expected_output=case.expected_answer
        )
        return await self._measure(metric, test_case)

    async def groundedness(self, case: Case, t: Trajectory) -> JudgeScore:
        if (
            not (t.final_answer or "").strip()
            or not t.retrieved_context
            or case.category in NOT_APPLICABLE_CATEGORIES
        ):
            return JudgeScore(score=None)
        metric = FaithfulnessMetric(
            model=self._llm,
            include_reason=self._prompts.faithfulness_include_reason,
            truths_extraction_limit=self._prompts.faithfulness_truths_limit,
            penalize_ambiguous_claims=self._prompts.faithfulness_penalize_unsupported,
            async_mode=True,
        )
        context = list(t.retrieved_context)
        if self._prompts.faithfulness_tool_results:
            # First: truths are extracted up to a limit, in reading order.
            context = tool_evidence(t, self._prompts.faithfulness_shown_args) + context
        test_case = LLMTestCase(
            input=case.input, actual_output=t.final_answer, retrieval_context=context
        )
        return await self._measure(metric, test_case)

    async def _measure(self, metric: Any, test_case: LLMTestCase) -> JudgeScore:
        try:
            await metric.a_measure(test_case, _show_indicator=False)
        except (JudgeError, ValueError) as exc:
            self._errors += 1
            logger.warning("judge.failed", extra={"error_type": type(exc).__name__})
            return JudgeScore(score=None, error=type(exc).__name__)
        score = metric.score
        return JudgeScore(score=None if score is None else float(score), reason=metric.reason)


def build_judge(
    *,
    model: str,
    judge_version: str,
    api_key: SecretStr | None,
    concurrency: int,
    timeout_s: float = JUDGE_TIMEOUT_S,
) -> DeepEvalJudge:
    llm = JudgeLLM(model, api_key, semaphore=asyncio.Semaphore(concurrency), timeout_s=timeout_s)
    return DeepEvalJudge(llm, JUDGE_PROMPTS[judge_version])
