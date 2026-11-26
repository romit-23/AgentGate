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
