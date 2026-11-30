"""`agentgate aa-test`: the trial loop, the bound, the pair replay and the command."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agentgate import cli
from agentgate.config import ConfigError, GateConfig, load_config
from agentgate.gate.aa import AATrial, RunPair, pair_verdicts, run_trials, upper_bound
from agentgate.gate.data import SuiteResult, WorkerResult
from agentgate.gate.orchestrate import WorkerRequest
from agentgate.gate.policy import GateVerdict
from agentgate.gate.versions import Materialized
from agentgate.provenance import load_cases
from agentgate.reporters.json_report import GateReport, SideInfo
from agentgate.settings import GateSettings
from tests.unit.fakes import FakeAdapter, InMemoryGateStore, make_run_data, make_security_run_data

REPO = Path(__file__).resolve().parents[2]
VERSION = FakeAdapter().version


@pytest.fixture(scope="module")
def cfg() -> GateConfig:
    settings = GateSettings(
        _env_file=None, judge_model=None, judge_version=None, max_usd_per_gate_run=None
    )
    return load_config(REPO / "agentgate.yaml", settings=settings)


# --- the bound --------------------------------------------------------------------------------


def test_upper_bound_matches_known_values() -> None:
    assert upper_bound(0, 4) == pytest.approx(1 - 0.05 ** (1 / 4), abs=1e-6)  # 53%
    assert upper_bound(0, 10) == pytest.approx(0.2589, abs=1e-3)
    assert upper_bound(1, 10) == pytest.approx(0.3942, abs=1e-3)
    assert upper_bound(4, 4) == 1.0
    assert upper_bound(0, 0) == 1.0


# --- the loop ---------------------------------------------------------------------------------


def _report(
    verdict: str = "pass",
    *,
    base: str | None = "r0",
    cand: str | None = "r1",
    cost: float = 2.0,
    cached: bool = True,
    versions: tuple[str, str] = ("v", "v"),
) -> GateReport:
    return GateReport(
        decision_id="d",
        verdict=GateVerdict.model_validate(
            {"verdict": verdict, "metrics": [], "hard_rules": [], "flipped": [], "suggestions": []}
        ),
        baseline=SideInfo(version_id=versions[0], run_id=base, cached=cached),
        candidate=SideInfo(version_id=versions[1], run_id=cand, cost_usd=cost),
        stats={"seed": 1},  # type: ignore[arg-type]
        created_at="now",
    )


async def _loop(
    reports: list[GateReport], trials: int = 4, max_usd: float = 100.0
) -> tuple[list[AATrial], str | None]:
    queue = iter(reports)

    async def gate() -> GateReport:
        return next(queue)

    return await run_trials(gate, trials=trials, max_usd=max_usd, run_usd=2.0)


async def test_all_trials_run_and_blocks_are_kept() -> None:
    done, stopped = await _loop([_report(), _report("block"), _report("warn"), _report()])
    assert [t.verdict for t in done] == ["pass", "block", "warn", "pass"]
    assert [t.number for t in done] == [1, 2, 3, 4]
    assert stopped is None


async def test_the_cap_stops_before_a_trial_that_would_not_fit() -> None:
    done, stopped = await _loop([_report()] * 4, max_usd=5.0)
    assert len(done) == 2  # 2 + 2, and a third would reach 6
    assert stopped == "the $5.00 cap (spent $4.00)"


async def test_a_dearer_run_than_estimated_tightens_the_cap() -> None:
    done, _ = await _loop([_report(cost=4.0)] * 4, max_usd=9.0)
    assert len(done) == 2  # 4 + 4 = 8; one more at 4 would pass 9, though 2.0 was estimated


async def test_a_cold_baselines_double_cost_is_not_taken_as_the_price_of_a_trial() -> None:
    reports = [_report(cost=4.0, cached=False), _report(), _report(), _report()]
    done, stopped = await _loop(reports, max_usd=10.0)
    assert (len(done), stopped) == (4, None)


async def test_no_verdict_stops_the_test() -> None:
    done, stopped = await _loop([_report(), _report("no_verdict", cand=None), _report()])
    assert len(done) == 2
    assert stopped == "trial 2 gave no verdict"


async def test_different_versions_or_the_same_run_are_not_an_aa_trial() -> None:
    with pytest.raises(ConfigError, match="versions v1 and v2 differ"):
        await _loop([_report(versions=("v1", "v2"))])
    with pytest.raises(ConfigError, match="same run"):
        await _loop([_report(base="r1", cand="r1")])


# --- pairs ------------------------------------------------------------------------------------


def _pair(run_id: str, **kw: Any) -> RunPair:
    return RunPair(make_run_data(run_id, **kw), make_security_run_data(f"{run_id}-sec"))


def test_every_ordered_pair_is_gated(cfg: GateConfig) -> None:
    assert cfg.security_suite is not None
    suite = load_cases(cfg.security_suite)
    pairs = pair_verdicts([_pair("a"), _pair("b"), _pair("c")], cfg, suite)
    assert len(pairs) == 6
    assert {p.verdict for p in pairs} == {"pass"}


def test_a_worse_run_blocks_only_as_the_candidate(cfg: GateConfig) -> None:
    worse = _pair("worse", shift={"answer_correctness": -0.2})
    pairs = {p.candidate_run_id: p for p in pair_verdicts([_pair("a"), worse], cfg, [])}
    assert pairs["worse"].verdict == "block"
    assert any(r.startswith("answer_correctness") for r in pairs["worse"].reasons)
    assert pairs["a"].verdict == "pass"


def test_incomparable_runs_give_no_verdict(cfg: GateConfig) -> None:
    other = _pair("b", judge_fingerprint="other")
    assert {p.verdict for p in pair_verdicts([_pair("a"), other], cfg, [])} == {"no_verdict"}


# --- the command ------------------------------------------------------------------------------


class ChainWorker:
    """Plays the real cache: the baseline is the newest run once there is one."""

    def __init__(self, store: InMemoryGateStore) -> None:
        self.store = store
        self.requests: list[WorkerRequest] = []
        self.runs: list[str] = []
        self.shift: dict[int, dict[str, float]] = {}  # nth scored run -> metric shift

    async def __call__(self, req: WorkerRequest) -> WorkerResult:
        self.requests.append(req)
        if req.side == "baseline" and self.runs:
            latest = self.runs[-1]
            sec = SuiteResult(outcome="cached", run_id=f"{latest}-sec")
            return WorkerResult(outcome="cached", run_id=latest, version=VERSION, security=sec)
        number = len(self.runs)
        run_id = f"run-{number}"
        self.store.add(make_run_data(run_id, shift=self.shift.get(number)))
        self.store.add(make_security_run_data(f"{run_id}-sec"))
        self.runs.append(run_id)
        return WorkerResult(
            outcome="completed",
            run_id=run_id,
            version=VERSION,
            security=SuiteResult(outcome="completed", run_id=f"{run_id}-sec"),
            cost_usd=0.6,
            judge_cost_usd=1.4,
        )


@contextmanager
def fake_materialize(
    repo: Path, *, baseline: str, candidate: str, adapter: str
) -> Iterator[tuple[Materialized, Materialized]]:
    side = Materialized(label=baseline, root=REPO, git_sha="a" * 40, is_worktree=True)
    yield side, side


@pytest.fixture
def aa(monkeypatch: pytest.MonkeyPatch) -> ChainWorker:
    store = InMemoryGateStore()
    store.cost_history = {None: 0.01}
    worker = ChainWorker(store)

    @asynccontextmanager
    async def fake_store(database_url: str) -> AsyncIterator[InMemoryGateStore]:
        yield store

    monkeypatch.setattr(cli, "gate_store_factory", fake_store)
    monkeypatch.setattr(cli, "score_worker", worker)
    monkeypatch.setattr(cli, "materialize_refs", fake_materialize)
    monkeypatch.setattr(cli, "git_sha", lambda repo: "c" * 40)
    monkeypatch.setattr(cli, "settings_factory", lambda: GateSettings(_env_file=None))
    for var in ("JUDGE_MODEL", "JUDGE_VERSION", "MAX_USD_PER_GATE_RUN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(REPO)
    return worker


def _aa(*args: str, stdin: str = "") -> Any:
    argv = ["aa-test", "--version", "main", "--max-usd", "50", *args]
    return CliRunner().invoke(cli.app, argv, input=stdin, catch_exceptions=False)


def test_four_trials_need_five_runs(aa: ChainWorker, tmp_path: Path) -> None:
    js = tmp_path / "aa.json"
    result = _aa("--trials", "4", "--yes", "--report-json", str(js))
    assert result.exit_code == 0, result.output
    assert aa.runs == [f"run-{i}" for i in range(5)]
    assert "0 of 4 trials blocked (95% upper bound on the false-block rate: 53%)" in result.output
    assert "All 20 ordered pairs" in result.output
    report = json.loads(js.read_text(encoding="utf-8"))
    assert report["cost_usd"] == pytest.approx(10.0)
    assert [t["baseline_run_id"] for t in report["trials"]] == aa.runs[:4]
    # The candidate is never taken from the cache: that would compare a run with itself.
    assert [r.reuse_cached for r in aa.requests] == [True, False] * 4


def test_the_estimate_is_printed_and_nothing_runs_without_a_yes(aa: ChainWorker) -> None:
    result = _aa("--trials", "4", stdin="n\n")
    assert result.exit_code == 2
    # 50 x 3 + 25 x 3 = 225 case-runs at $0.01.
    assert "4 to 5 scored runs at about $2.25 each = $9.00 to $11.25" in result.output
    assert aa.requests == []
    assert _aa("--trials", "4", "--estimate-only").exit_code == 0
    assert aa.requests == []


def test_a_false_block_exits_1_and_names_the_metric(aa: ChainWorker) -> None:
    aa.shift = {2: {"answer_correctness": -0.2}}
    result = _aa("--trials", "3", "--yes")
    assert result.exit_code == 1
    assert "1 of 3 trials blocked" in result.output
    assert "Trial 2: answer_correctness" in result.output


def test_a_capped_test_is_incomplete(aa: ChainWorker) -> None:
    result = CliRunner().invoke(
        cli.app,
        ["aa-test", "--version", "main", "--trials", "4", "--max-usd", "7", "--yes"],
    )
    assert result.exit_code == 2
    assert "Stopped after 2 of 4 trials: the $7.00 cap" in result.output


def test_a_directory_is_refused(aa: ChainWorker) -> None:
    result = CliRunner().invoke(cli.app, ["aa-test", "--version", ".", "--max-usd", "1", "--yes"])
    assert result.exit_code == 2
    assert aa.requests == []
