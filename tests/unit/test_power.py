"""Power and minimum detectable regression (MDE) of the gate's 0-1 metric rule, on SYNTHETIC pools.

The simulation must apply exactly the gate's rule (policy.decide_metric over compare's paired
bootstrap), power must rise with the effect, the cases and the repeats, and the MDE must be
monotone. The normal approximation (the fast path for the PR comment) must agree with it.
"""

from __future__ import annotations

import numpy as np
import numpy.typing as npt
import pytest

from agentgate.config import GateRule
from agentgate.gate.compare import MetricComparison
from agentgate.gate.policy import EPS as POLICY_EPS
from agentgate.gate.policy import decide_metric
from agentgate.stats import power as pw
from agentgate.stats.bootstrap import paired_mean_delta, resample_indices

FloatArray = npt.NDArray[np.float64]
T = 0.05
SEED = 20261127


def _pools(n: int = 50, per_case: int = 15, seed: int = 0) -> list[FloatArray]:
    """Per-case observations like a judge's 0-1 scores: most cases stable, some noisy."""
    rng = np.random.default_rng(seed)
    pools = []
    for i in range(n):
        if i % 5 == 0:  # noisy case: a coin with p in [0.5, 0.95]
            p = rng.uniform(0.5, 0.95)
            pools.append((rng.random(per_case) < p).astype(np.float64))
        else:  # stable case, small jitter
            pools.append(np.clip(rng.normal(0.9, 0.05, per_case), 0, 1))
    return pools


def _sim(
    pools: list[FloatArray] | None = None,
    *,
    cases: int = 50,
    repeats: int = 3,
    draws: int = 400,
    resamples: int = 1000,
    threshold: float = T,
) -> pw.PowerSimulation:
    return pw.simulate_power(
        pools if pools is not None else _pools(),
        cases=cases,
        repeats=repeats,
        threshold=threshold,
        draws=draws,
        resamples=resamples,
        seed=SEED,
    )


# --- normal approximation (closed form) -------------------------------------------------------


def test_eps_matches_the_policy() -> None:
    assert pw.EPS == POLICY_EPS


def test_normal_mde_closed_form() -> None:
    # bar = max(t, 1.96 * se) = 0.05 here; plus z_0.8 * se.
    assert pw.normal_mde(se=0.01, threshold=T) == pytest.approx(0.05 + 0.8416 * 0.01, abs=1e-4)
    # A wide CI: the significance bar dominates the threshold.
    assert pw.normal_mde(se=0.04, threshold=T) == pytest.approx(
        1.95996 * 0.04 + 0.8416 * 0.04, abs=1e-4
    )


def test_normal_power_at_the_mde_is_the_target() -> None:
    for se in (0.005, 0.02, 0.05):
        for target in (0.5, 0.8, 0.95):
            mde = pw.normal_mde(se=se, threshold=T, power=target)
            assert pw.normal_power(mde, se=se, threshold=T) == pytest.approx(target, abs=1e-9)


def test_normal_power_rises_with_effect_and_falls_with_se() -> None:
    effects = [0.0, 0.03, 0.05, 0.08, 0.12, 0.2]
    powers = [pw.normal_power(e, se=0.02, threshold=T) for e in effects]
    assert powers == sorted(powers) and powers[0] < 0.01 and powers[-1] > 0.99
    assert pw.normal_power(0.1, se=0.01, threshold=T) > pw.normal_power(0.1, se=0.03, threshold=T)


def test_normal_mde_is_monotone() -> None:
    by_power = [pw.normal_mde(se=0.02, threshold=T, power=p) for p in (0.5, 0.8, 0.9, 0.95)]
    assert by_power == sorted(by_power)
    by_se = [pw.normal_mde(se=s, threshold=T) for s in (0.005, 0.01, 0.02, 0.04)]
    assert by_se == sorted(by_se)
    assert pw.normal_mde(se=0.0, threshold=T) == pytest.approx(T)


def test_zero_se_is_a_step_at_the_threshold() -> None:
    assert pw.normal_power(T, se=0.0, threshold=T) == 0.0
    assert pw.normal_power(T + 0.001, se=0.0, threshold=T) == 1.0


def test_se_helpers() -> None:
    d = np.array([0.0, -0.1, 0.1, -0.2, 0.2, 0.0])
    assert pw.se_from_deltas(d) == pytest.approx(float(np.std(d, ddof=1)) / np.sqrt(6))
    assert pw.se_from_interval(-0.0392, 0.0392) == pytest.approx(0.02, abs=1e-4)
    assert pw.mde_from_interval(-0.0392, 0.0392, threshold=T) == pytest.approx(
        pw.normal_mde(se=0.02, threshold=T), abs=1e-4
    )
    # Pools: Var(mean of K draws, cand - base) = 2 * mean(pop. variance) / K, over N cases.
    pools = [np.array([0.0, 1.0]), np.array([1.0, 1.0])]  # variances 0.25 and 0
    assert pw.se_from_pools(pools, cases=10, repeats=5) == pytest.approx(
        np.sqrt(2 * 0.125 / 5 / 10)
    )
    with pytest.raises(ValueError):
        pw.se_from_deltas(np.array([0.1]))


# --- simulation --------------------------------------------------------------------------------


def test_null_deltas_shape_and_seed() -> None:
    a = pw.simulate_null_deltas(_pools(), cases=20, repeats=3, draws=7, seed=1)
    b = pw.simulate_null_deltas(_pools(), cases=20, repeats=3, draws=7, seed=1)
    assert a.shape == (7, 20) and np.array_equal(a, b)
    # A case's delta is a difference of two means of K values from the same pool.
    assert np.all(np.abs(a) <= 1.0)


def test_null_deltas_variance_matches_the_closed_form() -> None:
    pools = _pools()
    d = pw.simulate_null_deltas(pools, cases=50, repeats=3, draws=4000, seed=2)
    expected = pw.se_from_pools(pools, cases=50, repeats=3)
    assert float(d.mean(axis=1).std()) == pytest.approx(expected, rel=0.06)


def test_power_without_a_drop_is_the_false_block_rate() -> None:
    sim = _sim()
    # Blocking needs a significant drop past the threshold: rare when nothing changed.
    assert sim.power(0.0) <= 0.025
    assert sim.power(0.5) == 1.0


def test_power_rises_with_effect_size() -> None:
    sim = _sim()
    powers = [sim.power(e) for e in (0.02, 0.05, 0.07, 0.09, 0.12)]
    assert powers == sorted(powers)
    assert powers[0] < 0.1 and powers[-1] > 0.9


def test_power_rises_with_cases_and_repeats() -> None:
    effect = 0.07
    by_cases = [_sim(cases=n).power(effect) for n in (15, 50, 150)]
    assert by_cases == sorted(by_cases) and by_cases[0] < by_cases[-1]
    by_repeats = [_sim(cases=20, repeats=k).power(effect) for k in (1, 3, 9)]
    assert by_repeats == sorted(by_repeats) and by_repeats[0] < by_repeats[-1]


def test_mde_is_monotone() -> None:
    sim = _sim()
    by_power = [sim.mde(p) for p in (0.5, 0.8, 0.9, 0.95)]
    assert by_power == sorted(by_power)
    assert all(m > T for m in by_power)
    by_cases = [_sim(cases=n).mde() for n in (15, 50, 150)]
    assert by_cases == sorted(by_cases, reverse=True)
    by_repeats = [_sim(cases=20, repeats=k).mde() for k in (1, 3, 9)]
    assert by_repeats == sorted(by_repeats, reverse=True)


def test_mde_is_where_power_reaches_the_target() -> None:
    sim = _sim()
    mde = sim.mde(0.8)
    assert sim.power(mde) < 0.8 <= sim.power(mde + 1e-9)


def test_simulation_is_seeded() -> None:
    assert np.array_equal(_sim().critical, _sim().critical)


def test_simulation_agrees_with_the_normal_approximation() -> None:
    pools = _pools()
    sim = _sim(pools, draws=1000)
    se = pw.se_from_pools(pools, cases=50, repeats=3)
    assert sim.mde() == pytest.approx(pw.normal_mde(se=se, threshold=T), abs=0.006)
    assert sim.power(0.07) == pytest.approx(pw.normal_power(0.07, se=se, threshold=T), abs=0.07)


def test_zero_variance_pools_block_just_above_the_threshold() -> None:
    pools = [np.full(6, 0.8) for _ in range(30)]
    sim = _sim(pools, cases=30)
    assert sim.power(T) == 0.0 and sim.power(T + 1e-6) == 1.0
    assert sim.mde() == pytest.approx(T)


def test_each_draws_critical_drop_is_the_gates_rule() -> None:
    """Replay draws through compare's bootstrap and policy.decide_metric at shifted data."""
    pools = _pools()
    nulls = pw.simulate_null_deltas(pools, cases=40, repeats=3, draws=12, seed=5)
    idx = resample_indices(40, resamples=1000, seed=SEED)
    critical = pw.critical_drops(nulls, threshold=T, idx=idx, confidence=0.95)
    rule = GateRule(max_regression=T)
    base = np.full(40, 0.9)
    for row, crit in zip(nulls, critical, strict=True):
        for effect in (crit - 0.002, crit + 0.002):
            cand = base + row - effect
            iv = paired_mean_delta(base, cand, idx, confidence=0.95)
            c = MetricComparison(
                metric="answer_correctness",
                kind="absolute",
                baseline=float(base.mean()),
                candidate=float(cand.mean()),
                delta=float(cand.mean() - base.mean()),
                ci_low=iv.low,
                ci_high=iv.high,
                n_cases=40,
            )
            blocked = decide_metric(c, rule).verdict == "block"
            assert blocked == (effect > crit), (effect, crit)


def test_monte_carlo_error() -> None:
    sim = _sim(draws=400)
    p = sim.power(0.07)
    assert sim.monte_carlo_error(0.07) == pytest.approx(np.sqrt(p * (1 - p) / 400))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"cases": 1},
        {"repeats": 0},
        {"draws": 0},
        {"threshold": -0.1},
    ],
)
def test_bad_inputs(kwargs: dict[str, float]) -> None:
    args: dict[str, float] = {"cases": 10, "repeats": 3, "draws": 10, "threshold": T}
    args.update(kwargs)
    with pytest.raises(ValueError):
        pw.simulate_power(
            _pools(),
            cases=int(args["cases"]),
            repeats=int(args["repeats"]),
            draws=int(args["draws"]),
            threshold=args["threshold"],
            resamples=1000,
            seed=1,
        )


def test_empty_pools_are_rejected() -> None:
    with pytest.raises(ValueError):
        pw.simulate_null_deltas([], cases=10, repeats=3, draws=5, seed=1)
    with pytest.raises(ValueError):
        pw.simulate_null_deltas([np.array([])], cases=10, repeats=3, draws=5, seed=1)


def test_mde_target_must_be_a_probability() -> None:
    sim = _sim(draws=100)
    for bad in (0.0, 1.0, 1.5):
        with pytest.raises(ValueError):
            sim.mde(bad)
    with pytest.raises(ValueError):
        pw.normal_mde(se=0.01, threshold=T, power=1.0)
