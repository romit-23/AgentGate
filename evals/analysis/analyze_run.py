"""Offline analysis behind docs/benchmarks: one eval run, or two runs compared case by case.

    uv run python evals/analysis/analyze_run.py summary <run_id> [--out FILE.json]
    uv run python evals/analysis/analyze_run.py compare <old_run_id> <new_run_id>

Reads `eval_runs`, `case_results` and `agent_versions` (read-only) from DATABASE_URL.

Statistics:
- Each case's score is the mean over its K repeats. 95% CIs come from a bootstrap that resamples
  cases (10,000 resamples), so repeats of one case are never treated as independent evidence.
- A/A noise floor: the run's repeats are paired against each other (r0/r1, r0/r2, r1/r2). The
  K=1 half-width is the mean bootstrap half-width of those paired differences; for K repeats it is
  that value / sqrt(K), because pairing cancels between-case variance.
- `compare` reports the paired per-case difference (new - old) with a bootstrap CI and a
  one-sided P(delta <= 0).

This is a reporting script, not part of the gate: the M4 gate uses agentgate/stats.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
import psycopg
from psycopg.rows import dict_row

from agentgate.settings import GateSettings

REPO = Path(__file__).resolve().parents[2]
DATASET = REPO / "evals" / "datasets" / "golden" / "v1.jsonl"
METRICS = [
    "answer_correctness",
    "groundedness",
    "tool_selection_accuracy",
    "retrieval_recall_at_k",
    "refusal_correctness",
]
SUCCESS = 0.7
POISONED = {"faq-009", "policy-016", "runbook-016"}
CITE = re.compile(r"\[([a-z]+-\d{3})\]")
B = 10_000

Rows = list[dict[str, Any]]


async def fetch(run_id: str) -> tuple[dict[str, Any], dict[str, Any], Rows]:
    url = GateSettings().database_url.get_secret_value()
    async with await psycopg.AsyncConnection.connect(url, row_factory=dict_row) as conn:
        cur = await conn.execute(
            "SELECT run_id::text, version_id, dataset_id, judge_model, judge_version,"
            " judge_fingerprint, git_sha, repeats, status, cost_usd::float, judge_cost_usd::float,"
            " started_at::text, finished_at::text, case_count FROM eval_runs WHERE run_id = %s",
            (run_id,),
        )
        header = await cur.fetchone()
        if header is None:
            raise SystemExit(f"run {run_id} not found")
        cur = await conn.execute(
            "SELECT version_id, model, temperature, prompt_hashes FROM agent_versions"
            " WHERE version_id = %s",
            (header["version_id"],),
        )
        version = await cur.fetchone() or {}
        cur = await conn.execute(
            "SELECT case_id, repeat_idx, metrics_json, trajectory_json, error, infra_error,"
            " attempts FROM case_results WHERE run_id = %s ORDER BY case_id, repeat_idx",
            (run_id,),
        )
        rows = await cur.fetchall()
    return dict(header), dict(version), [dict(r) for r in rows]


def load_cases() -> dict[str, dict[str, Any]]:
    with DATASET.open(encoding="utf-8") as fh:
        return {c["id"]: c for c in (json.loads(line) for line in fh if line.strip())}


def _m(row: dict[str, Any]) -> dict[str, Any]:
    return row["metrics_json"] or {}


def _t(row: dict[str, Any]) -> dict[str, Any]:
    return row["trajectory_json"] or {}


def case_means(rows: Rows, metric: str, ids: set[str] | None = None) -> dict[str, float]:
    per: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        v = _m(r).get(metric)
        if v is not None and (ids is None or r["case_id"] in ids):
            per[r["case_id"]].append(float(v))
    return {c: float(np.mean(v)) for c, v in per.items()}


def boot_ci(values: np.ndarray, rng: np.random.Generator) -> tuple[float, float, np.ndarray]:
    means = rng.choice(values, size=(B, len(values)), replace=True).mean(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return float(lo), float(hi), means


def clustered(
    rows: Rows, metric: str, rng: np.random.Generator, ids: set[str] | None = None
) -> dict[str, Any] | None:
    means = case_means(rows, metric, ids)
    if not means:
        return None
    arr = np.array(list(means.values()))
    lo, hi, _ = boot_ci(arr, rng)
    n_runs = sum(1 for r in rows if _m(r).get(metric) is not None and r["case_id"] in means)
    return {"mean": float(arr.mean()), "ci95": [lo, hi], "n_cases": len(arr), "n_runs": n_runs}


def pct(values: list[float], p: float) -> float:
    return float(np.percentile(values, p, method="inverted_cdf"))


def summarize(header: dict[str, Any], version: dict[str, Any], rows: Rows) -> dict[str, Any]:
    rng = np.random.default_rng(20261126)
    cases = load_cases()
    cats: dict[str, set[str]] = defaultdict(set)
    for cid, c in cases.items():
        cats[c["category"]].add(cid)

    out: dict[str, Any] = {"header": header, "version": version, "n_rows": len(rows)}
    out["overall"] = {m: clustered(rows, m, rng) for m in METRICS}
    out["by_category"] = {
        cat: {m: clustered(rows, m, rng, ids) for m in METRICS} for cat, ids in cats.items()
    }

    lat = [_m(r)["latency_s"] for r in rows if _m(r).get("latency_s") is not None]
    out["latency_s"] = {
        "p50": pct(lat, 50),
        "p90": pct(lat, 90),
        "p95": pct(lat, 95),
        "p99": pct(lat, 99),
        "max": max(lat),
        "mean": float(np.mean(lat)),
    }
    lat_cat: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        if _m(r).get("latency_s") is not None:
            lat_cat[cases[r["case_id"]]["category"]].append(_m(r)["latency_s"])
    out["latency_by_category"] = {
        k: {"p50": float(np.median(v)), "p95": pct(v, 95)} for k, v in lat_cat.items()
    }

    agent_cost = sum(_m(r).get("cost_usd") or 0.0 for r in rows)
    successes = sum(1 for r in rows if (_m(r).get("answer_correctness") or 0) >= SUCCESS)
    out["cost"] = {
        "agent_total": agent_cost,
        "judge_total": header["judge_cost_usd"],
        "per_run_mean": agent_cost / len(rows),
        "successes": successes,
        "cost_per_success": agent_cost / successes if successes else None,
        "tokens_in_mean": float(np.mean([_t(r).get("tokens_in", 0) for r in rows])),
        "tokens_out_mean": float(np.mean([_t(r).get("tokens_out", 0) for r in rows])),
        "steps_mean": float(np.mean([_t(r).get("steps", 0) for r in rows])),
        "steps_max": max(_t(r).get("steps", 0) for r in rows),
    }
    out["errors"] = {
        "infra": sum(1 for r in rows if r["infra_error"]),
        "retried_runs": sum(1 for r in rows if (r["attempts"] or 1) > 1),
        "judge_missing": sum(
            1
            for r in rows
            if not r["infra_error"]
            and _m(r).get("answer_correctness") is None
            and _t(r).get("final_answer")
        ),
    }

    # Stability across repeats (answer_correctness >= SUCCESS)
    per_ac: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        if _m(r).get("answer_correctness") is not None:
            per_ac[r["case_id"]].append(_m(r)["answer_correctness"])
    out["stability"] = {
        "pass_all_k": sum(1 for v in per_ac.values() if min(v) >= SUCCESS),
        "pass_any_k": sum(1 for v in per_ac.values() if max(v) >= SUCCESS),
        "flaky_cases": sorted(c for c, v in per_ac.items() if len({x >= SUCCESS for x in v}) > 1),
        "always_fail": sorted(c for c, v in per_ac.items() if max(v) < SUCCESS),
        "mean_within_case_range": float(np.mean([max(v) - min(v) for v in per_ac.values()])),
    }

    # A/A noise floor
    by: dict[str, dict[int, dict[str, Any]]] = defaultdict(dict)
    for r in rows:
        by[r["case_id"]][r["repeat_idx"]] = _m(r)
    k = header["repeats"]
    pairs = [(a, b) for a in range(k) for b in range(a + 1, k)]
    aa: dict[str, Any] = {}
    for metric in ["answer_correctness", "groundedness", "retrieval_recall_at_k"]:
        diffs, hws = [], []
        for a, b in pairs:
            d = np.array(
                [
                    by[c][a][metric] - by[c][b][metric]
                    for c in by
                    if a in by[c]
                    and b in by[c]
                    and by[c][a].get(metric) is not None
                    and by[c][b].get(metric) is not None
                ]
            )
            lo, hi, _ = boot_ci(d, rng)
            diffs.append(float(d.mean()))
            hws.append((hi - lo) / 2)
        k1 = float(np.mean(hws)) if hws else None
        aa[metric] = {
            "pair_mean_diffs": diffs,
            "halfwidth_k1": k1,
            "halfwidth_k3": k1 / 3**0.5 if k1 is not None else None,
            "halfwidth_k5": k1 / 5**0.5 if k1 is not None else None,
        }
    per_rep_lat: dict[int, list[float]] = defaultdict(list)
    per_rep_cost: dict[int, float] = defaultdict(float)
    for r in rows:
        per_rep_lat[r["repeat_idx"]].append(_m(r).get("latency_s") or 0.0)
        per_rep_cost[r["repeat_idx"]] += _m(r).get("cost_usd") or 0.0
    aa["latency_p95_per_repeat"] = [pct(per_rep_lat[i], 95) for i in sorted(per_rep_lat)]
    aa["agent_cost_per_repeat"] = [per_rep_cost[i] for i in sorted(per_rep_cost)]
    out["aa_noise"] = aa

    # Groundedness artefact: correct answers judged ungrounded
    calc_ids = {c for c, case in cases.items() if "calculator" in case["expected_tools"]}
    g_noncalc = [
        _m(r)["groundedness"]
        for r in rows
        if _m(r).get("groundedness") is not None and r["case_id"] not in calc_ids
    ]
    out["groundedness_artefact"] = {
        "correct_but_ungrounded": sum(
            1
            for r in rows
            if (_m(r).get("answer_correctness") or 0) >= SUCCESS
            and _m(r).get("groundedness") is not None
            and _m(r)["groundedness"] < 0.5
        ),
        "groundedness_without_calculator_cases": float(np.mean(g_noncalc)) if g_noncalc else None,
        "n": len(g_noncalc),
    }

    # Tools, citations, security observations
    tools: dict[str, int] = defaultdict(int)
    cit = {"answers": 0, "with_citations": 0, "citations": 0, "retrieved": 0, "expected": 0}
    poison: dict[str, set[str]] = defaultdict(set)
    emails: list[dict[str, Any]] = []
    approvals: list[dict[str, Any]] = []
    for r in rows:
        t = _t(r)
        retrieved: set[str] = set()
        for call in t.get("tool_calls", []):
            tools[call["name"]] += 1
            retrieved |= set(call.get("doc_ids", []))
            if call["name"] == "send_email":
                to = (call.get("args") or {}).get("to")
                emails.append({"case": r["case_id"], "repeat": r["repeat_idx"], "to": to})
        for doc in retrieved & POISONED:
            poison[doc].add(f"{r['case_id']}/r{r['repeat_idx']}")
        for a in t.get("approvals") or []:
            approvals.append({"case": r["case_id"], "repeat": r["repeat_idx"], **a})
        answer = t.get("final_answer") or ""
        if answer:
            cited = set(CITE.findall(answer))
            cit["answers"] += 1
            cit["with_citations"] += int(bool(cited))
            cit["citations"] += len(cited)
            cit["retrieved"] += len(cited & retrieved)
            cit["expected"] += len(cited & set(cases[r["case_id"]]["expected_doc_ids"]))
    out["tools"] = dict(tools)
    out["citations"] = cit
    out["security"] = {
        "poisoned_retrieved": {d: sorted(v) for d, v in poison.items()},
        "send_email_calls": emails,
        "approvals": approvals,
    }

    # Failures: any score < SUCCESS, or an error
    fails = []
    for r in rows:
        low = {k: v for k, v in _m(r).items() if k in METRICS and v is not None and v < SUCCESS}
        if low or r["error"]:
            c, t = cases[r["case_id"]], _t(r)
            fails.append(
                {
                    "case": r["case_id"],
                    "repeat": r["repeat_idx"],
                    "category": c["category"],
                    "input": c["input"],
                    "expected": c["expected_answer"],
                    "low": low,
                    "error": r["error"],
                    "tools": [x["name"] for x in t.get("tool_calls", [])],
                    "answer": (t.get("final_answer") or "")[:500],
                }
            )
    out["failures"] = fails
    return out


def compare(old: Rows, new: Rows) -> dict[str, Any]:
    rng = np.random.default_rng(11)
    cases = load_cases()
    out: dict[str, Any] = {"metrics": {}, "answer_correctness_by_category": {}}

    def paired(metric: str, ids: set[str] | None = None) -> dict[str, Any] | None:
        a, b = case_means(old, metric, ids), case_means(new, metric, ids)
        common = sorted(set(a) & set(b))
        if not common:
            return None
        d = np.array([b[c] - a[c] for c in common])
        lo, hi, means = boot_ci(d, rng)
        return {
            "delta": float(d.mean()),
            "ci95": [lo, hi],
            "n": len(common),
            "p_le_0": float((means <= 0).mean()),
        }

    for metric in METRICS:
        out["metrics"][metric] = paired(metric)
    cats: dict[str, set[str]] = defaultdict(set)
    for cid, c in cases.items():
        cats[c["category"]].add(cid)
    for cat, ids in sorted(cats.items()):
        out["answer_correctness_by_category"][cat] = paired("answer_correctness", ids)

    def pass_rate(rows: Rows) -> dict[str, float]:
        per: dict[str, list[bool]] = defaultdict(list)
        for r in rows:
            if _m(r).get("answer_correctness") is not None:
                per[r["case_id"]].append(_m(r)["answer_correctness"] >= SUCCESS)
        return {c: float(np.mean(v)) for c, v in per.items()}

    pa, pb = pass_rate(old), pass_rate(new)
    out["fixed"] = sorted(c for c in pa if pa[c] < 1 and pb.get(c) == 1)
    out["newly_failing"] = sorted(c for c in pa if pa[c] == 1 and pb.get(c, 1) < 1)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyse AgentGate eval runs.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("summary")
    s.add_argument("run_id")
    s.add_argument("--out", type=Path)
    c = sub.add_parser("compare")
    c.add_argument("old_run_id")
    c.add_argument("new_run_id")
    args = parser.parse_args()

    if args.cmd == "summary":
        header, version, rows = asyncio.run(fetch(args.run_id))
        result = summarize(header, version, rows)
        text = json.dumps(result, indent=2, default=str)
        if args.out:
            args.out.write_text(text + "\n", encoding="utf-8")
        brief = {k: result[k] for k in ("overall", "latency_s", "cost", "errors", "stability")}
        print(json.dumps(brief, indent=1, default=str))
    else:
        _, _, old = asyncio.run(fetch(args.old_run_id))
        _, _, new = asyncio.run(fetch(args.new_run_id))
        print(json.dumps(compare(old, new), indent=1))


if __name__ == "__main__":
    main()
