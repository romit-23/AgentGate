# ADR 0002: How the LLM judge is integrated

- **Status:** Accepted
- **Date:** 2026-11-24

## Decision
The judge-based metrics (`answer_correctness` with DeepEval GEval, `groundedness` with DeepEval Faithfulness) run through our own `JudgeLLM`, a `DeepEvalBaseLLM` subclass over `litellm.acompletion` (`agentgate/scorers/judge.py`). We don't use DeepEval's bundled `LiteLLMModel`.

The judge model, prompt version and timeout are pinned in `agentgate.yaml`. Which model and why is recorded in CLAUDE.md's decisions table.

## Why our own wrapper
- **Retries.** Gemini returns bursts of 503 "high demand", and calls sometimes hang. `JudgeLLM` retries 408/429/5xx and timeouts with backoff (6 attempts), under a per-run concurrency limit. `LiteLLMModel` has neither.
- **Determinism and cost.** Temperature is fixed at 0 in code, not just in config. Identical prompts within a run are answered once, from an in-memory cache: at temperature 0 the same prompt should give the same verdict, and Faithfulness re-extracts the same context's "truths" across repeats.
- **Compatibility.** `LiteLLMModel` sends `response_format=<schema>`, which not every judge model supports. We parse the JSON ourselves (DeepEval's `trimAndLoadJson` handles Gemma's ```json fences) and validate it against the schema DeepEval asks for.
- **Redaction.** Provider errors become `JudgeError("... (Type, HTTP 503)")`, with no hosts or bodies, matching the agent's `LLMError`.

## Other choices
- **Fresh metric objects per call.** GEval and Faithfulness keep state (`score`, `reason`, verdicts), so sharing one instance across concurrent cases would mix results.
- **GEval gets fixed `evaluation_steps`** (`agentgate/scorers/rubrics.py`, `judge-v1`), so DeepEval never generates its own steps. That saves a call, and the rubric can't drift between runs.
- **Faithfulness runs with `include_reason=False`.** That's 3 judge calls instead of 4. The verdicts are kept and the prose reason is dropped.
- **Judge fingerprint.** Results are keyed by `judge_fingerprint`: the model, the version label, the rubric text, the DeepEval version and the temperature. DeepEval's internal templates change between releases, so `deepeval` is pinned exactly (`==4.3.5`), and an upgrade shows up as a new fingerprint rather than as a silent change in scores.
- **Privacy.** DeepEval sends telemetry unless `DEEPEVAL_TELEMETRY_OPT_OUT=YES` is set before it's imported. `judge.py` sets it, and so do the test conftest and `.env.example`. DeepEval's auto-registered pytest plugin is disabled (`-p no:deepeval`).
- **What the judge doesn't see.** It isn't called when the deterministic outcome is already known: an empty answer scores 0 for correctness, and groundedness doesn't apply without retrieved context or for out-of-KB refusals.

## Consequences
- The judge is slow at the moment: Gemma 4 31B measured ~4 tokens/s, 45–66 s per call. A full 50-case run takes tens of minutes. Use `--limit` for smoke runs (see docs/TODO.md).
- A judge failure leaves that metric `None` for the case-run, counts toward `judge_error_rate`, and never becomes a 0.
