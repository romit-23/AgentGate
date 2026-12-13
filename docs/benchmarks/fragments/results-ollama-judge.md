### Local judge (Ollama `llama3.1:8b`), opt-in

Full report: [runs/2026-12-13-C2-ollama-judge.md](runs/2026-12-13-C2-ollama-judge.md). Setup and
caveats: [docs/local-judge.md](../local-judge.md). The same 35 hand-labeled answers as §7 (sample
`ea0795cf0727`), rescored offline with `judge-v1` prompts by `ollama_chat/llama3.1:8b` (Q4_K_M,
CPU only), κ through the same agreement code. $0, no paid call.

| Metric | n | κ local judge | 95% CI | κ pinned judge (`gpt-5.2`) | Verdict |
|---|---|---|---|---|---|
| answer_correctness | 35 | **0.52** | [0.19, 0.81] | 0.81 | ❌ fail |
| groundedness | 31 | **0.13** | [0.00, 0.31] | 0.42 | ❌ fail |

Both judge metrics are below the 0.6 target, so `examples/configs/ollama-judge.yaml` ships them
**warn-only**; the pinned judge doesn't change. On groundedness the local judge fails 16 of 28
answers the human found grounded. Speed on an 8-core CPU: ~14 s per correctness judgment, ~2 min
per groundedness judgment (median); 2 of 35 answers ended in a judge error (malformed JSON, one
runaway generation that cost an hour through timeouts and retries). Scores varied between runs at
temperature 0.
