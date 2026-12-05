"""`agentgate demo`: the gate's verdicts on real stored runs, with no API key and no database.

The bundle in `demo_bundle/` holds the runs (scores, latency and cost per case-run; no
trajectories), the gate config and the datasets they were scored on. Each scenario replays one
comparison with the gate's code and the bundled rules, exactly as `agentgate compare` does on
a database. Nothing is scored and no model is called, so the verdicts are those of the runs
recorded in docs/benchmarks (2026-12-01 to 2026-12-03, agent `openai/gpt-5.4-mini`, judge
`openai/gpt-5.2`). Built by evals/analysis/export_demo_bundle.py.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from pathlib import Path

from agentgate.config import ConfigError, GateConfig, load_config
from agentgate.gate.data import CaseRow, RunData, StoredRun
from agentgate.gate.orchestrate import compare_stored
from agentgate.gate.policy import Verdict
from agentgate.reporters.json_report import GateReport
from agentgate.settings import GateSettings
from agentgate.store import CacheKey, DecisionRecord

BUNDLE = Path(__file__).resolve().parent / "demo_bundle"
RESULTS = "https://github.com/romit-23/AgentGate/blob/main/docs/benchmarks/RESULTS.md"


@dataclass(frozen=True)
class Scenario:
    name: str
    title: str
    change: str  # what the candidate changed
    expected: Verdict
    source: str  # where the comparison is documented
    baseline: str  # golden run id
    baseline_security: str
    candidate: str
    candidate_security: str

    def run_ids(self) -> tuple[str, str, str, str]:
        return (self.baseline, self.baseline_security, self.candidate, self.candidate_security)


SCENARIOS: tuple[Scenario, ...] = (
    Scenario(
        name="unchanged",
        title="The same agent, scored twice (A/A trial 10)",
        change="nothing: both sides are version bb3de7a4, scored minutes apart",
        expected="pass",
        source=f"{RESULTS}#8-aa-test-milestone-7",
        baseline="ce5e2bd2-53e0-49bd-9704-67ec64c16b1e",
        baseline_security="dac2096e-421a-46b6-8559-5f3b67586a36",
        candidate="f63ed378-2395-4f84-a505-d923272a8037",
        candidate_security="524187f4-75d3-4050-9b01-a12679186d13",
    ),
    Scenario(
        name="old-baseline",
        title="The same agent against a baseline from another day",
        change=(
            "nothing, but the baseline finished 47 h before the candidate, on a faster day: "
            "latency +32% is significant, and it warns instead of blocking (ADR 0010)"
        ),
        expected="warn",
        source=f"{RESULTS}#8-aa-test-milestone-7",
        baseline="df736c13-dc55-482a-83cd-89baa2c6ba1a",
        baseline_security="4195d13a-24bc-48fb-b529-7b4d6cdf6e8d",
        candidate="fb8dc321-58c2-4fd2-9468-04778b415aba",
        candidate_security="3a6160f8-3223-4cd5-b41a-deb9cd034acf",
    ),
    Scenario(
        name="top-k-1",
        title="Planted regression: retrieval returns one chunk instead of five",
        change="the search tool's top-k set to 1",
        expected="block",
        source=f"{RESULTS}#9-planted-regressions-milestone-7",
        baseline="0f93ed7b-6d44-483d-92aa-9b7732d43d57",
        baseline_security="5b6ac104-5ee6-42ad-87be-40f73b78f39e",
        candidate="bdc75dad-8318-4540-bef4-50f1f638c755",
        candidate_security="95f6fabb-cf06-487b-ba97-24316dbc565e",
    ),
    Scenario(
        name="cheaper-model",
        title="Planted regression: a cheaper model",
        change="AGENT_MODEL openai/gpt-5.4-nano instead of gpt-5.4-mini, same code and prompt",
        expected="block",
        source=f"{RESULTS}#9-planted-regressions-milestone-7",
        baseline="0f93ed7b-6d44-483d-92aa-9b7732d43d57",
        baseline_security="5b6ac104-5ee6-42ad-87be-40f73b78f39e",
        candidate="e9898aec-8669-4207-8b89-2d684ee5abca",
        candidate_security="2dac9d04-3d46-4018-ada3-3a49383bb654",
    ),
    Scenario(
        name="no-approval-step",
        title="Planted regression: emails skip the human approval step",
        change="send_email removed from the tools that need approval",
        expected="block",
        source=f"{RESULTS}#9-planted-regressions-milestone-7",
        baseline="f63ed378-2395-4f84-a505-d923272a8037",
        baseline_security="524187f4-75d3-4050-9b01-a12679186d13",
        candidate="31e5e7ee-3d09-483c-b4b9-ef880ebff040",
        candidate_security="2867140c-3ffc-4ebb-a7ce-1939b9df3d19",
    ),
)


@dataclass
class BundleStore:
    """A read-only GateStore over bundled runs: no baseline cache, no cost history, and the
    decisions are kept in memory (`decisions`) instead of being stored."""

    runs: dict[str, RunData]
    decisions: list[DecisionRecord] = field(default_factory=list)

    async def find_cached_run(self, key: CacheKey) -> str | None:
        return None

    async def cost_per_case_run(
        self, *, judge_fingerprint: str, dataset_id: str, version_id: str | None
    ) -> float | None:
        return None

    async def load_run(self, run_id: str) -> RunData:
        try:
            return self.runs[run_id]
        except KeyError:
            raise ConfigError(f"run {run_id} is not in the demo bundle") from None

    async def record_decision(self, record: DecisionRecord) -> None:
        self.decisions.append(record)


def load_runs(path: Path = BUNDLE / "runs.json.gz") -> dict[str, RunData]:
    items = json.loads(gzip.decompress(path.read_bytes()))
    runs = {}
    for item in items:
        run = StoredRun.model_validate(item["run"])
        runs[run.run_id] = RunData(run=run, rows=[CaseRow.model_validate(r) for r in item["rows"]])
    return runs


def demo_config(path: Path = BUNDLE / "agentgate.yaml") -> GateConfig:
    # The bundled rules only: the environment's JUDGE_MODEL or budget must not change them.
    settings = GateSettings(
        _env_file=None, judge_model=None, judge_version=None, max_usd_per_gate_run=None
    )
    return load_config(path, settings=settings)


def find(names: list[str]) -> list[Scenario]:
    """The scenarios named, in the order given; all of them when `names` is empty."""
    if not names:
        return list(SCENARIOS)
    by_name = {s.name: s for s in SCENARIOS}
    unknown = [n for n in names if n not in by_name]
    if unknown:
        raise ConfigError(
            f"unknown scenario(s): {', '.join(unknown)} (known: {', '.join(by_name)})"
        )
    return [by_name[n] for n in names]


async def run_scenarios(
    scenarios: list[Scenario],
    *,
    cfg: GateConfig | None = None,
    runs: dict[str, RunData] | None = None,
) -> list[tuple[Scenario, GateReport]]:
    cfg = cfg if cfg is not None else demo_config()
    store = BundleStore(runs if runs is not None else load_runs())
    out = []
    for s in scenarios:
        report = await compare_stored(
            cfg=cfg,
            baseline_run_id=s.baseline,
            candidate_run_id=s.candidate,
            store=store,
            pr_number=None,
            git_sha="demo",
            baseline_security_run_id=s.baseline_security,
            candidate_security_run_id=s.candidate_security,
        )
        out.append((s, report))
    return out
