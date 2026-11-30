"""Human labels (evals/human_labels.jsonl): one JSON object per line, appended as they are given.

Re-labeling an answer appends a new line; the last line for an answer counts.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from agentgate.config import ConfigError
from agentgate.validation.sample import Metric, Sample

Answer = Literal["yes", "no", "unsure"]


class Label(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_id: str
    item_id: str
    answer_correctness: Answer | None = None  # None: the sample doesn't ask it
    groundedness: Answer | None = None  # None: the metric doesn't apply to this answer
    labeled_at: datetime

    def value(self, metric: Metric) -> Answer | None:
        return self.answer_correctness if metric == "answer_correctness" else self.groundedness


def append_label(path: Path, label: Label) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(label.model_dump_json() + "\n")


def read_labels(path: Path, sample_id: str, sample: Sample) -> dict[str, Label]:
    """The latest label per item. Labels of another sample are an error, never silently used."""
    if not path.exists():
        return {}
    known = {i.item_id: i for i in sample.items}
    out: dict[str, Label] = {}
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            label = Label.model_validate_json(line)
        except ValidationError:
            raise ConfigError(f"{path}:{lineno}: not a valid label") from None
        if label.sample_id != sample_id:
            raise ConfigError(f"{path}:{lineno}: label belongs to another sample")
        item = known.get(label.item_id)
        if item is None:
            raise ConfigError(f"{path}:{lineno}: unknown item {label.item_id!r}")
        if (label.answer_correctness is not None) != ("answer_correctness" in sample.metrics):
            raise ConfigError(f"{path}:{lineno}: correctness label doesn't fit the sample")
        if (label.groundedness is not None) != item.labels_groundedness:
            raise ConfigError(f"{path}:{lineno}: groundedness label doesn't fit the item")
        out[label.item_id] = label
    return out
