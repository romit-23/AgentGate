"""Judge vs human: agreement and Cohen's kappa per metric (PRD 8, ADR 0008).

The headline is kappa on the labeled sample, which over-represents answers the judge failed. The
weighted figures re-weight each judge class to its share of the population. They are approximate:
the sample takes at most one answer per case, so answers inside a class are not equally likely.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
from pydantic import BaseModel

from agentgate.validation.labels import Label
from agentgate.validation.sample import METRICS, MIN_LABELS, Metric, Sample

KAPPA_TARGET = 0.6
RESAMPLES = 10_000
CONFIDENCE = 0.95
SWEEP = (0.5, 0.6, 0.7, 0.8, 0.9, 1.0)

Verdict = Literal["pass", "fail", "incomplete"]


@dataclass(frozen=True)
class Pair:
    """One labeled answer: the judge's score and the human's decision."""

    item_id: str
    judge: float
    human: bool


class Table(BaseModel):
    """Counts (or weights) of judge x human decisions."""

    both_pass: float = 0
    judge_pass_human_fail: float = 0  # a bad answer the judge let through
    judge_fail_human_pass: float = 0  # a good answer the judge failed
    both_fail: float = 0

    @property
    def n(self) -> float:
        return (
            self.both_pass
            + self.judge_pass_human_fail
            + self.judge_fail_human_pass
            + self.both_fail
        )

    @property
    def agreement(self) -> float | None:
        return (self.both_pass + self.both_fail) / self.n if self.n else None

    @property
    def kappa(self) -> float | None:
        """Cohen's kappa; None when chance agreement is 1 (both raters used a single class)."""
        if not self.n:
            return None
        judge_pass = (self.both_pass + self.judge_pass_human_fail) / self.n
        human_pass = (self.both_pass + self.judge_fail_human_pass) / self.n
        chance = judge_pass * human_pass + (1 - judge_pass) * (1 - human_pass)
        if chance >= 1 - 1e-12:
            return None
        return ((self.agreement or 0.0) - chance) / (1 - chance)


def tabulate(pairs: Sequence[Pair], threshold: float) -> Table:
    t = Table()
    for p in pairs:
        judge = p.judge >= threshold
        if judge and p.human:
            t.both_pass += 1
        elif judge:
            t.judge_pass_human_fail += 1
        elif p.human:
            t.judge_fail_human_pass += 1
        else:
            t.both_fail += 1
    return t


def weighted(table: Table, fail_share: float) -> Table | None:
    """The table with the judge's classes re-weighted to their population shares.

    None when a class the population has is missing from the labels: nothing to re-weight.
    """
    passed = table.both_pass + table.judge_pass_human_fail
    failed = table.judge_fail_human_pass + table.both_fail
    if (not passed and fail_share < 1) or (not failed and fail_share > 0):
        return None
    wp = (1 - fail_share) / passed if passed else 0.0
    wf = fail_share / failed if failed else 0.0
    return Table(
        both_pass=table.both_pass * wp,
        judge_pass_human_fail=table.judge_pass_human_fail * wp,
        judge_fail_human_pass=table.judge_fail_human_pass * wf,
        both_fail=table.both_fail * wf,
    )


def kappa_interval(
    pairs: Sequence[Pair], threshold: float, *, seed: int, resamples: int = RESAMPLES
) -> tuple[float, float] | None:
    """Percentile bootstrap over answers. Resamples with an undefined kappa are dropped; None when
    more than 5% are (the interval would describe a different, easier population)."""
    n = len(pairs)
    if n < 2:
        return None
    judge = np.array([p.judge >= threshold for p in pairs])
    human = np.array([p.human for p in pairs])
    idx = np.random.default_rng(seed).integers(0, n, size=(resamples, n))
    j, h = judge[idx], human[idx]
    agree = (j == h).mean(axis=1)
    pj, ph = j.mean(axis=1), h.mean(axis=1)
    chance = pj * ph + (1 - pj) * (1 - ph)
    ok = chance < 1 - 1e-12
    if ok.mean() < 0.95:
        return None
    kappas = (agree[ok] - chance[ok]) / (1 - chance[ok])
    tail = (1 - CONFIDENCE) / 2 * 100
    low, high = np.percentile(kappas, [tail, 100 - tail])
    return float(low), float(high)


class MetricAgreement(BaseModel):
    metric: Metric
    labeled: int  # answers with a yes or no
    unsure: int
    missing: int  # answers with no label yet
    table: Table
    agreement: float | None
    kappa: float | None
    kappa_ci: tuple[float, float] | None
    population_fail_share: float | None
    weighted_agreement: float | None
    weighted_kappa: float | None
    sweep: dict[str, float | None]  # kappa at other judge thresholds
    disagreements: list[str]  # item ids
    # Agreement on stored answers and on altered ones (ADR 0009), when the sample has both.
    by_origin: dict[str, Table] = {}
    verdict: Verdict


class ValidationReport(BaseModel):
    sample_id: str
    judge_model: str
    judge_fingerprint: str
    dataset_id: str
    run_ids: list[str]
    sample_size: int
    threshold: float
    target: float = KAPPA_TARGET
    metrics: list[MetricAgreement]

    @property
    def verdict(self) -> Verdict:
        verdicts = {m.verdict for m in self.metrics}
        if "incomplete" in verdicts:
            return "incomplete"
        return "fail" if "fail" in verdicts else "pass"


def _metric(sample: Sample, labels: dict[str, Label], metric: Metric) -> MetricAgreement:
    pairs: list[Pair] = []
    unsure = missing = 0
    for item in sample.items:
        score = item.judge_scores.get(metric)
        if score is None:
            continue  # the judge doesn't score this metric on this answer
        label = labels.get(item.item_id)
        value = label.value(metric) if label else None
        if value is None:
            missing += 1
        elif value == "unsure":
            unsure += 1
        else:
            pairs.append(Pair(item.item_id, score, value == "yes"))

    threshold = sample.judge_pass_threshold
    table = tabulate(pairs, threshold)
    kappa = table.kappa
    population = sample.population.get(metric)  # none: the judge version hasn't scored one
    fail_share = population.fail_share if population else None
    reweighted = weighted(table, fail_share) if fail_share is not None else None
    altered = {i.item_id for i in sample.items if i.corruption is not None}
    by_origin = {}
    if altered:
        by_origin = {
            "as stored": tabulate([p for p in pairs if p.item_id not in altered], threshold),
            "altered": tabulate([p for p in pairs if p.item_id in altered], threshold),
        }
    verdict: Verdict
    if len(pairs) < MIN_LABELS or kappa is None:
        verdict = "incomplete"
    else:
        verdict = "pass" if kappa >= KAPPA_TARGET else "fail"
    return MetricAgreement(
        metric=metric,
        labeled=len(pairs),
        unsure=unsure,
        missing=missing,
        table=table,
        agreement=table.agreement,
        kappa=kappa,
        kappa_ci=kappa_interval(pairs, threshold, seed=sample.seed),
        population_fail_share=fail_share,
        weighted_agreement=reweighted.agreement if reweighted else None,
        weighted_kappa=reweighted.kappa if reweighted else None,
        sweep={f"{t:.1f}": tabulate(pairs, t).kappa for t in SWEEP},
        by_origin=by_origin,
        disagreements=[p.item_id for p in pairs if (p.judge >= threshold) != p.human],
        verdict=verdict,
    )


def validate(sample_id: str, sample: Sample, labels: dict[str, Label]) -> ValidationReport:
    return ValidationReport(
        sample_id=sample_id,
        judge_model=sample.judge_model,
        judge_fingerprint=sample.judge_fingerprint,
        dataset_id=sample.dataset_id,
        run_ids=sample.run_ids,
        sample_size=len(sample.items),
        threshold=sample.judge_pass_threshold,
        metrics=[_metric(sample, labels, m) for m in METRICS if m in sample.metrics],
    )


def _num(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def render_markdown(report: ValidationReport, sample: Sample) -> str:
    lines = [
        f"Judge validation: {report.verdict.upper()} "
        f"(target kappa >= {report.target:g} per metric)",
        "",
        "| Metric | Labeled | Unsure | Agreement | Kappa | 95% CI | Verdict |",
        "|---|---|---|---|---|---|---|",
    ]
    for m in report.metrics:
        ci = f"[{m.kappa_ci[0]:.2f}, {m.kappa_ci[1]:.2f}]" if m.kappa_ci else "n/a"
        lines.append(
            f"| {m.metric} | {m.labeled} | {m.unsure} | {_pct(m.agreement)} | {_num(m.kappa)} "
            f"| {ci} | {m.verdict} |"
        )
    for m in report.metrics:
        t = m.table
        lines += [
            "",
            f"**{m.metric}** (judge passes at >= {report.threshold:g})",
            "",
            "| | human: pass | human: fail |",
            "|---|---|---|",
            f"| judge: pass | {t.both_pass:g} | {t.judge_pass_human_fail:g} |",
            f"| judge: fail | {t.judge_fail_human_pass:g} | {t.both_fail:g} |",
            "",
            "Kappa at other judge thresholds: "
            + ", ".join(f"{k}: {_num(v)}" for k, v in m.sweep.items())
            + ".",
        ]
        if m.population_fail_share is not None:
            lines.append(
                f"Re-weighted to the judge's population fail rate ({m.population_fail_share:.1%}): "
                f"agreement {_pct(m.weighted_agreement)}, kappa {_num(m.weighted_kappa)}."
            )
        for origin, part in m.by_origin.items():
            lines.append(
                f"Answers {origin}: n={part.n:g}, agreement {_pct(part.agreement)}, "
                f"kappa {_num(part.kappa)}."
            )
        if m.missing:
            lines.append(f"Not labeled yet: {m.missing}.")
        if m.disagreements:
            by_id = {i.item_id: i for i in sample.items}
            listed = ", ".join(
                f"{i} ({by_id[i].case_id}, judge {_num(by_id[i].judge_scores.get(m.metric))})"
                for i in m.disagreements
            )
            lines.append(f"Disagreements: {listed}.")
    lines += [
        "",
        f"Sample `{report.sample_id[:12]}` ({report.sample_size} answers), judge "
        f"`{report.judge_model}` fingerprint `{report.judge_fingerprint}`, dataset "
        f"`{report.dataset_id[:12]}`, runs {', '.join(r[:8] for r in report.run_ids)}.",
    ]
    return "\n".join(lines)
