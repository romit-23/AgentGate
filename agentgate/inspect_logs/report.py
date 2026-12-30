"""The report of `agentgate inspect-compare`: Markdown (terminal and GitHub comment) or JSON.

Names, ids and paths come from the logs, so they are untrusted. In the Markdown report
unprintable characters become `?` and log text is shown as code spans, where Markdown, HTML and
@mentions mean nothing. The tables hold only fixed labels and numbers.
"""

from __future__ import annotations

import json
import re

from agentgate.doctor.commands import safe
from agentgate.gate.policy import MINUS, signed
from agentgate.inspect_logs.model import InspectComparison, IntervalResult, LogRef, SideCounts
from agentgate.reporters.markdown import DASH, HEADERS, MAX_LISTED
from agentgate.stats.power import DEFAULT_POWER

MAX_CHARS = 200  # of one name, id or path; the JSON report has all of it
# From a simulation of the warn rule with nothing changed, at a few dozen samples.
SMALL_SAMPLE_WARNING = (
    "A warning on a small sample means little: with a few dozen samples, logs often get one "
    "when nothing has changed."
)
COUNT_COLUMNS = ["Samples", "Total", "Matched", "Unmatched", "Errored", "Unscored", "Partial"]
# A word that Markdown or GitHub could read as more than text (formatting, HTML, links, @, #).
_MARKUP = r"\S*(?:[\\`*_{}\[\]#|~@$]|[<&](?=\S)|://|www\.)\S*"
_MARKUP_WORDS = re.compile(f"{_MARKUP}(?: {_MARKUP})*")


def _code(text: str) -> str:
    """Untrusted text as a one-line code span."""
    text = safe(text)
    if len(text) > MAX_CHARS:
        text = text[: MAX_CHARS - 1] + "…"
    if not text.strip():
        text = repr(text)
    # A code span ends at a run of backticks as long as its opening one: use a longer one.
    fence = "`" * (max((len(run) for run in re.findall("`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _prose(text: str) -> str:
    """A sentence that may quote names from the logs: only the words with markup become code."""
    return _MARKUP_WORDS.sub(lambda m: _code(m.group()), safe(text))


def _log(label: str, log: LogRef) -> str:
    commit = f"commit {_code(log.git_commit[:7])}" if log.git_commit else "commit unknown"
    return (
        f"- {label}: {_code(log.model)} · created {_code(log.created)} · {commit} · "
        f"eval {_code(log.eval_id)} · {_code(log.path)}"
    )


def _mean(value: float | None) -> str:
    return DASH if value is None else f"{value:.2f}"


def _interval_row(label: str, r: IntervalResult) -> list[str]:
    ci = DASH
    if r.ci_low is not None and r.ci_high is not None:
        ci = f"[{signed(r.ci_low)}, {signed(r.ci_high)}]"
    delta = DASH if r.delta is None else signed(r.delta)
    return [label, _mean(r.baseline), _mean(r.candidate), delta, ci, str(r.n)]


def _counts_row(label: str, c: SideCounts) -> list[str]:
    numbers = [c.total, c.matched, c.unmatched, c.errored, c.unscored, c.partial]
    return [label, *(str(n) for n in numbers)]


def _table(columns: list[str], rows: list[list[str]]) -> list[str]:
    widths = [max(len(r[i]) for r in [columns, *rows]) for i in range(len(columns))]

    def line(cells: list[str]) -> str:
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths, strict=True)) + " |"

    sep = "|" + "|".join("-" * (w + 2) for w in widths) + "|"
    return [line(columns), sep, *(line(r) for r in rows)]


def _changed(label: str, ids: list[str]) -> str:
    if not ids:
        return f"- {label}: 0 samples"
    shown = [_code(i) for i in ids[:MAX_LISTED]]
    if len(ids) > MAX_LISTED:
        shown.append(f"+{len(ids) - MAX_LISTED} more")
    return f"- {label}: {len(ids)} sample{'' if len(ids) == 1 else 's'}: {', '.join(shown)}"


def render_markdown(c: InspectComparison) -> str:
    scorer = _code(c.scorer) + (f" (key {_code(c.scorer_key)})" if c.scorer_key else "")
    dataset = _code(c.dataset) if c.dataset else "unknown"
    results = [_interval_row("scored on both sides", c.result)]
    if c.missing_as_zero is not None:
        label = "missing scores (errored or unscored) counted as 0"
        results.append(_interval_row(label, c.missing_as_zero))
    ci = f"{c.confidence:.0%} CI"

    lines = [f"{HEADERS[c.verdict]}   Inspect logs, candidate vs baseline", ""]
    lines += [_prose(c.reason[:1].upper() + c.reason[1:]), ""]
    if c.verdict == "warn":
        lines += [SMALL_SAMPLE_WARNING, ""]
    lines += [
        f"- Task: {_code(c.task)} · dataset {dataset} · scorer {scorer}",
        _log("Baseline", c.baseline_log),
        _log("Candidate", c.candidate_log),
        "",
    ]
    lines += [*_table(["Result", "Baseline", "Candidate", "Δ", ci, "n"], results), ""]
    counts = [
        _counts_row("baseline", c.baseline_counts),
        _counts_row("candidate", c.candidate_counts),
    ]
    lines += [*_table(COUNT_COLUMNS, counts), ""]
    lines += [_changed("Got worse", c.regressed), _changed("Got better", c.improved)]
    if c.mde is not None and c.verdict != "no_verdict":
        lines.append(
            f"- Smallest drop this comparison would catch {DEFAULT_POWER:.0%} of the time "
            f"(normal approximation): {c.mde:.2f}"
        )
    lines += [f"- Note: {_prose(note)}" for note in c.notes]
    lines += [
        "",
        f"Method: paired bootstrap over samples (epochs averaged first), {ci}, "
        f"{c.resamples} resamples, seed {c.seed} · blocks when Δ < {MINUS}{c.max_drop:g} "
        "and the CI is below 0",
    ]
    return "\n".join(lines)


def render_json(c: InspectComparison) -> str:
    """The whole comparison. Unprintable characters are written as `\\uXXXX`: the JSON means the
    same, and a terminal can't act on them."""
    text = c.model_dump_json(indent=2)
    return "".join(
        ch if ch == "\n" or ch.isprintable() else json.dumps(ch).strip('"') for ch in text
    )
