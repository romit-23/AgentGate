"""Rescore the labeled judge-validation sample with a LOCAL judge model, then compute kappa.

    uv run python evals/analysis/rescore_offline.py \
        --model ollama_chat/llama3.1:8b --out docs/benchmarks/data/ollama-judge-scores.json \
        --report-json docs/benchmarks/data/ollama-judge-validation.json

Offline: reads the sample file and the human labels, no database. Scores go through the same
DeepEval metrics and judge prompts as the gate (agentgate/scorers/judge.py) and kappa through the
same agreement code as `agentgate judge-validate` (agentgate/validation/agreement.py).

Only local models (`ollama/` or `ollama_chat/`): this script never spends money. Provider keys
are blanked before LiteLLM loads, so it can't fall through to a paid provider either. Progress
is saved after every judgment; run it again with the same --out to resume.
"""

from __future__ import annotations

import os

# Before LiteLLM is imported: it loads a .env from the parent directories, and an empty value
# here wins over the file. No paid provider can be reached from this script.
for _key in ("OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
    os.environ[_key] = ""

import argparse  # noqa: E402
import asyncio  # noqa: E402
import json  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

import litellm  # noqa: E402

from agentgate.provenance import git_sha  # noqa: E402
from agentgate.scorers.judge import DeepEvalJudge, JudgeLLM  # noqa: E402
from agentgate.scorers.rubrics import JUDGE_PROMPTS, judge_fingerprint  # noqa: E402
from agentgate.validation.agreement import render_markdown, validate  # noqa: E402
from agentgate.validation.labels import read_labels  # noqa: E402
from agentgate.validation.offline import (  # noqa: E402
    ItemResult,
    OfflineScores,
    check_version,
    read_offline,
    score_items,
    with_scores,
    write_offline,
)
from agentgate.validation.sample import METRICS, Metric, read_sample  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
LOCAL_PREFIXES = ("ollama/", "ollama_chat/")


def _log_calls(path: Path) -> None:
    """Wrap litellm.acompletion to record each call's token counts and wall time."""
    real = litellm.acompletion

    async def logged(**kwargs: Any) -> Any:
        start = time.monotonic()
        resp = await real(**kwargs)
        usage = getattr(resp, "usage", None)
        row = {
            "seconds": round(time.monotonic() - start, 2),
            "prompt_tokens": getattr(usage, "prompt_tokens", None),
            "completion_tokens": getattr(usage, "completion_tokens", None),
        }
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
        return resp

    litellm.acompletion = logged


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--model", required=True, help="LiteLLM model id of a local model")
    p.add_argument("--judge-version", default="judge-v1")
    p.add_argument("--sample", type=Path, default=REPO / "evals/judge_validation/sample-v1.json")
    p.add_argument("--labels", type=Path, default=REPO / "evals/human_labels.jsonl")
    p.add_argument("--out", type=Path, required=True, help="scores file (resumed if it exists)")
    p.add_argument("--report-json", type=Path)
    p.add_argument("--report-md", type=Path)
    p.add_argument("--timeout-s", type=float, default=600.0, help="per model call")
    p.add_argument("--limit", type=int, help="score only the first N items (a subset)")
    p.add_argument(
        "--metric",
        action="append",
        choices=METRICS,
        help="score only this metric (repeatable; default both)",
    )
    p.add_argument("--calls-log", type=Path, help="append one JSON line per model call (tokens, s)")
    args = p.parse_args()

    if not args.model.startswith(LOCAL_PREFIXES):
        print(f"refusing {args.model}: only local models ({', '.join(LOCAL_PREFIXES)})")
        return 2
    check_version(args.judge_version)
    sample_id, sample = read_sample(args.sample)
    labels = read_labels(args.labels, sample_id, sample)
    fingerprint = judge_fingerprint(args.model, args.judge_version)

    previous = read_offline(args.out) if args.out.exists() else None
    if previous is not None and (
        previous.sample_id != sample_id or previous.judge_fingerprint != fingerprint
    ):
        print(f"{args.out} holds scores of another sample or judge; pick another --out")
        return 2
    done = previous.results if previous else {}
    item_ids = {i.item_id for i in sample.items[: args.limit]} if args.limit is not None else None

    if args.calls_log is not None:
        _log_calls(args.calls_log)
    llm = JudgeLLM(args.model, None, semaphore=asyncio.Semaphore(1), timeout_s=args.timeout_s)
    judge = DeepEvalJudge(llm, JUDGE_PROMPTS[args.judge_version])
    calls_before = previous.calls if previous else 0
    results: dict[Metric, dict[str, ItemResult]] = {m: dict(done.get(m, {})) for m in METRICS}

    def snapshot() -> OfflineScores:
        return OfflineScores(
            sample_id=sample_id,
            judge_model=args.model,
            judge_version=args.judge_version,
            judge_fingerprint=fingerprint,
            git_sha=git_sha(REPO),
            cost_usd=llm.cost_usd,
            calls=calls_before + llm.calls,
            results=results,
        )

    def save(metric: Metric, item_id: str, result: ItemResult) -> None:
        results[metric][item_id] = result
        write_offline(args.out, snapshot())
        shown = "error " + str(result.error) if result.error else f"{result.score}"
        print(f"{item_id} {metric}: {shown} ({result.seconds:.0f} s)", flush=True)

    start = time.monotonic()
    metrics: list[Metric] = args.metric or list(METRICS)
    asyncio.run(
        score_items(sample, judge, metrics=metrics, item_ids=item_ids, done=done, on_result=save)
    )
    scores = snapshot()
    write_offline(args.out, scores)
    print(f"wall time {time.monotonic() - start:.0f} s, {llm.calls} model calls this session")

    report = validate(sample_id, with_scores(sample, scores), labels)
    markdown = render_markdown(report, with_scores(sample, scores))
    print(markdown)
    if args.report_md is not None:
        args.report_md.write_text(markdown + "\n", encoding="utf-8")
    if args.report_json is not None:
        args.report_json.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
