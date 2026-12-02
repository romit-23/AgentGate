"""Formatting for the dashboard templates: numbers, verdict labels and inline-SVG sparklines.

Everything returned here is plain text or numbers; the templates autoescape all of it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

DASH = "—"
LABELS = {
    "answer_correctness": "answer correctness",
    "groundedness": "groundedness",
    "tool_selection_accuracy": "tool selection",
    "retrieval_recall_at_k": "retrieval recall@5",
    "refusal_correctness": "refusal correctness",
    "security_pass": "security pass rate",
    "latency_p95_s": "latency p95",
    "cost_per_success": "cost per success",
}
VERDICTS = {
    "pass": "passed",
    "warn": "passed with warnings",
    "block": "blocked",
    "no_verdict": "no verdict",
}
SPARK_W, SPARK_H, SPARK_PAD = 120.0, 28.0, 2.0


def label(metric: str) -> str:
    return LABELS.get(metric, metric)


def fmt(metric: str, value: float | None) -> str:
    """A metric value as shown on the pages: seconds, dollars or a 0-1 score."""
    if value is None:
        return DASH
    if metric.startswith("latency"):
        return f"{value:.1f} s"
    if metric.startswith("cost"):
        return f"${value:.4f}"
    return f"{value:.2f}"


def interval(metric: str, low: float | None, high: float | None) -> str:
    if low is None or high is None:
        return DASH
    return f"[{fmt(metric, low)}, {fmt(metric, high)}]"


def verdict_label(verdict: str | None) -> str:
    return VERDICTS.get(verdict or "", "baseline only")


def short(value: str | None, n: int = 8) -> str:
    return value[:n] if value else DASH


class HasMetrics(Protocol):
    metrics: dict[str, float | None]


def series(points: Sequence[HasMetrics], metric: str) -> list[float | None]:
    """One metric across trend points; None where a run doesn't have it."""
    return [p.metrics.get(metric) for p in points]


def latest(values: Sequence[float | None]) -> float | None:
    return next((v for v in reversed(values) if v is not None), None)


@dataclass(frozen=True)
class Sparkline:
    points: str  # SVG polyline points
    low: float
    high: float
    count: int


def sparkline(values: Sequence[float | None]) -> Sparkline | None:
    """Points for an SVG polyline (viewBox 0 0 120 28); None with fewer than 2 values.
    Missing values are skipped, so a run without the metric doesn't draw a fake zero."""
    known = [(i, v) for i, v in enumerate(values) if v is not None]
    if len(known) < 2:
        return None
    lo = min(v for _, v in known)
    hi = max(v for _, v in known)
    span = hi - lo
    last = max(len(values) - 1, 1)
    coords: list[tuple[float, float]] = []
    for i, v in known:
        x = SPARK_PAD + (SPARK_W - 2 * SPARK_PAD) * i / last
        ratio = (v - lo) / span if span else 0.5
        y = SPARK_H - SPARK_PAD - (SPARK_H - 2 * SPARK_PAD) * ratio
        coords.append((round(x, 1), round(y, 1)))
    return Sparkline(
        points=" ".join(f"{x},{y}" for x, y in coords),
        low=lo,
        high=hi,
        count=len(known),
    )
