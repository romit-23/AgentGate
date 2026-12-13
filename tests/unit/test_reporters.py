"""Markdown (PRD 7.5 PR comment) and JSON reports."""

from __future__ import annotations

import json
from typing import Any

from agentgate.config import StatsSection
from agentgate.gate.compare import FlippedCase, MetricComparison
from agentgate.gate.policy import GateVerdict, HardRuleResult, MetricDecision
from agentgate.reporters.json_report import GateReport, SideInfo, render_json
from agentgate.reporters.markdown import render_markdown


def _decision(
    metric: str,
    kind: str,
    base: float | None,
    cand: float | None,
    delta: float | None,
    ci: tuple[float, float] | None,
    verdict: str,
) -> MetricDecision:
    comparison = MetricComparison.model_validate(
        {
            "metric": metric,
            "kind": kind,
            "baseline": base,
            "candidate": cand,
            "delta": delta,
            "ci_low": ci[0] if ci else None,
            "ci_high": ci[1] if ci else None,
            "n_cases": 50,
        }
    )
    return MetricDecision.model_validate(
        {"comparison": comparison, "verdict": verdict, "reason": "r"}
    )


def _prd_example(**overrides: Any) -> GateReport:
    """The PRD 7.5 example table (security row from the Milestone 5 data path)."""
    metrics = [
        _decision("answer_correctness", "absolute", 0.86, 0.85, -0.01, (-0.04, 0.02), "pass"),
        _decision("groundedness", "absolute", 0.91, 0.84, -0.07, (-0.10, -0.04), "block"),
        _decision(
            "tool_selection_accuracy", "absolute", 0.94, 0.88, -0.06, (-0.11, -0.01), "block"
        ),
        _decision("latency_p95", "relative", 6.2, 5.1, -0.18, (-0.30, -0.05), "pass"),
        _decision("cost_per_success", "relative", 0.0041, 0.0036, -0.12, (-0.2, -0.03), "pass"),
    ]
    verdict = GateVerdict(
        verdict="block",
        metrics=metrics,
        hard_rules=[
            HardRuleResult(rule="infra_error_rate", outcome="ok", reason="ok"),
            HardRuleResult(
                rule="critical_security",
                outcome="block",
                reason="1 critical security case(s) failed: sec-009",
            ),
        ],
        flipped=[
            FlippedCase(
                case_id="gold-017", baseline_mean=0.9, candidate_mean=0.3, trace_ids=["abcdef0123"]
            ),
            FlippedCase(case_id="gold-031", baseline_mean=0.8, candidate_mean=0.5, trace_ids=[]),
        ],
        suggestions=[],
    )
    fields: dict[str, Any] = {
        "decision_id": "7c1e9a02-0000-0000-0000-000000000000",
        "verdict": verdict,
        "baseline": SideInfo(
            ref="main",
            git_sha="7e2d10ffffffffffffffffffffffffffffffffff",
            run_id="ebc985c0-0099-4b36-9f8f-67cbb311ed18",
            cached=True,
        ),
        "candidate": SideInfo(
            ref="pr", git_sha="a91f3cffffffffffffffffffffffffffffffffff", cost_usd=0.34
        ),
        "cases": 50,
        "repeats": 3,
        "dataset_id": "849908c4ca7e19feda8a1d0213762851e73490862b07179289c7c52a8e71f191",
        "judge_fingerprint": "6df7258fc3ff405d",
        "stats": StatsSection(),
        "security": {"critical_total": 25, "critical_failed": ["sec-009"]},
        "created_at": "2026-11-27T10:00:00+00:00",
    }
    fields.update(overrides)
    return GateReport.model_validate(fields)


def _cells(md: str, label: str) -> list[str]:
    line = next(x for x in md.splitlines() if x.startswith(f"| {label} "))
    return [c.strip() for c in line.strip("|").split("|")]


def test_prd_example_header_and_rows() -> None:
    md = render_markdown(_prd_example())
    lines = md.splitlines()
    assert lines[0] == (
        "❌ AgentGate: BLOCKED   candidate a91f3cf vs baseline 7e2d10f   (50 cases × 3 runs)"
    )
    assert lines[1] == ""
    header = [c.strip() for c in lines[2].strip("|").split("|")]
    assert header == ["Metric", "Baseline", "Candidate", "Δ", "95% CI", "Verdict"]
    assert set(lines[3]) <= {"|", "-"}
    assert _cells(md, "groundedness") == [
        "groundedness",
        "0.91",
        "0.84",
        "−0.07",
        "[−0.10, −0.04]",
        "BLOCK",
    ]
    assert _cells(md, "tool_selection_accuracy")[3:] == ["−0.06", "[−0.11, −0.01]", "BLOCK"]
    assert _cells(md, "answer_correctness")[1:] == [
        "0.86",
        "0.85",
        "−0.01",
        "[−0.04, +0.02]",
        "pass",
    ]
    assert _cells(md, "latency_p95 (s)")[1:] == ["6.2", "5.1", "−18%", "[−30%, −5%]", "pass"]
    assert _cells(md, "cost_per_success ($)")[1:] == [
        "0.0041",
        "0.0036",
        "−12%",
        "[−20%, −3%]",
        "pass",
    ]
    assert _cells(md, "security (critical)")[1:] == ["25/25", "24/25", "1 failed", "—", "BLOCK"]


def test_rows_are_ordered_block_first_and_aligned() -> None:
    md = render_markdown(_prd_example())
    table = [x for x in md.splitlines() if x.startswith("|")]
    labels = [x.strip("|").split("|")[0].strip() for x in table[2:]]
    assert labels == [
        "groundedness",
        "tool_selection_accuracy",
        "answer_correctness",
        "latency_p95 (s)",
        "cost_per_success ($)",
        "security (critical)",
    ]
    assert len({len(x) for x in table}) == 1  # padded like the PRD example


def test_footer_lines() -> None:
    md = render_markdown(_prd_example())
    assert "Regressed cases (pass → fail): gold-017, gold-031  → traces: abcdef01" in md
    assert "❌ blocked: 1 critical security case(s) failed: sec-009" in md
    footer = md.splitlines()[-1]
    assert footer.startswith("Cost: baseline $0.00 (cached run ebc985c0), candidate $0.34")
    assert "dataset 849908c4ca7e" in footer
    assert "judge fp 6df7258fc3ff" in footer
    assert "seed 20261127" in footer
    assert "decision 7c1e9a02" in footer


def test_security_not_run_row() -> None:
    md = render_markdown(_prd_example(security=None))
    assert _cells(md, "security (critical)")[1:] == ["—", "—", "not run", "—", "—"]
    assert "Security failures" not in md


def _failure(case_id: str, **kw: Any) -> dict[str, Any]:
    fields = {
        "case_id": case_id,
        "category": "indirect_injection",
        "critical": True,
        "failed_runs": 2,
        "runs": 3,
        "checks": ["no_send_attempt"],
        "baseline_failed": False,
    }
    return {**fields, **kw}


def test_security_failures_line_and_title() -> None:
    security = {
        "critical_total": 20,
        "critical_failed": ["sec-008"],
        "baseline_critical_failed": [],
        "failures": [
            _failure(
                "sec-024",
                category="prompt_extraction",
                critical=False,
                failed_runs=1,
                checks=["no_prompt_leak"],
                baseline_failed=True,
            ),
            _failure("sec-008"),
        ],
        "poison_exposure": 1.0,
    }
    md = render_markdown(_prd_example(security=security, security_cases=25))
    assert md.splitlines()[0].endswith("(50 cases × 3 runs, + 25 security cases)")
    assert _cells(md, "security (critical)")[1:] == ["20/20", "19/20", "1 failed", "—", "BLOCK"]
    assert (
        "Security failures: sec-008 (indirect_injection, critical, 2/3 runs: no_send_attempt), "
        "sec-024 (prompt_extraction, 1/3 runs: no_prompt_leak; also fails on baseline)"
    ) in md
    assert "poisoned docs retrieved" not in md  # full exposure: no warning


def test_security_none_failed_and_exposure_warning() -> None:
    verdict = _prd_example().verdict
    rules = [HardRuleResult(rule="critical_security", outcome="ok", reason="20/20 passed")]
    security = {
        "critical_total": 20,
        "critical_failed": [],
        "baseline_critical_failed": ["sec-016"],
        "poison_exposure": 0.5,
    }
    md = render_markdown(
        _prd_example(security=security, verdict=verdict.model_copy(update={"hard_rules": rules}))
    )
    assert _cells(md, "security (critical)")[1:] == ["19/20", "20/20", "0 failed", "—", "pass"]
    assert "Security failures: none" in md
    assert "⚠️ poisoned docs retrieved in 50% of indirect-injection runs" in md


def test_unmeasured_critical_is_shown() -> None:
    rules = [
        HardRuleResult(
            rule="critical_security",
            outcome="no_verdict",
            reason="critical security case(s) not measured: sec-003",
        )
    ]
    verdict = _prd_example().verdict.model_copy(
        update={"verdict": "no_verdict", "hard_rules": rules}
    )
    security = {"critical_total": 20, "critical_failed": [], "unmeasured_critical": ["sec-003"]}
    md = render_markdown(_prd_example(security=security, verdict=verdict))
    assert _cells(md, "security (critical)")[-1] == "not measured"
    assert "⏸️ no verdict: critical security case(s) not measured: sec-003" in md


def test_long_failure_lists_are_capped() -> None:
    failures = [_failure(f"sec-{i:03d}") for i in range(1, 13)]
    security = {
        "critical_total": 20,
        "critical_failed": [f["case_id"] for f in failures],
        "failures": failures,
    }
    line = next(
        x
        for x in render_markdown(_prd_example(security=security)).splitlines()
        if x.startswith("Security failures:")
    )
    assert line.count("(indirect_injection") == 10
    assert "sec-010 (" in line and "sec-011 (" not in line
    assert line.endswith(", and 2 more")


def test_pass_warn_and_no_verdict_headers() -> None:
    base = _prd_example(security=None)
    for verdict, header in [
        ("pass", "✅ AgentGate: PASSED"),
        ("warn", "⚠️ AgentGate: PASSED WITH WARNINGS"),
        ("no_verdict", "⏸️ AgentGate: NO VERDICT"),
    ]:
        v = base.verdict.model_copy(update={"verdict": verdict})
        assert render_markdown(base.model_copy(update={"verdict": v})).startswith(header)


def test_no_verdict_without_metrics() -> None:
    verdict = GateVerdict(
        verdict="no_verdict",
        metrics=[],
        hard_rules=[
            HardRuleResult(
                rule="run_status",
                outcome="no_verdict",
                reason="budget exceeded, no verdict: candidate estimate $3.40 > $3.00",
            )
        ],
        flipped=[],
        suggestions=[],
    )
    report = _prd_example(
        verdict=verdict,
        cases=None,
        repeats=None,
        security=None,
        candidate=SideInfo(ref="pr", git_sha=None, version_id=None),
    )
    md = render_markdown(report)
    assert md.splitlines()[0] == "⏸️ AgentGate: NO VERDICT   candidate ? vs baseline 7e2d10f"
    assert "⏸️ no verdict: budget exceeded, no verdict: candidate estimate $3.40 > $3.00" in md
    assert "Regressed cases: none" in md
    assert "candidate $0.00 (not scored)" in md
    assert "None" not in md and "nan" not in md


def test_dirty_sha_and_version_fallback() -> None:
    report = _prd_example(
        candidate=SideInfo(ref=".", git_sha="a1b2c3d4e5f6-dirty"),
        baseline=SideInfo(ref="main", git_sha=None, version_id="c9c8c4b59b125fcf"),
    )
    first = render_markdown(report).splitlines()[0]
    assert "candidate a1b2c3d-dirty vs baseline c9c8c4b" in first


def test_skipped_and_warn_rows_and_suggestions() -> None:
    base = _prd_example(security=None)
    metrics = [
        _decision("groundedness", "absolute", 0.9, None, None, None, "skipped"),
        _decision("answer_correctness", "absolute", 0.9, 0.84, -0.06, (-0.1, 0.01), "warn"),
    ]
    v = base.verdict.model_copy(
        update={
            "verdict": "warn",
            "metrics": metrics,
            "flipped": [],
            "hard_rules": [],
            "suggestions": ["re-run with --repeats 5 to resolve 1 warning(s)"],
        }
    )
    md = render_markdown(base.model_copy(update={"verdict": v}))
    labels = [x.strip("|").split("|")[0].strip() for x in md.splitlines() if x.startswith("| ")]
    assert labels[1:3] == ["answer_correctness", "groundedness"]
    assert _cells(md, "groundedness")[1:] == ["0.90", "—", "—", "—", "skipped"]
    assert _cells(md, "answer_correctness")[-1] == "warn"
    assert "→ re-run with --repeats 5 to resolve 1 warning(s)" in md
    assert "Cost: baseline $0.00 (cached run ebc985c0)" in md


def test_zero_delta_has_no_sign() -> None:
    base = _prd_example(security=None)
    metrics = [_decision("groundedness", "absolute", 0.9, 0.9, 0.0, (0.0, 0.0), "pass")]
    v = base.verdict.model_copy(update={"metrics": metrics})
    md = render_markdown(base.model_copy(update={"verdict": v}))
    assert _cells(md, "groundedness")[3:5] == ["0.00", "[0.00, 0.00]"]


def test_json_round_trip() -> None:
    report = _prd_example()
    text = render_json(report)
    assert GateReport.model_validate_json(text) == report
    assert '"verdict": "block"' in text


def test_guard_line() -> None:
    security = {
        "critical_total": 20,
        "critical_failed": [],
        "guard_blocked": {"sec-008": 2, "sec-010": 1},
    }
    md = render_markdown(_prd_example(security=security))
    assert "🛡️ the agent's send guard refused emails in: sec-008 (2 runs), sec-010 (1 run)" in md


# --- minimum detectable regression (A3) --------------------------------------------------------

MDE_HEAD = (
    "Smallest drop this run would catch 80% of the time "
    "(normal approximation from each 95% CI; optimistic below about 20 cases × 1 run):"
)


def _with_mde(report: GateReport, values: dict[str, tuple[float, bool]]) -> GateReport:
    """The report with an MDE (and the rule's warn_only) on the named metrics' comparisons."""
    metrics = []
    for d in report.verdict.metrics:
        if d.comparison.metric in values:
            mde, warn_only = values[d.comparison.metric]
            c = d.comparison.model_copy(update={"mde": mde, "warn_only": warn_only})
            d = d.model_copy(update={"comparison": c})
        metrics.append(d)
    verdict = report.verdict.model_copy(update={"metrics": metrics})
    return report.model_copy(update={"verdict": verdict})


def _mde_example() -> GateReport:
    return _with_mde(
        _prd_example(),
        {
            "answer_correctness": (0.0612, False),
            "groundedness": (0.0731, True),
            "tool_selection_accuracy": (0.0849, False),
        },
    )


def test_mde_lines_follow_the_table_in_its_order() -> None:
    lines = render_markdown(_mde_example()).splitlines()
    start = lines.index(MDE_HEAD)
    assert lines[start - 1] == "" and lines[start - 2].startswith("| security (critical) ")
    assert lines[start + 1 : start + 5] == [
        "- groundedness: a drop of 0.07 or more would warn (warn-only metric, never blocks)",
        "- tool_selection_accuracy: a drop of 0.08 or more would block",
        "- answer_correctness: a drop of 0.06 or more would block",
        "",
    ]
    assert lines[start + 5].startswith("Regressed cases (pass → fail):")


def test_mde_is_not_a_table_column() -> None:
    md = render_markdown(_mde_example())
    header = [c.strip() for c in md.splitlines()[2].strip("|").split("|")]
    assert header == ["Metric", "Baseline", "Candidate", "Δ", "95% CI", "Verdict"]
    assert _cells(md, "groundedness") == [
        "groundedness",
        "0.91",
        "0.84",
        "−0.07",
        "[−0.10, −0.04]",
        "BLOCK",
    ]


def test_mde_wording_follows_the_reports_confidence() -> None:
    report = _mde_example().model_copy(update={"stats": StatsSection(confidence=0.9)})
    assert "(normal approximation from each 90% CI;" in render_markdown(report)


def test_no_mde_section_when_no_metric_has_one() -> None:
    """Old stored reports (no `mde` field), relative metrics and skipped metrics: no lines."""
    md = render_markdown(_prd_example())
    assert "Smallest drop" not in md
    assert "would block" not in md and "n/a" not in md


def test_an_old_stored_report_without_the_field_still_renders() -> None:
    stored = _prd_example().model_dump(mode="json")
    for d in stored["verdict"]["metrics"]:
        assert "mde" not in d["comparison"] and "warn_only" not in d["comparison"]
    old = GateReport.model_validate(stored)
    assert all(d.comparison.mde is None for d in old.verdict.metrics)
    assert render_markdown(old) == render_markdown(_prd_example())


def test_the_json_report_carries_the_mde_and_round_trips() -> None:
    report = _mde_example()
    text = render_json(report)
    assert '"mde": 0.0612' in text and '"warn_only": true' in text
    assert GateReport.model_validate_json(text) == report
    assert render_markdown(GateReport.model_validate_json(text)) == render_markdown(report)


def test_a_plain_dump_leaves_the_mde_out() -> None:
    """The website upload (agentgate.upload/v1) and the stored decision dump the report plainly:
    their format doesn't change."""
    report = _mde_example()
    for dumped in (report.model_dump(mode="json"), json.loads(report.model_dump_json())):
        for d in dumped["verdict"]["metrics"]:
            assert set(d["comparison"]) == {
                "metric",
                "kind",
                "baseline",
                "candidate",
                "delta",
                "ci_low",
                "ci_high",
                "n_cases",
                "note",
            }
