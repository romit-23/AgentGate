"""Shows one stored answer at a time in the terminal and records the human's labels.

Blind by design: the judge's scores, the run, the version and the case id are never shown.
All text is printed as plain `Text`: answers contain citations like [pricing-002], which Rich
would otherwise read as markup and drop.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from rich.console import Console
from rich.text import Text

from agentgate.scorers.rubrics import JUDGE_PROMPTS
from agentgate.validation.labels import Answer, Label, append_label
from agentgate.validation.sample import METRICS, Metric, Sample, SampleItem

logger = logging.getLogger(__name__)

KEYS: dict[str, Answer] = {"y": "yes", "n": "no", "u": "unsure"}
Command = Literal["back", "quit"]
COMMANDS: dict[str, Command] = {"b": "back", "q": "quit"}
CORRECTNESS_PROMPT = "Is the answer CORRECT?"
GROUNDEDNESS_PROMPT = "Is the answer GROUNDED in the retrieved text and tool results?"
KEY_HELP = "y = yes, n = no, u = unsure, b = back one answer, q = save and quit"
GROUNDEDNESS_RULES = (
    "Yes if every factual claim in the answer is supported by the retrieved text, or by what a "
    "tool returned (for example: the email was sent).",
    "Citation tags like [pricing-002] are not claims: ignore them.",
    "Arithmetic worked out from supported facts counts as supported.",
    "Look only at support: an answer can be wrong but grounded, or right but not grounded.",
)


def _say(console: Console, text: str = "", style: str = "") -> None:
    console.print(Text(text, style=style))


def show_rules(console: Console, judge_version: str, metrics: Collection[Metric] = METRICS) -> None:
    _say(console, "How to label", "bold")
    if "answer_correctness" in metrics:
        _say(console, "\nCORRECT: would you accept this answer, given the expected answer?")
        for step in JUDGE_PROMPTS[judge_version].correctness_steps:
            _say(console, f"  - {step}")
    _say(console, "\nGROUNDED:")
    for rule in GROUNDEDNESS_RULES:
        _say(console, f"  - {rule}")
    _say(console, "\nUse 'unsure' when you can't decide; those answers are left out and counted.")
    _say(console, KEY_HELP, "dim")


def _ask(console: Console, prompt: str, ask: Callable[[str], str]) -> Answer | Command:
    while True:
        try:
            key = ask(f"{prompt} [y/n/u, b, q]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return "quit"
        if key in KEYS:
            return KEYS[key]
        if key in COMMANDS:
            return COMMANDS[key]
        _say(console, KEY_HELP, "yellow")


def _show_question(
    console: Console, item: SampleItem, position: str, *, show_expected: bool
) -> None:
    console.rule(Text(position))
    _say(console, "Question", "bold cyan")
    _say(console, item.question)
    if show_expected:  # only for correctness: groundedness is about the retrieved text
        _say(console, "\nExpected answer", "bold cyan")
        _say(console, item.expected_answer)
    _say(console, "\nThe agent's answer", "bold green")
    _say(console, item.answer + "\n")


def _show_context(console: Console, item: SampleItem) -> None:
    _say(console, "\nRetrieved text", "bold magenta")
    for number, chunk in enumerate(item.retrieved_context, start=1):
        _say(console, f"--- passage {number} ---", "dim")
        _say(console, chunk)
    if item.tools:
        _say(console, "\nTool calls", "bold magenta")
        for line in item.tools:
            _say(console, f"  {line}")
    _say(console, "\nThe agent's answer (again)", "bold green")
    _say(console, item.answer + "\n")


def _label_item(
    console: Console,
    item: SampleItem,
    sample_id: str,
    position: str,
    ask: Callable[[str], str],
    *,
    ask_correctness: bool,
) -> Label | Command:
    _show_question(console, item, position, show_expected=ask_correctness)
    correct: Answer | None = None
    if ask_correctness:
        first = _ask(console, CORRECTNESS_PROMPT, ask)
        if first == "back" or first == "quit":
            return first
        correct = first
    grounded: Answer | None = None
    if item.labels_groundedness:
        _show_context(console, item)
        reply = _ask(console, GROUNDEDNESS_PROMPT, ask)
        if reply == "back" or reply == "quit":
            return reply
        grounded = reply
    return Label(
        sample_id=sample_id,
        item_id=item.item_id,
        answer_correctness=correct,
        groundedness=grounded,
        labeled_at=datetime.now(UTC),
    )


def run_labeler(
    console: Console,
    sample: Sample,
    sample_id: str,
    labels: dict[str, Label],
    path: Path,
    ask: Callable[[str], str],
) -> int:
    """Label the items that have no label yet. Returns how many of the sample are labeled.

    Each label is written as soon as it is given, so quitting loses nothing. "back" returns to
    the previous item, labeled earlier or not.
    """
    done = dict(labels)
    items = sample.items
    index = next((i for i, it in enumerate(items) if it.item_id not in done), len(items))
    while index < len(items):
        item = items[index]
        position = f"answer {index + 1} of {len(items)}"
        result = _label_item(
            console,
            item,
            sample_id,
            position,
            ask,
            ask_correctness="answer_correctness" in sample.metrics,
        )
        if result == "quit":
            break
        if result == "back":
            index = max(0, index - 1)
            continue
        append_label(path, result)
        done[item.item_id] = result
        logger.info("label.saved", extra={"item_id": item.item_id})
        index += 1
        # Skip anything labeled earlier (after going back).
        while index < len(items) and items[index].item_id in done:
            index += 1
    return len(done)
