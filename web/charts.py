"""Trend charts for a repository's page (ADR 0014, phase 4), drawn as inline SVG on the server.

Designed with the `dataviz` skill (2026-12-06):
- **Verdict strip**: one column per decision, oldest left. The verdict is a status, so it
  takes the status colours, and never colour alone: the column's height carries severity too
  (pass short, warn middle, block full), the legend names each, and the history table lists
  every verdict as a word.
- **One small chart per metric** (small multiples, never a second y-axis: the metrics have
  different units). Emphasis form: the candidate in the accent colour, the baseline it was
  compared with in grey, and a status dot where that metric blocked the merge. Each has its
  own y-scale with clean ticks, and a table view below the grid holds every value.
- Hover and keyboard focus show a crosshair readout (`static/js/charts.js`); it only repeats
  what the table view already shows.

The colours were checked with the skill's validator against the site's panel colours in both
themes (`--chart-*` in `static/css/site.css`). The two warnings it left (light-theme amber under
3:1, dark amber and red close under deuteranopia) are why height, legend and table carry the
verdict too.

Everything here is geometry and formatted strings. Metric names come from uploads, so the
templates escape them like any other text. `app/views.py` has the gate dashboard's 120x28
sparkline; these charts need axes, a baseline and markers, so they are their own.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from web.store import HistoryRow

MAX_METRICS = 9

LABELS = {
    "answer_correctness": "Answer correctness",
    "groundedness": "Groundedness",
    "tool_selection_accuracy": "Tool selection",
    "retrieval_recall_at_5": "Retrieval recall@5",
    "latency_p95": "Latency p95",
    "cost_per_success": "Cost per success",
    "security_pass_rate": "Security pass rate",
}
VERDICT_WORDS = {"pass": "Pass", "warn": "Warn", "block": "Blocked", "no_verdict": "No verdict"}


def label(metric: str) -> str:
    return LABELS.get(metric, metric.replace("_", " ").capitalize())


def verdict_word(verdict: str | None) -> str:
    return VERDICT_WORDS.get(verdict or "", "No verdict")


def fmt_value(metric: str, value: object) -> str:
    """A metric's value in its unit; "—" for anything that isn't a finite number."""
    value = _num(value)
    if value is None:
        return "—"
    if metric.startswith("latency"):
        return f"{value:.1f} s"
    if metric.startswith("cost"):
        return f"${value:.4f}" if 0 < abs(value) < 0.01 else f"${value:.2f}"
    return f"{value:.2f}"


def fmt_tick(metric: str, value: float, step: float) -> str:
    """An axis tick: as many decimals as the step needs, so 0.975 never reads as 0.97."""
    exponent = math.floor(math.log10(step) + 1e-9)
    places = max(0, -exponent)
    if not math.isclose(step / 10.0**exponent, round(step / 10.0**exponent)):
        places += 1  # a 2.5 step needs one more
    if metric.startswith("latency"):
        return f"{value:.{max(1, places)}f} s"
    if metric.startswith("cost"):
        return f"${value:.{max(2, places)}f}"
    return f"{value:.{max(2, places)}f}"


def fmt_delta(kind: str, delta: object) -> str:
    """A change: "+52%" for a relative metric, "−0.07" for an absolute one."""
    delta = _num(delta)
    if delta is None:
        return "—"
    shown = round(abs(delta) * 100) if kind == "relative" else round(abs(delta), 2)
    sign = "±" if shown == 0 else "+" if delta > 0 else "−"
    if kind == "relative":
        return f"{sign}{shown:.0f}%"
    return f"{sign}{shown:.2f}"


def when(at: datetime) -> str:
    return at.strftime("%-d %b %Y")


def _num(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def _comparison(row: HistoryRow, metric: str) -> dict[str, Any] | None:
    for m in row.metrics:
        comp = m.get("comparison") if isinstance(m, dict) else None
        if isinstance(comp, dict) and comp.get("metric") == metric:
            return {**comp, "verdict": m.get("verdict")}
    return None


# --- the verdict strip ---------------------------------------------------------------------

STRIP_W, STRIP_H = 720, 64
STRIP_BASE = STRIP_H - 4  # the baseline the columns grow from
SEVERITY = {"pass": 0.3, "warn": 0.62, "block": 1.0, "no_verdict": 0.16}


@dataclass(frozen=True)
class Column:
    verdict: str
    path: str  # 4px rounded top, square at the baseline
    hit_x: float  # the column's whole slot is its hover target
    hit_w: float


@dataclass(frozen=True)
class Strip:
    columns: list[Column]
    points: list[dict[str, Any]]  # the hover readout, one per column
    counts: dict[str, int]


def _column_path(x: float, y: float, w: float, h: float) -> str:
    r = min(4.0, w / 2, h)
    return (
        f"M{x:.1f},{y + h:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} "
        f"H{x + w - r:.1f} Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{y + h:.1f} Z"
    )


def verdict_strip(rows: Sequence[HistoryRow]) -> Strip:
    """`rows` newest first, as the store returns them; drawn oldest first."""
    ordered = list(reversed(rows))
    slot = STRIP_W / max(len(ordered), 24)  # a few decisions don't stretch into slabs
    w = max(2.0, min(10.0, slot - 2))  # at least a 2px surface gap between columns
    columns, points = [], []
    counts = dict.fromkeys(SEVERITY, 0)
    for i, row in enumerate(ordered):
        verdict = row.verdict if row.verdict in SEVERITY else "no_verdict"
        counts[verdict] += 1
        h = (STRIP_BASE - 4) * SEVERITY[verdict]
        x = i * slot + (slot - w) / 2
        columns.append(Column(verdict, _column_path(x, STRIP_BASE - h, w, h), i * slot, slot))
        points.append(
            {
                "x": round(i * slot + slot / 2, 1),
                "title": f"PR #{row.pr_number} · {when(row.decided_at)}",
                "rows": [["Verdict", verdict_word(verdict), "v-" + verdict]],
            }
        )
    return Strip(columns, points, counts)


# --- one chart per metric ------------------------------------------------------------------

CHART_W, CHART_H = 320, 132
PAD_L, PAD_R, PAD_T, PAD_B = 52, 12, 10, 22


@dataclass(frozen=True)
class Tick:
    y: float
    text: str


@dataclass(frozen=True)
class MetricChart:
    metric: str
    label: str
    latest: str  # the newest candidate value
    latest_delta: str  # its change against that decision's baseline
    latest_verdict: str | None
    candidate: list[str]  # SVG polyline point lists, split where a value is missing
    baseline: list[str]
    blocked: list[tuple[float, float]]
    end: tuple[float, float] | None
    ticks: list[Tick]
    first_when: str
    last_when: str
    points: list[dict[str, Any]]


def _nice_step(span: float) -> float:
    raw = span / 3
    mag = 10.0 ** math.floor(math.log10(raw))
    return next((m * mag for m in (1, 2, 2.5, 5) if raw <= m * mag), 10 * mag)


def _ticks(lo: float, hi: float) -> tuple[float, float, float, list[float]]:
    """A clean axis around [lo, hi]: its ends, its step, and three or four round ticks."""
    if hi - lo < 1e-12:
        pad = abs(hi) * 0.1 or 0.1
        lo, hi = lo - pad, hi + pad
    step = _nice_step(hi - lo)
    start, stop = math.floor(lo / step) * step, math.ceil(hi / step) * step
    count = round((stop - start) / step)
    return start, stop, step, [round(start + k * step, 10) for k in range(count + 1)]


def metric_names(rows: Sequence[HistoryRow]) -> list[str]:
    """The metrics to chart: the newest decision's order first, then any others, at most
    `MAX_METRICS`."""
    names: list[str] = []
    for row in rows:
        for m in row.metrics:
            comp = m.get("comparison") if isinstance(m, dict) else None
            name = comp.get("metric") if isinstance(comp, dict) else None
            if isinstance(name, str) and name not in names:
                names.append(name)
    return names[:MAX_METRICS]


def _polylines(coords: Sequence[tuple[float, float] | None]) -> list[str]:
    lines: list[str] = []
    current: list[str] = []
    for c in [*coords, None]:
        if c is None:
            if len(current) > 1:
                lines.append(" ".join(current))
            current = []
        else:
            current.append(f"{c[0]:.1f},{c[1]:.1f}")
    return lines


def metric_chart(rows: Sequence[HistoryRow], metric: str) -> MetricChart | None:
    """`rows` newest first. None when no decision measured the metric."""
    ordered = list(reversed(rows))
    comps = [_comparison(r, metric) for r in ordered]
    cand = [_num(c.get("candidate")) if c else None for c in comps]
    base = [_num(c.get("baseline")) if c else None for c in comps]
    values = [v for v in cand + base if v is not None]
    if not values:
        return None
    lo, hi, step, tick_values = _ticks(min(values), max(values))
    n = len(ordered)
    plot_w, plot_h = CHART_W - PAD_L - PAD_R, CHART_H - PAD_T - PAD_B

    def x_at(i: int) -> float:
        return PAD_L + (plot_w / 2 if n == 1 else plot_w * i / (n - 1))

    def y_at(v: float) -> float:
        return PAD_T + plot_h * (1 - (v - lo) / (hi - lo))

    cand_xy = [None if v is None else (x_at(i), y_at(v)) for i, v in enumerate(cand)]
    base_xy = [None if v is None else (x_at(i), y_at(v)) for i, v in enumerate(base)]
    blocked = [
        xy
        for xy, c in zip(cand_xy, comps, strict=True)
        if xy is not None and c is not None and c.get("verdict") == "block"
    ]
    latest = next((c for c in reversed(comps) if c is not None), None)
    points = []
    for i, (row, comp) in enumerate(zip(ordered, comps, strict=True)):
        if comp is None:
            readout = [["", "Not measured", ""]]
        else:
            delta = fmt_delta(str(comp.get("kind", "")), _num(comp.get("delta")))
            readout = [
                ["Candidate", fmt_value(metric, cand[i]), "k-candidate"],
                ["Baseline", fmt_value(metric, base[i]), "k-baseline"],
                ["Change", delta, ""],
            ]
            if comp.get("verdict") == "block":
                readout.append(["", "Blocked on this metric", "v-block"])
        points.append(
            {
                "x": round(x_at(i), 1),
                "title": f"PR #{row.pr_number} · {when(row.decided_at)}",
                "rows": readout,
            }
        )
    return MetricChart(
        metric=metric,
        label=label(metric),
        latest=fmt_value(metric, next((v for v in reversed(cand) if v is not None), None)),
        latest_delta=fmt_delta(
            str(latest.get("kind", "")) if latest else "",
            _num(latest.get("delta")) if latest else None,
        ),
        latest_verdict=str(latest.get("verdict")) if latest else None,
        candidate=_polylines(cand_xy),
        baseline=_polylines(base_xy),
        blocked=blocked,
        end=next((xy for xy in reversed(cand_xy) if xy is not None), None),
        ticks=[Tick(round(y_at(t), 1), fmt_tick(metric, t, step)) for t in tick_values],
        first_when=when(ordered[0].decided_at),
        last_when=when(ordered[-1].decided_at),
        points=points,
    )


def metric_charts(rows: Sequence[HistoryRow]) -> list[MetricChart]:
    charts = (metric_chart(rows, m) for m in metric_names(rows))
    return [c for c in charts if c is not None]


def table_view(rows: Sequence[HistoryRow], metrics: Sequence[str]) -> list[list[str]]:
    """The charts' twin: one row per decision (newest first) with each metric's candidate
    value and, in brackets, the baseline it was compared with."""
    out = []
    for row in rows:
        cells = [f"#{row.pr_number}", when(row.decided_at), verdict_word(row.verdict)]
        for metric in metrics:
            c = _comparison(row, metric)
            if c is None:
                cells.append("—")
            else:
                cand = fmt_value(metric, _num(c.get("candidate")))
                base = fmt_value(metric, _num(c.get("baseline")))
                cells.append(f"{cand} ({base})")
        out.append(cells)
    return out
