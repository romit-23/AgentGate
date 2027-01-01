"""Compare two Inspect logs of the same task, sample by sample: paired difference, CI, verdict.

- The unit is the sample. Its scored epochs are averaged first and are never treated as
  independent evidence. A sample is paired when both logs have at least one scored epoch of it.
- Logs that don't measure the same thing (task, scorer, questions) raise NotComparableError with
  every reason at once.
- Block, warn and pass follow the gate's rule for 0-1 metrics (agentgate/gate/policy.py).
- Missing scores never decide silently. A sample that errored or got no usable score drops out of
  the paired result, so a candidate that crashes on exactly the samples it would fail looks
  unchanged or better. The comparison is therefore repeated over every matched sample with each
  missing epoch counted as 0, and there is no verdict when too many samples are missing or when
  the two answers disagree.

Pure functions: no I/O, no logging.
"""

from __future__ import annotations

from collections.abc import Sequence
from statistics import fmean

import numpy as np

from agentgate.gate.policy import EPS, MINUS
from agentgate.inspect_logs.model import (
    InspectComparison,
    InspectRun,
    InspectSample,
    InspectVerdict,
    IntervalResult,
    LogRef,
    NotComparableError,
    SideCounts,
)
from agentgate.stats.bootstrap import paired_mean_delta, resample_indices
from agentgate.stats.power import mde_from_interval

# The index matrix holds resamples x n int64 values: 20M of them are 160 MB, and the resampled
# differences take as much again.
MAX_INDEX_CELLS = 20_000_000
MIN_REDUCED_RESAMPLES = 1000
MAX_LISTED = 5  # ids named in a message
SELF_GRADED = '"model_under_test"'  # in a fingerprint (reader.py): no separate grader was set


def compare_logs(
    base: InspectRun,
    cand: InspectRun,
    *,
    max_drop: float = 0.05,
    max_missing_rate: float = 0.05,
    min_samples: int = 10,
    allow_partial: bool = False,
    confidence: float = 0.95,
    resamples: int = 10_000,
    seed: int = 20261127,
) -> InspectComparison:
    """The paired comparison of two logs. Raises NotComparableError when they must not be
    compared, and ValueError for an option out of range."""
    _check_options(max_drop, max_missing_rate, min_samples, confidence, resamples)
    reasons = _stop_reasons(base, cand, allow_partial=allow_partial)
    if reasons:
        raise NotComparableError(reasons)

    notes = _notes(base, cand)
    shared = {s.sample_id for s in base.samples} & {s.sample_id for s in cand.samples}
    base_counts, cand_counts = _counts(base, shared), _counts(cand, shared)

    b, c = _sample_means(base), _sample_means(cand)
    b0, c0 = _sample_means(base, missing_as_zero=True), _sample_means(cand, missing_as_zero=True)
    paired, matched = sorted(b.keys() & c.keys()), sorted(shared)

    # One number for both intervals, from the larger of the two.
    used = _resamples_for(len(matched), resamples)
    if used < resamples:
        notes.append(
            f"resamples reduced from {resamples} to {used} to limit memory "
            f"({len(matched)} matched samples)"
        )

    def interval(
        ids: list[str], base_means: dict[str, float], cand_means: dict[str, float]
    ) -> IntervalResult:
        return _interval(
            [base_means[i] for i in ids],
            [cand_means[i] for i in ids],
            min_samples=min_samples,
            confidence=confidence,
            resamples=used,
            seed=seed,
        )

    result = interval(paired, b, c)
    missing = any(k.errored + k.unscored + k.partial for k in (base_counts, cand_counts))
    as_zero = interval(matched, b0, c0) if missing else None
    regressed = [i for i in paired if c[i] < b[i] - EPS]
    improved = [i for i in paired if c[i] > b[i] + EPS]

    mde: float | None = None
    if result.ci_low is not None and result.ci_high is not None:
        # A zero-width CI (every sample changed by the same amount, usually 0) has no spread to
        # estimate power from: the formula would return `max_drop` itself, as if it were certain.
        if result.ci_high - result.ci_low > EPS:
            mde = mde_from_interval(
                result.ci_low, result.ci_high, threshold=max_drop, confidence=confidence
            )
        if not regressed and not improved:
            notes.append(
                f"no sample's score changed, so the CI has zero width: this shows no change in "
                f"these {result.n} samples, not that the two are equal"
            )

    verdict: InspectVerdict
    problem = (
        _too_few_reason(len(paired), len(shared), min_samples)
        or _missing_rate_reason(base_counts, cand_counts, max_missing_rate)
        or _missing_decides_reason(result, as_zero, base_counts, cand_counts, max_drop)
    )
    if problem is not None:
        verdict, reason = "no_verdict", problem
    else:
        verdict = _verdict(result, max_drop)
        reason = _verdict_reason(verdict, result, max_drop, confidence)

    return InspectComparison(
        task=base.task,
        dataset=base.dataset,
        scorer=base.scorer,
        scorer_key=base.scorer_key,
        baseline_log=_log_ref(base),
        candidate_log=_log_ref(cand),
        baseline_counts=base_counts,
        candidate_counts=cand_counts,
        result=result,
        missing_as_zero=as_zero,
        regressed=regressed,
        improved=improved,
        mde=mde,
        max_drop=max_drop,
        max_missing_rate=max_missing_rate,
        min_samples=min_samples,
        confidence=confidence,
        resamples=used,
        seed=seed,
        verdict=verdict,
        reason=reason,
        notes=notes,
    )


def _check_options(
    max_drop: float, max_missing_rate: float, min_samples: int, confidence: float, resamples: int
) -> None:
    if not 0 <= max_drop <= 1:
        raise ValueError("max_drop must be from 0 to 1")
    if not 0 <= max_missing_rate <= 1:
        raise ValueError("max_missing_rate must be from 0 to 1")
    if min_samples < 2:
        raise ValueError("min_samples must be at least 2")
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between 0 and 1 (both excluded)")
    if resamples < 1:
        raise ValueError("resamples must be at least 1")


# --- are the logs comparable? -----------------------------------------------------------------


def _stop_reasons(base: InspectRun, cand: InspectRun, *, allow_partial: bool) -> list[str]:
    reasons: list[str] = []
    if base.eval_id == cand.eval_id:
        reasons.append(f"both logs are the same run (eval_id {base.eval_id})")
    if base.task != cand.task:
        reasons.append(f"different tasks: {base.task} vs {cand.task}")
    if base.task_version != cand.task_version:
        reasons.append(f"different task versions: {base.task_version} vs {cand.task_version}")
    if base.scorer != cand.scorer:
        reasons.append(f"different scorers: {base.scorer} vs {cand.scorer}")
    elif base.scorer_fingerprint != cand.scorer_fingerprint:
        # Another scorer always has another fingerprint: that is one problem, not two.
        reasons.append(
            f"scorer {base.scorer} has different settings: "
            f"{base.scorer_fingerprint} vs {cand.scorer_fingerprint}"
        )
        if any(SELF_GRADED in run.scorer_fingerprint for run in (base, cand)):
            reasons.append(
                "a run was graded by the model under test: give both runs the same grader "
                "(inspect eval --model-role grader=...)"
            )
    if base.scorer_key != cand.scorer_key:
        reasons.append(f"different score keys: {base.scorer_key} vs {cand.scorer_key}")

    b = {s.sample_id: s.content_hash for s in base.samples}
    c = {s.sample_id: s.content_hash for s in cand.samples}
    changed = sorted(i for i in b.keys() & c.keys() if b[i] != c[i])
    if changed:
        reasons.append(
            f"{_samples(len(changed))} with the same id but different content: {_listed(changed)}"
        )
    if not allow_partial:
        for side, only in (
            ("baseline", sorted(b.keys() - c.keys())),
            ("candidate", sorted(c.keys() - b.keys())),
        ):
            if only:
                reasons.append(f"{_samples(len(only))} only in the {side}: {_listed(only)}")
    return reasons


def _notes(base: InspectRun, cand: InspectRun) -> list[str]:
    notes: list[str] = []
    if base.dataset != cand.dataset:
        notes.append(f"different dataset names: {base.dataset} vs {cand.dataset}")
    changed = [
        f"{name} {base.task_args.get(name, 'not set')} vs {cand.task_args.get(name, 'not set')}"
        for name in sorted(base.task_args.keys() | cand.task_args.keys())
        if base.task_args.get(name) != cand.task_args.get(name)
    ]
    if changed:
        notes.append(f"different task args: {', '.join(changed)}")
    if base.epochs != cand.epochs:
        notes.append(f"different epochs per sample: {base.epochs} vs {cand.epochs}")
    if base.inspect_version != cand.inspect_version:
        notes.append(
            f"different Inspect versions: {base.inspect_version} vs {cand.inspect_version}"
        )
    b, c = {s.sample_id for s in base.samples}, {s.sample_id for s in cand.samples}
    if b != c:  # only reached under allow_partial
        notes.append(
            f"partial comparison: {_samples(len(b - c))} only in the baseline and "
            f"{len(c - b)} only in the candidate are left out"
        )
    return notes


# --- numbers ----------------------------------------------------------------------------------


def _sample_means(run: InspectRun, *, missing_as_zero: bool = False) -> dict[str, float]:
    """Sample id -> the mean of its scored epochs; samples with none are left out. With
    `missing_as_zero`, errored and unscored epochs count 0 and no sample is left out."""
    means: dict[str, float] = {}
    for s in run.samples:
        values = [e.value for e in s.epochs if e.state == "scored" and e.value is not None]
        if missing_as_zero:
            values += [0.0] * (len(s.epochs) - len(values))
            values = values or [0.0]  # a sample with no epoch at all is missing too
        if values:
            means[s.sample_id] = fmean(values)
    return means


def _interval(
    base: Sequence[float],
    cand: Sequence[float],
    *,
    min_samples: int,
    confidence: float,
    resamples: int,
    seed: int,
) -> IntervalResult:
    n = len(base)
    if n == 0:
        return IntervalResult(
            baseline=None, candidate=None, delta=None, ci_low=None, ci_high=None, n=0
        )
    bv, cv = np.array(base, dtype=np.float64), np.array(cand, dtype=np.float64)
    low: float | None = None
    high: float | None = None
    if n >= min_samples:
        idx = resample_indices(n, resamples=resamples, seed=seed)
        iv = paired_mean_delta(bv, cv, idx, confidence=confidence)
        low, high = iv.low, iv.high
    return IntervalResult(
        baseline=float(bv.mean()),
        candidate=float(cv.mean()),
        delta=float(cv.mean() - bv.mean()),
        ci_low=low,
        ci_high=high,
        n=n,
    )


def _resamples_for(n: int, resamples: int) -> int:
    if resamples * n <= MAX_INDEX_CELLS:
        return resamples
    return min(resamples, max(MIN_REDUCED_RESAMPLES, MAX_INDEX_CELLS // n))


def _has(sample: InspectSample, state: str) -> bool:
    return any(e.state == state for e in sample.epochs)


def _counts(run: InspectRun, shared: set[str]) -> SideCounts:
    matched = [s for s in run.samples if s.sample_id in shared]
    unscored_or_errored = [s for s in matched if not _has(s, "scored")]
    errored = sum(_has(s, "errored") for s in unscored_or_errored)
    return SideCounts(
        total=len(run.samples),
        matched=len(matched),
        unmatched=len(run.samples) - len(matched),
        errored=errored,
        unscored=len(unscored_or_errored) - errored,
        partial=sum(
            _has(s, "scored") and any(e.state != "scored" for e in s.epochs) for s in matched
        ),
    )


# --- verdict ----------------------------------------------------------------------------------


def _delta(r: IntervalResult) -> float:
    if r.delta is None:  # _too_few_reason comes first, so this is a bug, never a pass
        raise ValueError("no paired samples: there is no difference to judge")
    return r.delta


def _verdict(r: IntervalResult, max_drop: float) -> InspectVerdict:
    """The gate's rule for 0-1 metrics; a change exactly at the threshold passes."""
    if _delta(r) >= -max_drop - EPS:
        return "pass"
    return "block" if r.ci_high is not None and r.ci_high < 0 else "warn"


def _verdict_reason(
    verdict: InspectVerdict, r: IntervalResult, max_drop: float, confidence: float
) -> str:
    if verdict == "pass":
        return f"the change of {_signed(_delta(r))} is within the allowed drop of {max_drop:g}"
    drop = f"the score fell by {-_delta(r):.3f}, more than the allowed {max_drop:g}"
    ci = f"the {confidence * 100:g}% CI [{_signed(r.ci_low or 0)}, {_signed(r.ci_high or 0)}]"
    if verdict == "block":
        return f"{drop}, and {ci} excludes 0"
    return f"{drop}, but {ci} includes 0, so it may be noise"


def _too_few_reason(paired: int, matched: int, min_samples: int) -> str | None:
    if matched == 0:
        return "the logs have no samples in common"
    if paired == 0:
        return "no sample was scored in both logs"
    if paired < min_samples:
        return f"only {_samples(paired)} scored in both logs, below the minimum of {min_samples}"
    return None


def _missing_rate_reason(base: SideCounts, cand: SideCounts, limit: float) -> str | None:
    over = [
        f"the {side} has {c.errored} errored and {c.unscored} unscored of {c.matched} matched "
        f"samples ({(c.errored + c.unscored) / c.matched:.1%})"
        for side, c in (("baseline", base), ("candidate", cand))
        if c.matched and (c.errored + c.unscored) / c.matched > limit + EPS
    ]
    return f"{' and '.join(over)}, above the limit of {limit * 100:g}%" if over else None


def _missing_decides_reason(
    result: IntervalResult,
    as_zero: IntervalResult | None,
    base: SideCounts,
    cand: SideCounts,
    max_drop: float,
) -> str | None:
    if as_zero is None:
        return None
    before, after = _verdict(result, max_drop), _verdict(as_zero, max_drop)
    if before == after:
        return None
    who = " and ".join(
        f"the {side} has {c.errored} errored, {c.unscored} unscored and {c.partial} partly "
        "scored samples"
        for side, c in (("baseline", base), ("candidate", cand))
        if c.errored or c.unscored or c.partial
    )
    text = (
        f"{who}, and counting the missing scores as 0 changes the verdict from {before} to {after}"
    )
    if _delta(as_zero) < _delta(result):
        return f"{text}: leaving them out makes the candidate look better"
    if _delta(as_zero) > _delta(result):
        return f"{text}: leaving them out makes the candidate look worse"
    return text


# --- text -------------------------------------------------------------------------------------


def _signed(value: float) -> str:
    text = f"{value:+.3f}"
    return "0.000" if text[1:] == "0.000" else text.replace("-", MINUS)


def _samples(n: int) -> str:
    return f"{n} sample" if n == 1 else f"{n} samples"


def _listed(ids: list[str]) -> str:
    shown = ", ".join(ids[:MAX_LISTED])
    more = len(ids) - MAX_LISTED
    return f"{shown} and {more} more" if more > 0 else shown


def _log_ref(run: InspectRun) -> LogRef:
    return LogRef(
        path=run.path,
        eval_id=run.eval_id,
        model=run.model,
        created=run.created,
        git_commit=run.git_commit,
        inspect_version=run.inspect_version,
    )
