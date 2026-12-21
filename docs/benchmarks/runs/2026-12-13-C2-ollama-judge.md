# C2: local judge (Ollama `llama3.1:8b`) on the judge-validation sample `ea0795cf0727`

**Verdict: ❌ fail on both metrics.** Rescoring the same 35 hand-labeled answers the pinned judge
was validated on, the local judge reaches κ = 0.52 on answer correctness and κ = 0.13 on
groundedness (target 0.6). The opt-in config
[examples/configs/ollama-judge.yaml](../../../examples/configs/ollama-judge.yaml) therefore ships
with **both judge metrics warn-only**. The pinned judge (`openai/gpt-5.2`, `judge-v1`) is
unchanged. Cost $0. Raw data: [scores](../data/ollama-judge-scores-sample-v1.json),
[validation report](../data/ollama-judge-validation.json), [per-call log](../data/ollama-judge-calls.jsonl).

| | |
|---|---|
| Judge | `ollama_chat/llama3.1:8b` via LiteLLM 1.110.2, `judge-v1` prompts, temperature 0, fingerprint `700da989aeff38e5` (pinned judge: `6df7258fc3ff405d`) |
| Model | Ollama 0.33.3, `llama3.1:8b` id `46e0c10c039e` (weights blob `sha256:667b0c1932bc6ffc593ed1d03f895bf2dc8dc6df21db3042284a6f4416b06a29`), 8.0B, Q4_K_M, context 4096 (Ollama default) |
| Hardware | AMD Ryzen 7 5700G (8 cores / 16 threads), 13.6 GB RAM, no GPU (100% CPU). The machine was shared with other work (load average 8–15), so the times are pessimistic. |
| Sample | `evals/judge_validation/sample-v1.json` (`ea0795cf0727`), 35 answers from 8 stored runs, the one behind [the M7 judge validation](2026-11-30-M7-judge-validation.md) |
| Labels | `evals/human_labels.jsonl`: the same 35 blind human labels, unchanged |
| Method | `evals/analysis/rescore_offline.py` → `agentgate/validation/offline.py`: the gate's own `DeepEvalJudge` / `JudgeLLM` (GEval correctness, Faithfulness groundedness) on what the sample file holds, then the same agreement code as `agentgate judge-validate` (`agentgate/validation/agreement.py`, threshold 0.7, bootstrap CI seed from the sample). No database. |
| Code | git `490c323` (the scores file says `-dirty`: the result files themselves were uncommitted while being written) |
| Paid calls | none. `OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY` were set empty in the environment (LiteLLM loads a `.env` from parent folders on import; an empty value wins), and the script refuses any model outside `ollama/` and `ollama_chat/`. LiteLLM priced every call at $0.00. |
| Cost | $0 |

## Agreement with the human labels

| Metric | n (labeled) | Agreement | κ local judge | 95% CI | κ pinned judge (`gpt-5.2`) | Verdict |
|---|---|---|---|---|---|---|
| answer_correctness | 35 | 80% | **0.52** | [0.19, 0.81] | 0.81 [0.55, 1.00] | ❌ fail |
| groundedness | 31 (2 judge errors) | 48% | **0.13** | [0.00, 0.31] | 0.42 [0.00, 0.77] | ❌ fail |

| answer_correctness | human: pass | human: fail |
|---|---|---|
| judge: pass | 21 | 4 |
| judge: fail | 3 | 7 |

| groundedness | human: pass | human: fail |
|---|---|---|
| judge: pass | 12 | 0 |
| judge: fail | 16 | 3 |

κ at other judge thresholds: correctness 0.5: 0.64, 0.6: 0.64, 0.7: 0.52, 0.8: 0.55, 0.9: 0.05;
groundedness 0.11–0.14 at every threshold from 0.5 to 1.0. A correctness threshold of 0.5–0.6
would reach 0.64 on this sample, but the threshold was fixed before any label existed (ADR 0008)
and choosing it after seeing the labels would be fitting to 35 answers. Not done.

The population re-weighting of the M7 report doesn't apply: the population fail rates are the
pinned judge's, not this one's.

### Where it disagrees

- **Correctness** (7 disagreements): it passes 4 answers the human failed (a07, a09, a21, a25,
  scored 0.7–0.8) and fails 3 the human passed (a08, a26 at 0.6; a32 at 0.2). The pinned judge
  let 1 bad answer through; this one lets 4 through. Its scores cluster on 0.8 (21 of 35), so
  it separates poorly.
- **Groundedness** (16 disagreements, all one way): it fails 16 of the 28 answers the human found
  grounded, scoring many of them 0.0. Most are not calculator answers (the pinned judge's
  failure mode): they include plain factual answers (gold-005, -010, -016, -020) and multi-hop ones. It caught all 3 answers
  the human failed. A judge that fails more than half of good answers would make groundedness
  noise, even as a warning.

## Speed and errors

| | answer_correctness | groundedness |
|---|---|---|
| Judgments | 35 | 33 applicable |
| Model calls per judgment | 1 (GEval with fixed steps) | 3 (Faithfulness: truths, claims, verdicts) |
| Wall time per judgment, median | 13.5 s | 119 s |
| Judge errors | 0 | 2 (6%): a11 malformed JSON (`ValueError`), a14 every attempt timed out (`JudgeError`) |

Per successful model call (133 calls): median 15.8 s, p95 104 s, max 137 s; prompts up to
2,264 tokens, outputs up to 687 tokens, about 4.5 output tokens/s overall. The largest prompt fits
the default 4,096-token context, so nothing was truncated.

**One runaway judgment cost an hour.** On a14 the model kept generating until the 600 s call
timeout, and `JudgeLLM` retries timeouts (6 attempts with backoff): 3,858 s for one answer, then a
judge error. After that the remaining items ran with a 300 s timeout (still more than twice the
slowest successful call); the example config uses 300 s. A runaway still costs up to ~30 minutes.

Wall time: correctness 8 min; groundedness about 2 h 10 min including the runaway hour (started
18:39, finished 20:59 IST, 2026-12-13). At these speeds a full gate run (50 cases × 3 repeats,
both metrics, per version scored) would take roughly 4–5 hours on this CPU.

The judge error rate per answer was 2 of 35 (5.7%), above the policy's default 5% "no verdict"
line. The example config raises `policy.max_judge_error_rate` to 0.15, because judge errors only
touch the warn-only judge metrics there; with the 5% default a gate run would often end without a
verdict, deterministic gates included.

## Not deterministic at temperature 0

The same correctness prompt for a01 scored 0.0 twice (a trial run and a probe, reason: "extra
information not present ... [product-003]") and 0.8 in the recorded run. Ollama on CPU doesn't
guarantee identical outputs at temperature 0. `JudgeLLM` caches identical prompts only within one
run, so two runs of the same version can get different judge scores. The paired bootstrap treats
that as noise; it widens the interval rather than biasing it.

## What changes

- Ships: `examples/configs/ollama-judge.yaml` (opt-in), with `answer_correctness` and
  `groundedness` `warn_only: true`, `security.pii_judge: false`, `judge_concurrency: 1`,
  `timeout_s: 300`, `max_judge_error_rate: 0.15`. Docs: [docs/local-judge.md](../../local-judge.md).
- Doesn't change: the pinned judge, `agentgate.yaml`, any cached baseline (different fingerprint).
- No code change was needed for the provider: LiteLLM's `ollama_chat/` works through the existing
  `JudgeLLM`, `provider_api_key` returns no key for it, and `completion_cost` returns 0.

Reproduce:

```sh
OPENAI_API_KEY= GEMINI_API_KEY= ANTHROPIC_API_KEY= uv run python evals/analysis/rescore_offline.py \
    --model ollama_chat/llama3.1:8b --metric answer_correctness \
    --out docs/benchmarks/data/ollama-judge-scores-sample-v1.json \
    --calls-log docs/benchmarks/data/ollama-judge-calls.jsonl \
    --report-json docs/benchmarks/data/ollama-judge-validation.json
# then the same with --metric groundedness --timeout-s 300 (it resumes the same --out)
```
