# ADR 0003: Run the agent, judge and embeddings on OpenAI

- **Status:** Accepted
- **Date:** 2026-11-26
- **Supersedes:** the Gemini/Gemma choices for agent, judge and embeddings in CLAUDE.md's decisions table (2026-11-23/24)

## Context
The official M3 baseline could not be produced on the Google stack:

- **Judge.** `gemini/gemma-4-31b-it` failed 2/3 and then 3/3 judge calls in the 3-case capacity probes on 2026-11-25 (cutoff: at most 1/3). Every Gemini Flash model had already returned 503 "high demand" on 2026-11-24.
- **Key.** On 2026-11-26 the replacement Google key returned `403 PERMISSION_DENIED` (`ACCESS_DENIED` on `generativelanguage.googleapis.com`) for the agent model, the judge and the list-models endpoint. Every call through the Gemini API was blocked, including the KB embeddings.
- The Anthropic key returned 401. The OpenRouter key is free tier with no credit. The OpenAI key worked for chat and for 768-dim embeddings.

## Decision
| Role | Model | Notes |
|---|---|---|
| Agent | `openai/gpt-4o-mini` | Tool calling, provider-default sampling (recorded as "default" in the version tuple). |
| Judge | `openai/gpt-4.1-mini`, temperature 0, prompts `judge-v1`, 60 s per-call timeout | Different model from the agent (asserted at startup). |
| Embeddings | `openai/text-embedding-3-small` at 768 dims, L2-normalized | Same `vector(768)` column, so no migration. KB re-ingested (70 docs, 75 chunks). |
| Stronger demo candidate | `openai/gpt-4.1` | |

`provider_api_key` moved to `agents/research_assistant/settings.py`. It now maps `openai/*` to `OPENAI_API_KEY` for both the chat model and the embedder (the embedder used to hard-wire the Gemini key). Switching back to Gemini or Claude is a config change.

## Consequences
- **Same-vendor judge.** The agent and the judge are now both OpenAI models. They're different models, but self-preference bias is more likely than with a cross-family judge. The M7 judge-validation check (κ ≥ 0.6 against hand labels) is the guard on this and can't be cut. Re-evaluating with a cross-family judge (Gemini or Claude, once a working key exists) is listed in docs/TODO.md.
- **New judge fingerprint and agent version.** Results from the Gemini/Gemma era aren't comparable with these and must not be used as a baseline.
- **Speed and reliability.** The 3-case probe on 2026-11-26: 0/3 judge errors, 0/3 infra errors, p95 latency 3.4 s, $0.0010 agent + $0.0062 judge.
- **Cost.** The judge is no longer free. At the measured ~$0.002 judge cost per case-run, a 150-run gate costs about $0.30 in judge cost, which stays inside the ≤ $1 per gate run budget.

## Amendment 2026-11-27: GPT-5.2+ models

The first OpenAI baseline (`gpt-4o-mini` agent, `gpt-4.1-mini` judge; docs/benchmarks/runs/2026-11-26-A-…) is kept as the "previous generation" reference. The stack moves to GPT-5.2+ models:

| Role | Model | Price per 1M tokens (in / out) |
|---|---|---|
| Agent | `openai/gpt-5.4-mini` | $0.75 / $4.50 |
| Judge | `openai/gpt-5.2`, temperature 0, `judge-v1` | $1.75 / $14.00 |
| Stronger demo candidate | `openai/gpt-5.4` | $2.50 / $15.00 |

- **Constraint.** The judge must accept `temperature=0`. A capability probe on 2026-11-27 found that `gpt-5.2`, `5.4`, `5.4-mini` and `5.4-nano` accept it, while `gpt-5.5`, `5.6-luna`, `5.6-sol` and `5.6-terra` reject it (LiteLLM `UnsupportedParamsError`). All of them support tool calling, and LiteLLM has prices for all of them, so cost tracking keeps working.
- **Why this pairing.** A full-size judge grading a smaller agent. The two models are different, as the config requires.
- **Budget.** Raised from $1 to **$3 per gate run**. The 3-case probe measured the judge at $0.0128 per case-run, so a 150-run gate costs about $2.20 ($0.28 agent + $1.92 judge). At $2 the run would stop partway as `budget_exceeded`.
- **Probe** (run `7c61f7ef`, 3 cases, K=1): every metric 1.00, 0 errors, p95 6.4 s, $0.0055 agent + $0.0383 judge.
- **Outcome** (2026-11-27): the full run B and a control run C (old agent, new judge) are in docs/benchmarks/RESULTS.md. The new agent adds +0.098 answer_correctness (same judge), and the new judge removes the groundedness artefact while agreeing with the old judge on correctness (Δ −0.006). A full run costs $1.71, under the $2.20 projected from the probe.
