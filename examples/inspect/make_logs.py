"""Write two real Inspect logs to try `agentgate inspect-compare` on.

No model is called: Inspect's built-in `mockllm` provider answers from a fixed plan. There is no
API key, no network and no cost, and every run gives the same answers.

The task is 40 additions. The baseline gets 36 right. There are two candidates:

- the default one gives a wrong answer to 14 questions;
- with `--errors`, the same candidate crashes on those 14 questions instead of answering. Its
  other 26 answers are all right, so its accuracy over the samples that finished is 100%.

From the root of the AgentGate repository:

    pip install -e ".[inspect]"

    python examples/inspect/make_logs.py inspect-example
    agentgate inspect-compare inspect-example/baseline.eval inspect-example/candidate.eval

    python examples/inspect/make_logs.py inspect-example --errors
    agentgate inspect-compare inspect-example/baseline.eval inspect-example/candidate-errors.eval

`inspect view --log-dir inspect-example` opens the same logs in Inspect's viewer.
"""

from __future__ import annotations

import argparse
import contextlib
import random
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from inspect_ai import Task, eval
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.model import ChatMessage, GenerateConfig, ModelOutput, ModelUsage, get_model
from inspect_ai.scorer import match
from inspect_ai.solver import generate
from inspect_ai.tool import ToolChoice, ToolInfo

SEED = 7530
QUESTIONS = 40
BASELINE_FAILS = 4
CANDIDATE_FAILS = 14
FAILED_BY_BOTH = 3  # so the candidate also fixes one question


def make_samples() -> list[Sample]:
    """The same 40 questions every time. No question appears twice."""
    rng = random.Random(SEED)  # noqa: S311 (not security)
    pairs = rng.sample([(a, b) for a in range(10, 100) for b in range(10, 100)], QUESTIONS)
    return [
        Sample(id=f"add-{i:02d}", input=f"What is {a} + {b}?", target=str(a + b))
        for i, (a, b) in enumerate(pairs, start=1)
    ]


def pick_failures(samples: list[Sample]) -> tuple[set[str], set[str]]:
    """The questions the baseline fails, and the questions the candidate fails."""
    order = [str(s.input) for s in samples]
    random.Random(SEED).shuffle(order)  # noqa: S311 (not security)
    first = BASELINE_FAILS - FAILED_BY_BOTH
    return set(order[:BASELINE_FAILS]), set(order[first : first + CANDIDATE_FAILS])


def answer_from_plan(
    samples: list[Sample], fails: set[str], *, crash: bool
) -> Callable[[list[ChatMessage], list[ToolInfo], ToolChoice, GenerateConfig], ModelOutput]:
    """A stand-in for a model: right, except on `fails`, where it is one off or crashes."""
    targets = {str(s.input): int(str(s.target)) for s in samples}

    def answer(
        messages: list[ChatMessage],
        tools: list[ToolInfo],
        tool_choice: ToolChoice,
        config: GenerateConfig,
    ) -> ModelOutput:
        question = messages[-1].text
        failed = question in fails
        if failed and crash:
            raise RuntimeError("the example candidate crashed on this question")
        output = ModelOutput.from_content("mockllm", str(targets[question] + int(failed)))
        # Without a usage, mockllm counts tokens, and that downloads a tokenizer file.
        output.usage = ModelUsage()
        return output

    return answer


def write_log(path: Path, samples: list[Sample], fails: set[str], *, crash: bool = False) -> None:
    """Run the task with Inspect and save its log at `path`, replacing an older one."""
    task = Task(
        name="additions",
        dataset=MemoryDataset(samples, name="additions"),
        solver=generate(),
        scorer=match(numeric=True),
    )
    model = get_model(
        f"mockllm/{path.stem}", custom_outputs=answer_from_plan(samples, fails, crash=crash)
    )
    # Inspect loads a `.env` file from the working directory or above it. This example needs
    # nothing from yours, so it runs in an empty temporary directory.
    with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
        # fail_on_error=False: a crashed sample is recorded, and the run goes on.
        (log,) = eval(
            task, model=model, log_dir=tmp, log_format="eval", fail_on_error=False, display="none"
        )
        if log.status != "success":
            raise SystemExit(f"the Inspect run ended with status {log.status!r}")
        (written,) = Path(tmp).glob("*.eval")
        shutil.move(written, path)
    print(f"wrote {path}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Write two example Inspect logs ($0, no key).")
    parser.add_argument("out", type=Path, help="directory for the logs, created if missing")
    parser.add_argument(
        "--errors",
        action="store_true",
        help="the candidate crashes on the questions it would have failed",
    )
    args = parser.parse_args(argv)
    out: Path = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)

    samples = make_samples()
    baseline_fails, candidate_fails = pick_failures(samples)
    write_log(out / "baseline.eval", samples, baseline_fails)
    name = "candidate-errors.eval" if args.errors else "candidate.eval"
    write_log(out / name, samples, candidate_fails, crash=args.errors)


if __name__ == "__main__":
    main()
