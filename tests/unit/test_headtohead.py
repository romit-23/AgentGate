"""`agentgate edge-test`: four gates replayed head to head on A/A pairs and injected regressions."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import typer
from pydantic import SecretStr
from typer.testing import CliRunner

from agentgate.config import ConfigError, GateConfig, load_config
from agentgate.gate.aa import RunPair
from agentgate.gate.compare import compare_runs
from agentgate.gate.data import RunData
from agentgate.gate.policy import decide_metric
from agentgate.settings import GateSettings
from agentgate.stats.bootstrap import resample_indices
from agentgate.validation import headtohead as h2h
from agentgate.validation.headtohead import MetricTest
from tests.unit.fakes import make_run_data, make_security_run_data

REPO = Path(__file__).resolve().parents[2]
RESAMPLES = 1000


def _settings() -> GateSettings:
    return GateSettings(
        _env_file=None, judge_model=None, judge_version=None, max_usd_per_gate_run=None
    )


@pytest.fixture(scope="module")
def cfg() -> GateConfig:
    base = load_config(REPO / "agentgate.yaml", settings=_settings())
    return base.model_copy(update={"stats": base.stats.model_copy(update={"resamples": RESAMPLES})})


def _runs(n: int, *, noise: float = 0.04, version: str = "v-base") -> list[RunData]:
    return [
        make_run_data(
            f"run-{i}",
            noise=noise,
            seed=100 + i,
            version_id=version,
            finished_at=f"2026-12-01T{10 + i:02d}:00:00+00:00",
        )
        for i in range(n)
    ]


def _pairs(n: int, **kw: Any) -> list[RunPair]:
    return [RunPair(r, None) for r in _runs(n, **kw)]


# --- the three samples of pairs ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("n", "ordered", "sequential", "disjoint"), [(11, 110, 10, 5), (5, 20, 4, 2)]
)
def test_pair_samples(n: int, ordered: int, sequential: int, disjoint: int) -> None:
    assert len(h2h.ordered_pairs(n)) == ordered
    assert h2h.sequential_pairs(n) == [(i, i + 1) for i in range(sequential)]
    dis = h2h.disjoint_pairs(n)
    assert len(dis) == disjoint
    used = [i for p in dis for i in p]
    assert len(used) == len(set(used))  # no run is used twice


# --- statistics -------------------------------------------------------------------------------


def test_bootstrap_p_value_edges() -> None:
    idx = resample_indices(20, resamples=RESAMPLES, seed=1)
    assert h2h.bootstrap_p_value(np.full(20, -0.1), idx) == 0.0
    assert h2h.bootstrap_p_value(np.zeros(20), idx) == 1.0
    noisy = np.random.default_rng(3).normal(0, 1, 20)
    assert 0.0 < h2h.bootstrap_p_value(noisy, idx) <= 1.0


def test_holm_step_down() -> None:
    p = {"a": 0.01, "b": 0.02, "c": 0.04}
    # 0.01 <= 0.05/3, 0.02 <= 0.05/2, 0.04 <= 0.05/1: all rejected
    assert h2h.holm(p, 0.05) == {"a", "b", "c"}
    # 0.02 > 0.05/3: stop at the first, nothing rejected
    assert h2h.holm({"a": 0.02, "b": 0.03, "c": 0.04}, 0.05) == set()
    # b is over 0.05/1 even at the last step
    assert h2h.holm({"a": 0.001, "b": 0.06, "c": 0.001}, 0.05) == {"a", "c"}
    assert h2h.holm({}, 0.05) == set()


def test_inject_drop_moves_the_mean_by_exactly_the_size() -> None:
    values = np.random.default_rng(0).uniform(0, 1, 50)
    out = h2h.inject_drop(values, 0.08, np.random.default_rng(7))
    assert out.mean() == pytest.approx(values.mean() - 0.08)
    assert (out >= 0).all() and (out <= values).all()
    assert values.mean() != out.mean()  # the input is not modified in place
    again = h2h.inject_drop(values, 0.08, np.random.default_rng(7))
    assert np.array_equal(out, again)


def test_inject_drop_rejects_an_impossible_size() -> None:
    with pytest.raises(ValueError, match="cannot drop"):
        h2h.inject_drop(np.full(10, 0.01), 0.05, np.random.default_rng(0))


# --- the four gates on one pair -----------------------------------------------------------------


def _test(metric: str, delta: float, low: float, high: float, p: float) -> MetricTest:
    return MetricTest(
        metric=metric,
        baseline=0.9,
        candidate=0.9 + delta,
        delta=delta,
        ci_low=low,
        ci_high=high,
        p_value=p,
        n=50,
    )


def test_gates_on_a_clear_regression(cfg: GateConfig) -> None:
    tests = {
        "answer_correctness": _test("answer_correctness", -0.10, -0.15, -0.05, 0.0),
        "tool_selection_accuracy": _test("tool_selection_accuracy", 0.0, -0.02, 0.02, 1.0),
        "retrieval_recall_at_5": _test("retrieval_recall_at_5", 0.0, -0.02, 0.02, 1.0),
    }
    blocks = h2h.blocked_by(tests, cfg)
    assert all(blocks[g] == {"answer_correctness"} for g in h2h.GATES)


def test_gates_below_the_threshold(cfg: GateConfig) -> None:
    tests = {"answer_correctness": _test("answer_correctness", -0.03, -0.05, -0.01, 0.002)}
    blocks = h2h.blocked_by(tests, cfg)
    assert blocks == {
        "threshold": set(),
        "any_drop": {"answer_correctness"},
        "policy": set(),
        "policy_holm": set(),
    }


def test_threshold_without_ci(cfg: GateConfig) -> None:
    tests = {"answer_correctness": _test("answer_correctness", -0.06, -0.12, 0.01, 0.08)}
    blocks = h2h.blocked_by(tests, cfg)
    assert blocks["threshold"] == {"answer_correctness"}
    assert blocks["policy"] == set() == blocks["policy_holm"]


def test_holm_is_stricter_than_the_policy(cfg: GateConfig) -> None:
    tests = {
        "answer_correctness": _test("answer_correctness", -0.06, -0.11, -0.001, 0.04),
        "tool_selection_accuracy": _test("tool_selection_accuracy", 0.0, -0.02, 0.02, 0.9),
        "retrieval_recall_at_5": _test("retrieval_recall_at_5", 0.0, -0.02, 0.02, 0.9),
    }
    blocks = h2h.blocked_by(tests, cfg)
    assert blocks["policy"] == {"answer_correctness"}
    assert blocks["policy_holm"] == set()  # 0.04 > 0.05/3


def test_skipped_metric_never_blocks(cfg: GateConfig) -> None:
    skipped = MetricTest(
        metric="answer_correctness",
        baseline=0.9,
        candidate=0.5,
        delta=-0.4,
        ci_low=None,
        ci_high=None,
        p_value=None,
        n=5,
    )
    blocks = h2h.blocked_by({"answer_correctness": skipped}, cfg)
    assert all(not b for b in blocks.values())


def test_blocking_metrics_leave_out_warn_only_and_time(cfg: GateConfig) -> None:
    assert h2h.blocking_metrics(cfg) == [
        "answer_correctness",
        "tool_selection_accuracy",
        "retrieval_recall_at_5",
    ]


def test_policy_gate_is_exactly_the_product(cfg: GateConfig) -> None:
    """Gate (3) on arrays gives the same per-metric verdict as compare_runs + decide_metric."""
    runs = _runs(3) + [
        make_run_data("run-bad", noise=0.04, seed=9, shift={"answer_correctness": -0.08})
    ]
    cache: dict[int, Any] = {}
    for base in runs:
        for cand in runs:
            if base is cand:
                continue
            cmp = compare_runs(base, cand, cfg)
            product = {
                m.metric: decide_metric(m, cfg.gates[m.metric]).verdict == "block"  # type: ignore[index]
                for m in cmp.metrics
                if m.metric in h2h.blocking_metrics(cfg)
            }
            tests = h2h.pair_tests(base, cand, cfg, cache)
            ours = h2h.blocked_by(tests, cfg)["policy"]
            assert {m for m, b in product.items() if b} == ours
            for m in cmp.metrics:
                if m.metric in tests:
                    assert tests[m.metric].ci_low == m.ci_low
                    assert tests[m.metric].ci_high == m.ci_high


# --- picking the runs ---------------------------------------------------------------------------


def test_select_runs_orders_filters_and_pairs_security() -> None:
    golden = _runs(3)
    other = make_run_data("other", version_id="v-other", finished_at="2026-12-01T09:00:00+00:00")
    limited = make_run_data("lim", case_limit=5, finished_at="2026-12-01T09:30:00+00:00")
    failed = make_run_data("bad", status="failed", finished_at="2026-12-01T09:40:00+00:00")
    sec = [
        make_security_run_data(
            f"sec-{i}", version_id="v-base", finished_at=f"2026-12-01T{10 + i:02d}:05:00+00:00"
        )
        for i in (0, 2)
    ]
    sec_id = sec[0].run.dataset_id
    version, pairs = h2h.select_runs(
        [golden[2], sec[1], other, golden[0], limited, failed, sec[0], golden[1]],
        dataset_id="ds-hash",
        security_dataset_id=sec_id,
        judge_fingerprint="judge-fp",
        version=None,
    )
    assert version == "v-base"
    assert [p.golden.run.run_id for p in pairs] == ["run-0", "run-1", "run-2"]
    assert [p.security.run.run_id if p.security else None for p in pairs] == [
        "sec-0",
        None,
        "sec-2",
    ]


def test_select_runs_by_version_prefix_and_too_few() -> None:
    runs = _runs(2) + _runs(3, version="v-many")
    version, pairs = h2h.select_runs(
        runs,
        dataset_id="ds-hash",
        security_dataset_id=None,
        judge_fingerprint="judge-fp",
        version=None,
    )
    assert version == "v-many" and len(pairs) == 3
    version, pairs = h2h.select_runs(
        runs,
        dataset_id="ds-hash",
        security_dataset_id=None,
        judge_fingerprint="judge-fp",
        version="v-ba",
    )
    assert version == "v-base" and len(pairs) == 2
    with pytest.raises(ConfigError, match="at least 2"):
        h2h.select_runs(
            runs,
            dataset_id="ds-hash",
            security_dataset_id=None,
            judge_fingerprint="other-fp",
            version=None,
        )


def test_database_url_prefers_the_agentgate_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings().model_copy(update={"database_url": SecretStr("postgresql://s/db")})
    monkeypatch.delenv("AGENTGATE_DATABASE_URL", raising=False)
    assert h2h.database_url(settings) == "postgresql://s/db"
    monkeypatch.setenv("AGENTGATE_DATABASE_URL", "postgresql://a/db")
    assert h2h.database_url(settings) == "postgresql://a/db"


# --- the whole analysis -------------------------------------------------------------------------


def _analyze(cfg: GateConfig, pairs: list[RunPair], seed: int = 5) -> h2h.HeadToHeadReport:
    return h2h.analyze(
        pairs,
        cfg,
        source=h2h.SourceInfo(name="bundle", note="test runs"),
        sizes=[0.02, 0.10],
        draws=40,
        seed=seed,
        git_sha="abc",
    )


def test_analyze_samples_and_curve(cfg: GateConfig) -> None:
    report = _analyze(cfg, _pairs(5))
    samples = {s.sample: s for s in report.samples}
    assert (samples["ordered"].pairs, samples["sequential"].pairs, samples["disjoint"].pairs) == (
        20,
        4,
        2,
    )
    assert samples["ordered"].bound == {g: None for g in h2h.GATES}  # not independent
    assert samples["disjoint"].bound["policy"] is not None
    assert report.cross_check == (20, 20)
    cells = {(c.metric, c.size): c for c in report.catch}
    assert set(cells) == {
        (m, s) for m in ("answer_correctness", "tool_selection_accuracy") for s in (0.02, 0.10)
    }
    big = cells[("answer_correctness", 0.10)]
    assert big.draws == 40
    assert big.caught["any_drop"] == 1.0
    assert big.caught["threshold"] >= big.caught["policy"] >= big.caught["policy_holm"]
    small = cells[("answer_correctness", 0.02)]
    assert small.caught["threshold"] <= big.caught["threshold"]
    assert big.mean_delta == pytest.approx(
        np.mean([a.mean_delta for a in report.metrics_aa if a.metric == "answer_correctness"])
        - 0.10,
        abs=0.05,
    )
    assert {t.metric for t in report.time} == {"latency_p95", "cost_per_success"}


def test_analyze_is_seeded(cfg: GateConfig) -> None:
    pairs = _pairs(4)
    assert _analyze(cfg, pairs).catch == _analyze(cfg, pairs).catch


def test_analyze_counts_a_noisy_aa_block(cfg: GateConfig) -> None:
    """A planted shift in one run shows up as a false block in every gate's ordered-pair count."""
    runs = _runs(3) + [
        make_run_data(
            "run-low",
            noise=0.04,
            seed=50,
            shift={"answer_correctness": -0.1},
            finished_at="2026-12-01T20:00:00+00:00",
        )
    ]
    report = _analyze(cfg, [RunPair(r, None) for r in runs])
    ordered = next(s for s in report.samples if s.sample == "ordered")
    assert ordered.blocked["policy"] == 3  # the low run as candidate against each of the others
    assert ordered.blocked["any_drop"] >= ordered.blocked["threshold"] >= 3


def test_markdown_states_source_sizes_and_dependence(cfg: GateConfig) -> None:
    report = _analyze(cfg, _pairs(5))
    md = h2h.render_markdown(report)
    assert "bundle" in md and "test runs" in md
    assert "not independent" in md
    assert "20 ordered pairs" in md
    for label in h2h.GATE_LABELS.values():
        assert label in md
    fragment = h2h.render_fragment(report, report_link="runs/x.md")
    assert "runs/x.md" in fragment and "not independent" in fragment


# --- the command --------------------------------------------------------------------------------


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> Iterator[typer.Typer]:
    monkeypatch.setattr(h2h, "settings_factory", _settings)
    a = typer.Typer()
    h2h.register(a)

    @a.command("noop")
    def noop() -> None:  # a second command keeps the subcommand name in the CLI
        pass

    yield a


def _invoke(app: typer.Typer, *args: str) -> Any:
    return CliRunner().invoke(
        app, ["edge-test", "--draws", "10", "--resamples", "1000", "--sizes", "0.05", *args]
    )


def test_command_on_the_bundle_writes_reports(app: typer.Typer, tmp_path: Path) -> None:
    md, js, frag = tmp_path / "r.md", tmp_path / "r.json", tmp_path / "f.md"
    result = _invoke(
        app,
        "--source",
        "bundle",
        "--report-md",
        str(md),
        "--report-json",
        str(js),
        "--fragment",
        str(frag),
    )
    assert result.exit_code == 0, result.output
    data = json.loads(js.read_text())
    assert data["source"]["name"] == "bundle"
    assert data["version_id"].startswith("bb3de7a4")
    assert len(data["runs"]) == 5
    assert "20 ordered pairs" in md.read_text()
    assert frag.read_text().strip()


def test_command_falls_back_to_the_bundle(
    app: typer.Typer, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreachable(url: str, cfg: GateConfig, version: str | None) -> list[RunData]:
        raise OSError("connection refused")

    monkeypatch.setattr(h2h, "db_loader", unreachable)
    result = _invoke(app)
    assert result.exit_code == 0, result.output
    assert "database unreachable" in result.output


def test_command_db_only_fails_when_unreachable(
    app: typer.Typer, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreachable(url: str, cfg: GateConfig, version: str | None) -> list[RunData]:
        raise OSError("connection refused")

    monkeypatch.setattr(h2h, "db_loader", unreachable)
    result = _invoke(app, "--source", "db")
    assert result.exit_code == 2
