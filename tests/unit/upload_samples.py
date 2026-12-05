"""A real gate decision and its runs, from the demo bundle (no database, no model calls), for
the upload tests on both sides (agentgate/upload.py, web/upload.py)."""

from __future__ import annotations

import asyncio
from functools import cache

from agentgate.demo import find, load_runs, run_scenarios
from agentgate.gate.data import RunData
from agentgate.reporters.json_report import GateReport


@cache
def demo_decision(name: str = "top-k-1") -> tuple[GateReport, tuple[RunData, ...]]:
    [scenario] = find([name])
    runs = load_runs()
    [(_, report)] = asyncio.run(run_scenarios([scenario], runs=runs))
    return report, tuple(runs[i] for i in scenario.run_ids())
