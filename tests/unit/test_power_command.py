"""`agentgate power`: wiring, variance sources (demo bundle, read-only database) and output."""

from __future__ import annotations

import re

import pytest
import typer
from typer.testing import CliRunner

from agentgate.config import ConfigError
from agentgate.demo import load_runs
from agentgate.gate.data import CaseRow, RunData, StoredRun
from agentgate.stats import power_command as pc

RUNNER = CliRunner()
FAST = ["--draws", "200", "--resamples", "1000"]


def _app() -> typer.Typer:
    app = typer.Typer()
    pc.register(app)

    @app.command("noop")
    def noop() -> None:  # a second command, so typer keeps the `power` sub-command name
        pass

    return app


def _invoke(*args: str) -> tuple[int, str]:
    result = RUNNER.invoke(_app(), ["power", *args], env={"DATABASE_URL": ""})
    return result.exit_code, result.output


def _run(run_id: str, version: str, scores: dict[str, list[float | None]], **kw: object) -> RunData:
    rows = [
        CaseRow(
            case_id=case,
            repeat_idx=i,
            metrics={"answer_correctness": v, "retrieval_recall_at_k": v},
            infra_error=False,
        )
        for case, values in scores.items()
        for i, v in enumerate(values)
    ]
    head = StoredRun(
        run_id=run_id,
        version_id=version,
        model="fake/model",
        dataset_id=str(kw.get("dataset", "ds")),
        judge_fingerprint="fp",
        git_sha="sha",
        repeats=3,
        status="completed",
    )
    return RunData(run=head, rows=rows)


def test_pools_merge_repeats_across_runs_and_skip_unmeasured() -> None:
    a = _run("a", "v", {"c1": [1.0, 0.0, None], "c2": [1.0, 1.0, 1.0]})
    b = _run("b", "v", {"c1": [1.0, 1.0, 1.0], "c3": [None, None, None]})
    b.rows.append(
        CaseRow(case_id="c2", repeat_idx=3, metrics={"answer_correctness": 0.0}, infra_error=True)
    )
    pools = pc.pools_from_runs([a, b], "answer_correctness")
    assert list(pools) == ["c1", "c2"]
    assert pools["c1"].tolist() == [1.0, 0.0, 1.0, 1.0, 1.0]
    assert pools["c2"].tolist() == [1.0, 1.0, 1.0]


def test_runs_must_share_a_dataset_and_a_version() -> None:
    a = _run("a", "v", {"c": [1.0]})
    with pytest.raises(ConfigError, match="dataset"):
        pc.check_runs([a, _run("b", "v", {"c": [1.0]}, dataset="other")])
    with pytest.raises(ConfigError, match="version"):
        pc.check_runs([a, _run("b", "w", {"c": [1.0]})])


def test_the_default_bundle_runs_are_the_largest_same_version_group() -> None:
    chosen = pc.default_bundle_runs(load_runs())
    assert len(chosen) == 5
    assert {r.run.version_id[:8] for r in chosen} == {"bb3de7a4"}
    assert len({r.run.dataset_id for r in chosen}) == 1
    assert all(r.run.repeats == 3 and len(r.rows) == 150 for r in chosen)


def test_power_on_the_demo_bundle() -> None:
    code, out = _invoke("--effect", "0.1", *FAST)
    assert code == 0, out
    assert "answer_correctness" in out
    assert "demo bundle" in out and "5 runs" in out
    assert "50 cases x 3 repeats" in out
    assert "200 draws x 1000 resamples" in out
    assert re.search(r"Power at a true drop of 0\.10: \d+%", out)
    assert re.search(r"Smallest drop blocked with 80% power: 0\.\d{3}", out)
    assert "normal approximation" in out
    assert "Limits" in out and "one agent" in out


def test_power_rises_with_cases_in_the_output() -> None:
    def power(cases: str) -> int:
        _, out = _invoke("--effect", "0.07", "--cases", cases, *FAST)
        m = re.search(r"Power at a true drop of 0\.07: (\d+)%", out)
        assert m, out
        return int(m.group(1))

    assert power("15") < power("50") < power("200")


def test_other_metrics_and_thresholds() -> None:
    code, out = _invoke(
        "--effect", "0.1", "--metric", "retrieval_recall_at_5", "--threshold", "0.08", *FAST
    )
    assert code == 0, out
    assert "retrieval_recall_at_5" in out and "0.08" in out


def test_warn_only_metrics_say_they_never_block() -> None:
    code, out = _invoke("--effect", "0.1", "--metric", "groundedness", *FAST)
    assert code == 0, out
    assert "warn-only" in out


@pytest.mark.parametrize("metric", ["latency_p95", "security_pass_rate", "nope"])
def test_unsupported_metrics(metric: str) -> None:
    code, out = _invoke("--effect", "0.1", "--metric", metric, *FAST)
    assert code == 2
    assert "0-1 metric" in out


def test_too_few_cases_never_block() -> None:
    code, out = _invoke("--effect", "0.2", "--cases", "5", *FAST)
    assert code == 0, out
    assert "Power at a true drop of 0.20: 0%" in out
    assert "min_paired_cases" in out


def test_named_bundle_runs_without_a_database() -> None:
    code, out = _invoke("--effect", "0.1", "--run", "ce5e2bd2-53e0-49bd-9704-67ec64c16b1e", *FAST)
    assert code == 0, out
    assert "1 run" in out


def test_unknown_bundle_run() -> None:
    code, out = _invoke("--effect", "0.1", "--run", "00000000-0000-0000-0000-000000000000")
    assert code == 2 and "not in the demo bundle" in out


def test_database_runs_are_read_through_the_loader(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}
    runs = [_run(f"r{i}", "v", {f"c{j}": [1.0, 0.0, 1.0] for j in range(30)}) for i in range(2)]

    async def fake_loader(url: str, ids: list[str]) -> list[RunData]:
        seen["url"], seen["ids"] = url, ids
        return runs

    monkeypatch.setattr(pc, "db_runs_loader", fake_loader)
    result = RUNNER.invoke(
        _app(),
        ["power", "--effect", "0.1", "--run", "r0", "--run", "r1", *FAST],
        env={"DATABASE_URL": "postgresql://u@h/db"},
    )
    assert result.exit_code == 0, result.output
    assert seen == {"url": "postgresql://u@h/db", "ids": ["r0", "r1"]}
    assert "database" in result.output and "2 runs" in result.output
    assert "30 cases x 3 repeats" in result.output
    assert "postgresql://" not in result.output  # never print the URL


def test_bad_effect_is_rejected() -> None:
    code, _ = _invoke("--effect", "-0.1")
    assert code == 2
