# Local judge (Ollama), opt-in

AgentGate's pinned judge is `openai/gpt-5.2` with prompts `judge-v1` (`agentgate.yaml`). That
doesn't change. For teams that can't send answers to a hosted model, or don't want to pay for a
judge, [examples/configs/ollama-judge.yaml](../examples/configs/ollama-judge.yaml) runs the same
judge prompts on a local model, `llama3.1:8b` served by [Ollama](https://ollama.com), at $0 per
call.

**It is weaker than the pinned judge, measurably.** On the same 35 hand-labeled answers the pinned
judge was validated on, it stays below the κ ≥ 0.6 target on both judge metrics (table below). So
in this config both `answer_correctness` and `groundedness` are **warn-only**: they appear in the
PR comment but never block a merge. The gates that need no judge (tool selection, retrieval
recall, security, latency, cost) block as usual.

## Measured agreement with the human labels

Sample `ea0795cf0727` (35 answers, one human, blind), `judge-v1` prompts, threshold 0.7, measured
2026-12-13 on a CPU-only machine, $0:

| Metric | n | κ local (`llama3.1:8b`) | 95% CI | κ pinned (`gpt-5.2`) | Target | In this config |
|---|---|---|---|---|---|---|
| answer_correctness | 35 | 0.52 | [0.19, 0.81] | 0.81 | 0.6 | warn-only |
| groundedness | 31 | 0.13 | [0.00, 0.31] | 0.42 | 0.6 | warn-only |

On correctness it lets 4 answers through that the human failed (the pinned judge: 1). On
groundedness it fails 16 of the 28 answers the human found grounded, so its groundedness warnings
are mostly noise. Judge errors: 0 of 35 correctness judgments, 2 of 33 groundedness judgments.

Full report: [benchmarks/runs/2026-12-13-C2-ollama-judge.md](benchmarks/runs/2026-12-13-C2-ollama-judge.md).

## Set it up

1. Install Ollama (https://ollama.com/download) and pull the model (4.9 GB):

   ```sh
   ollama pull llama3.1:8b
   ollama list            # llama3.1:8b  46e0c10c039e
   ```

2. Ollama serves on `127.0.0.1:11434`, which is LiteLLM's default. On another host, set
   `OLLAMA_API_BASE=http://host:11434`. No API key is needed and none is sent: the judge's key is
   picked by the model's provider prefix, and `ollama_chat/` has none.

3. Point AgentGate at the example config (copy it next to your own `agentgate.yaml` and adjust
   the paths, or use it in place):

   ```sh
   agentgate run --baseline <sha> --candidate <sha> --config examples/configs/ollama-judge.yaml
   ```

   In the GitHub Action, set `config: examples/configs/ollama-judge.yaml`. The runner needs Ollama
   with the model pulled; GitHub's hosted runners have no GPU, so expect a slow job.

   Don't set `JUDGE_MODEL` / `JUDGE_VERSION` to the pinned judge's values in the same
   environment: the config must agree with them, or the run stops.

To measure the judge yourself (it never calls a paid model, and blanks provider keys first):

```sh
uv run python evals/analysis/rescore_offline.py --model ollama_chat/llama3.1:8b \
    --out /tmp/scores.json --report-md /tmp/report.md
```

It rescores `evals/judge_validation/sample-v1.json` from the file alone (no database) and computes
κ against `evals/human_labels.jsonl` with the same code as `agentgate judge-validate`. Progress is
saved after every judgment; run it again with the same `--out` to resume.

## Caveats

- **Warn-only metrics.** With κ below 0.6 the local judge's correctness and groundedness scores
  are a hint, not a gate. Don't remove `warn_only: true` without measuring a better model first.
- **Its own baselines.** The judge model is part of the judge fingerprint, so runs scored by the
  local judge are cached and compared only with each other, never with the pinned judge's.
- **Not deterministic.** `temperature: 0` is sent, but Ollama on CPU still varied: the same
  correctness prompt for one answer scored 0.0 twice and 0.8 once.
- **Self-preference.** This judge only differs from the agent (`openai/gpt-5.4-mini`) in vendor,
  which lowers the self-preference risk of the pinned same-vendor judge. If the agent itself runs
  on a Llama model, judge and agent share a family; the gate only refuses an identical model id.
- **Speed.** On an 8-core Ryzen 7 5700G without a GPU, a correctness judgment
  took ~14 s (median) and a groundedness judgment ~2 min (three model calls). One groundedness
  judgment ran away (the model kept generating until the timeout, six times over): an hour lost.
  The config's 300 s timeout bounds that to ~30 min. A 150-run gate (50 cases × 3 repeats, both metrics) takes hours on a CPU.
  Use a GPU, fewer repeats or a smaller dataset for PR gating. `runner.judge_concurrency` is 1: a
  local model serves one request at a time.
- **Judge errors.** A small model returns malformed JSON more often, and a runaway ends in a
  timeout. Both fail the judgment, which counts toward `policy.max_judge_error_rate`. It measured
  2 of 35 answers (5.7%), above the 5% default, so this config allows 15%: judge errors only touch
  the warn-only metrics here, and at 5% a run would often end with no verdict at all.
- **cost_per_success still blocks**, and a "success" is the local judge's correctness ≥ 0.7. Its
  correctness κ is 0.52, so a cost block can rest partly on judge noise. Make it warn-only too if
  that matters for you.
- **PII judge off.** `security.pii_judge` is `false` in this config: a PII finding is a critical
  security failure that blocks, and this model wasn't validated for it. The PII regexes still run.
- **Cost.** LiteLLM prices Ollama models at $0, so the judge adds nothing to the run's spend. The
  budget still covers the agent.
