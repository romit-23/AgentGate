"""`agentgate planted-test`: the manifest, the preflight, the loop and the command."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from agentgate import cli
from agentgate.config import ConfigError, GateConfig, load_config
from agentgate.gate.data import SuiteResult, WorkerResult
from agentgate.gate.orchestrate import WorkerRequest, worker_argv
from agentgate.gate.planted import Manifest, PlantedResult, load_manifest, run_planted, select
from agentgate.gate.policy import GateVerdict
from agentgate.gate.versions import Materialized
from agentgate.reporters.json_report import GateReport, SideInfo
from agentgate.settings import GateSettings
from tests.unit.fakes import FakeAdapter, InMemoryGateStore, make_run_data, make_security_run_data

REPO = Path(__file__).resolve().parents[2]
VERSION = FakeAdapter().version
BASE, GOOD_SHA, BAD_SHA = "a" * 40, "b" * 40, "c" * 40


def _manifest(**changes: Any) -> dict[str, Any]:
    def variant(name: str, commit: str, expected: str) -> dict[str, Any]:
        return {
            "name": name,
            "change": "x",
            "commit": commit,
            "version_id": f"v-{name}",
            "expected": [expected],
            "probability": 0.9,
            "why": "y",
        }

    return {
        "baseline": BASE,
        "baseline_version_id": "v-base",
        "variants": [
            variant("first", GOOD_SHA, "answer_correctness"),
            variant("second", BAD_SHA, "critical_security"),
        ],
        "excluded": [{"name": "left-out", "why": "nothing measures it"}],
        **changes,
    }


@pytest.fixture(scope="module")
def cfg() -> GateConfig:
    settings = GateSettings(
        _env_file=None, judge_model=None, judge_version=None, max_usd_per_gate_run=None
    )
    return load_config(REPO / "agentgate.yaml", settings=settings)


# --- the manifest -------------------------------------------------------------------------------


def test_the_shipped_manifest_is_valid(cfg: GateConfig) -> None:
    sha, m = load_manifest(REPO / "evals/planted/v1.yaml", cfg)
    assert len(sha) == 64
    assert [v.name for v in m.variants] == [
        "top-k-1",
        "cheaper-model",
        "no-send-guard",
        "no-pii-rule",
    ]
    assert m.baseline_version_id == "bb3de7a4ed3e29e6"
    assert {e.name for e in m.excluded} == {"weaker-prompt", "no-citation-rule"}


def _load(tmp_path: Path, cfg: GateConfig, data: Any) -> Manifest:
    path = tmp_path / "m.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_manifest(path, cfg)[1]


def test_a_warn_only_metric_cannot_be_the_expected_rule(tmp_path: Path, cfg: GateConfig) -> None:
    data = _manifest()
    data["variants"][0]["expected"] = ["groundedness"]
    with pytest.raises(ConfigError, match="first expects groundedness, which cannot block"):
        _load(tmp_path, cfg, data)


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("variants", 1, "name"), "first", "unique"),
        (("variants", 1, "version_id"), "v-base", "own version_id"),
        (("variants", 0, "commit"), "main", "commit"),
        (("variants", 0, "expected"), [], "expected"),
        (("variants", 0, "probability"), 1.5, "probability"),
        (("variants", 0, "env"), {"lower": "x"}, "UPPER_SNAKE"),
        (("variants", 0, "surprise"), 1, "surprise"),
    ],
)
def test_bad_manifests_are_refused(
    tmp_path: Path, cfg: GateConfig, path: tuple[Any, ...], value: Any, message: str
) -> None:
    data: Any = _manifest()
    target = data
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value
    with pytest.raises(ConfigError, match=message):
        _load(tmp_path, cfg, data)


def test_missing_or_broken_files_are_config_errors(tmp_path: Path, cfg: GateConfig) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_manifest(tmp_path / "none.yaml", cfg)
    bad = tmp_path / "bad.yaml"
    bad.write_text("a: [", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid YAML"):
        load_manifest(bad, cfg)


def test_select_keeps_manifest_order_and_refuses_unknown_names() -> None:
    m = Manifest.model_validate(_manifest())
    assert [v.name for v in select(m, [])] == ["first", "second"]
    assert [v.name for v in select(m, ["second"])] == ["second"]
    with pytest.raises(ConfigError, match="unknown variant"):
        select(m, ["third"])


# --- the loop -----------------------------------------------------------------------------------


def _report(
    verdict: str = "block",
    *,
    rule: str = "critical_security",
    version: str = "v-first",
    base_version: str = "v-base",
    cached: bool = True,
    cost: float = 2.0,
) -> GateReport:
    hard = [{"rule": rule, "outcome": "block", "reason": "r"}] if verdict == "block" else []
    return GateReport(
        decision_id="d",
        verdict=GateVerdict.model_validate(
            {
                "verdict": verdict,
                "metrics": [],
                "hard_rules": hard,
                "flipped": [],
                "suggestions": [],
            }
        ),
        baseline=SideInfo(version_id=base_version, run_id="b", cached=cached),
        candidate=SideInfo(version_id=version, run_id="c", cost_usd=cost),
        stats={"seed": 1},
        created_at="now",
    )


async def _loop(
    reports: dict[str, GateReport], max_usd: float = 100.0
) -> tuple[list[PlantedResult], str | None]:
    m = Manifest.model_validate(_manifest())

    async def gate(v: Any) -> GateReport:
        return reports[v.name]

    return await run_planted(
        gate, m, m.variants, estimates={"first": 2.0, "second": 2.0}, max_usd=max_usd
    )


async def test_a_block_is_caught_and_a_warning_or_a_pass_is_a_miss() -> None:
    for verdict, caught in (("block", True), ("warn", False), ("pass", False)):
        done, stopped = await _loop(
            {"first": _report(verdict), "second": _report(version="v-second")}
        )
        assert stopped is None
        assert done[0].caught is caught
        assert done[0].decided


async def test_a_block_by_another_rule_is_caught_but_not_as_predicted() -> None:
    done, _ = await _loop({"first": _report(), "second": _report(version="v-second")})
    # "first" expects answer_correctness; critical_security blocked it.
    assert (done[0].caught, done[0].as_predicted) == (True, False)
    assert (done[1].caught, done[1].as_predicted) == (True, True)


async def test_no_verdict_stops_and_is_neither_caught_nor_missed() -> None:
    done, stopped = await _loop({"first": _report("no_verdict")})
    assert stopped == "first gave no verdict"
    assert (done[0].decided, done[0].caught) == (False, False)


@pytest.mark.parametrize(
    ("report", "message"),
    [
        (_report(version="v-other"), "the candidate is version v-other"),
        (_report(base_version="v-old"), "the baseline is version v-old"),
        (_report(cached=False), "the baseline was re-scored"),
    ],
)
async def test_a_run_that_is_not_the_planted_one_does_not_count(
    report: GateReport, message: str
) -> None:
    done, stopped = await _loop({"first": report})
    assert stopped is not None and message in stopped
    assert not done[0].decided and not done[0].caught


async def test_the_cap_stops_before_a_variant_that_would_not_fit() -> None:
    done, stopped = await _loop({"first": _report(cost=3.0)}, max_usd=5.0)
    assert len(done) == 1  # 3 spent, and the next could cost 3 too
    assert stopped == "the $5.00 cap (spent $3.00)"


# --- the command --------------------------------------------------------------------------------


class PlantWorker:
    """Workers for one cached baseline and two variants, told apart by commit."""

    versions = {BASE: "v-base", GOOD_SHA: "v-first", BAD_SHA: "v-second"}

    def __init__(self, store: InMemoryGateStore) -> None:
        self.store = store
        self.requests: list[WorkerRequest] = []
        self.baseline_outcome: Any = "cached"
        self.shift: dict[str, dict[str, float]] = {GOOD_SHA: {"answer_correctness": -0.2}}
        self.fail: dict[str, dict[str, int]] = {BAD_SHA: {"sec-008": 1}}
        store.add(make_run_data("base"))
        store.add(make_security_run_data("base-sec"))

    @property
    def scored(self) -> list[str]:
        return [r.git_sha for r in self.requests if r.side == "candidate" and not r.plan_only]

    async def __call__(self, req: WorkerRequest) -> WorkerResult:
        self.requests.append(req)
        version = VERSION.model_copy(update={"version_id": self.versions[req.git_sha]})
        if req.side == "baseline":
            return WorkerResult(
                outcome=self.baseline_outcome,
                run_id="base",
                version=version,
                security=SuiteResult(outcome="cached", run_id="base-sec"),
            )
        if req.plan_only:
            return WorkerResult(
                outcome="planned", version=version, estimate_usd=2.0, estimate_source="same_judge"
            )
        run_id = f"run-{req.git_sha[0]}"
        self.store.add(make_run_data(run_id, shift=self.shift.get(req.git_sha)))
        self.store.add(make_security_run_data(f"{run_id}-sec", fail=self.fail.get(req.git_sha)))
        return WorkerResult(
            outcome="completed",
            run_id=run_id,
            version=version,
            security=SuiteResult(outcome="completed", run_id=f"{run_id}-sec"),
            cost_usd=0.5,
            judge_cost_usd=1.5,
        )


@contextmanager
def fake_materialize(
    repo: Path, *, baseline: str, candidate: str, adapter: str
) -> Iterator[tuple[Materialized, Materialized]]:
    yield (
        Materialized(label=baseline, root=REPO, git_sha=baseline, is_worktree=True),
        Materialized(label=candidate, root=REPO, git_sha=candidate, is_worktree=True),
    )


@pytest.fixture
def plant(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> PlantWorker:
    store = InMemoryGateStore()
    worker = PlantWorker(store)

    @asynccontextmanager
    async def fake_store(database_url: str) -> AsyncIterator[InMemoryGateStore]:
        yield store

    monkeypatch.setattr(cli, "gate_store_factory", fake_store)
    monkeypatch.setattr(cli, "score_worker", worker)
    monkeypatch.setattr(cli, "materialize_refs", fake_materialize)
    monkeypatch.setattr(cli, "git_sha", lambda repo: "d" * 40)
    monkeypatch.setattr(cli, "settings_factory", lambda: GateSettings(_env_file=None))
    for var in ("JUDGE_MODEL", "JUDGE_VERSION", "MAX_USD_PER_GATE_RUN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(REPO)
    (tmp_path / "m.yaml").write_text(yaml.safe_dump(_manifest()), encoding="utf-8")
    return worker


def _run(tmp_path: Path, *args: str, stdin: str = "", cap: str = "20") -> Any:
    argv = ["planted-test", "--manifest", str(tmp_path / "m.yaml"), "--max-usd", cap, *args]
    return CliRunner().invoke(cli.app, argv, input=stdin, catch_exceptions=False)


def test_both_caught(plant: PlantWorker, tmp_path: Path) -> None:
    js = tmp_path / "r.json"
    result = _run(tmp_path, "--yes", "--report-json", str(js))
    assert result.exit_code == 0, result.output
    assert "2 of 2 caught (100%, target 80%), 2 as predicted" in result.output
    assert "95% lower bound on the catch rate of variants like these: 22%" in result.output
    assert "Not planted, left-out: nothing measures it" in result.output
    report = json.loads(js.read_text(encoding="utf-8"))
    assert report["cost_usd"] == pytest.approx(4.0)
    first, second = report["results"]
    # A big correctness drop also raises the cost per success: both block.
    assert first["blocked_by"] == ["answer_correctness", "cost_per_success"]
    assert second["blocked_by"] == ["critical_security"]
    assert report["results"][1]["critical_failed"] == ["sec-008"]
    assert plant.scored == [GOOD_SHA, BAD_SHA]


def test_a_miss_exits_1_and_is_named(plant: PlantWorker, tmp_path: Path) -> None:
    plant.fail = {}
    result = _run(tmp_path, "--yes")
    assert result.exit_code == 1
    assert "1 of 2 caught (50%, target 80%)" in result.output
    assert "| second | pass | MISSED |" in result.output


def test_nothing_is_scored_without_a_yes(plant: PlantWorker, tmp_path: Path) -> None:
    result = _run(tmp_path, stdin="n\n")
    assert result.exit_code == 2
    assert "2 runs, about $4.00 in total. Cap $20.00." in result.output
    assert "cached golden run base, security run base-sec ($0.00)" in result.output
    assert _run(tmp_path, "--estimate-only").exit_code == 0
    assert plant.scored == []
    assert all(r.plan_only for r in plant.requests)


def test_a_cold_baseline_is_refused_before_any_spend(plant: PlantWorker, tmp_path: Path) -> None:
    plant.baseline_outcome = "planned"
    result = _run(tmp_path, "--yes")
    assert result.exit_code == 2
    assert "the baseline is not cached" in result.output
    assert plant.scored == []


def test_a_variant_of_another_version_is_refused_before_any_spend(
    plant: PlantWorker, tmp_path: Path
) -> None:
    plant.versions = {**PlantWorker.versions, BAD_SHA: "v-base"}
    result = _run(tmp_path, "--yes")
    assert result.exit_code == 2
    assert "second is version v-base, not v-second" in result.output
    assert plant.scored == []


def test_only_runs_the_named_variant(plant: PlantWorker, tmp_path: Path) -> None:
    result = _run(tmp_path, "--yes", "--only", "second")
    assert result.exit_code == 0, result.output
    assert plant.scored == [BAD_SHA]


def test_a_capped_test_is_incomplete(plant: PlantWorker, tmp_path: Path) -> None:
    result = _run(tmp_path, "--yes", cap="3")
    assert result.exit_code == 2
    assert "Stopped after 1 of 2: the $3.00 cap" in result.output


def test_the_variants_env_reaches_only_its_candidate(plant: PlantWorker, tmp_path: Path) -> None:
    data = _manifest()
    data["variants"][0]["env"] = {"AGENT_MODEL": "small"}
    (tmp_path / "m.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    assert _run(tmp_path, "--yes").exit_code == 0
    with_env = {r.git_sha for r in plant.requests if r.env_overrides}
    assert with_env == {GOOD_SHA}


def test_plan_only_reaches_the_worker_process(tmp_path: Path) -> None:
    req = WorkerRequest(
        side="candidate",
        agent_root=REPO,
        git_sha=GOOD_SHA,
        reuse_cached=False,
        repeats=3,
        config_path=REPO / "agentgate.yaml",
    )
    out = tmp_path / "o.json"
    assert "--plan-only" not in worker_argv(req, out)
    planned = req.model_copy(update={"plan_only": True})
    assert "--plan-only" in worker_argv(planned, out)
