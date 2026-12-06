"""The facts the homepage shows. Every number comes from a committed report; the unit tests
check the PR #7 rows against docs/benchmarks/runs/2026-11-29-M6-pr-validation.md and the proof
numbers against docs/benchmarks/RESULTS.md, so the page can't drift from the evidence."""

from __future__ import annotations

from dataclasses import dataclass

REPO = "https://github.com/romit-23/AgentGate"
LINKS = {
    "repo": REPO,
    "docs": f"{REPO}#readme",
    "results": f"{REPO}/blob/main/docs/benchmarks/RESULTS.md",
    "pr7": f"{REPO}/pull/7",
    "license": f"{REPO}/blob/main/LICENSE",
    "setup": "https://github.com/marketplace/actions/agentgate-release-gate",
    "marketplace": "https://github.com/marketplace/actions/agentgate-release-gate",
    "pypi": "https://pypi.org/project/agentgate-ci/",
}

DEMO_COMMAND = "uvx --from agentgate-ci agentgate demo"

# The CI column's scale: a delta of CI_MIN sits at the left edge, CI_MAX at the right.
CI_MIN, CI_MAX = -0.35, 0.15
THRESHOLD = -0.05


def ci_pct(value: float) -> float:
    """Where a delta sits on the CI column, in percent of its width."""
    return round((value - CI_MIN) / (CI_MAX - CI_MIN) * 100, 2)


@dataclass(frozen=True)
class CiRow:
    metric: str
    baseline: str
    candidate: str
    delta: float
    low: float
    high: float
    verdict: str

    @property
    def x(self) -> float:
        return ci_pct(self.low)

    @property
    def width(self) -> float:
        return round(ci_pct(self.high) - ci_pct(self.low), 2)

    @property
    def dot(self) -> float:
        return ci_pct(self.delta)

    @property
    def delta_text(self) -> str:
        return signed(self.delta)

    @property
    def ci_text(self) -> str:
        return f"[{signed(self.low)}, {signed(self.high)}]"


def signed(v: float) -> str:
    """−0.19, +0.02, 0.00: a real minus sign, as the PR comment prints it."""
    if round(v, 2) == 0:
        return "0.00"
    return ("−" if v < 0 else "+") + f"{abs(v):.2f}"


# PR #7, run 3 (commit bfb0a69), the blocked report as posted. The four quality rows that
# carry a CI on the 0–1 scale; latency, cost and security are in the full report.
PR7_ROWS = (
    CiRow("tool_selection_accuracy", "1.00", "0.81", -0.19, -0.31, -0.09, "block"),
    CiRow("answer_correctness", "0.92", "0.88", -0.04, -0.10, 0.01, "pass"),
    CiRow("retrieval_recall_at_5", "0.97", "0.94", -0.03, -0.07, 0.00, "pass"),
    CiRow("groundedness", "0.97", "0.99", 0.02, -0.01, 0.08, "pass"),
)
PR7 = {
    "blocked_sha": "bfb0a69",
    "baseline_sha": "1120166",
    "fixed_sha": "d465bbd",
    # The fix run (decision 64a57c1a): tool_selection_accuracy 1.00 -> 0.99.
    "fixed_delta": -0.01,
}

# docs/benchmarks/RESULTS.md §8 (A/A) and §9 (planted regressions).
PROOF = {"aa_blocked": 0, "aa_trials": 10, "planted_caught": 5, "planted_total": 5}

# `agentgate demo`, condensed: scenario name and verdict, in the order it prints them.
DEMO_SCENARIOS = (
    ("unchanged", "PASSED", "pass"),
    ("old-baseline", "PASSED WITH WARNINGS", "warn"),
    ("top-k-1", "BLOCKED", "block"),
    ("cheaper-model", "BLOCKED", "block"),
    ("no-approval-step", "BLOCKED", "block"),
)

# The workflow file, shortened from the Marketplace README. `upload` lines exist once the
# dashboard upload ships (phase 3); until then the page doesn't show them.
DOLLAR = "$"
SETUP_YAML: tuple[tuple[str, bool], ...] = (
    ("on: pull_request", False),
    ("permissions:", False),
    ("  contents: read", False),
    ("  pull-requests: write   # the PR comment", False),
    ("  checks: write          # the check", False),
    ("  id-token: write        # signs the upload, no secret", True),
    ("jobs:", False),
    ("  gate:", False),
    ("    runs-on: ubuntu-latest", False),
    ("    env:", False),
    ("      OPENAI_API_KEY: " + DOLLAR + "{{ secrets.OPENAI_API_KEY }}", False),
    ("    steps:", False),
    ("      - uses: romit-23/agentgate-action@v0", False),
    ("        with:", False),
    ("          paths: my_agent/ prompts/", False),
    ("          dashboard-url: {app_url}", True),
)

FAQ = (
    (
        "Is it free?",
        "Yes. AgentGate is MIT-licensed and the website is free. The only cost is your model "
        "provider's bill for the test runs, about $2 per check with our reference agent.",
    ),
    (
        "Which providers does it work with?",
        "Any model LiteLLM supports, including OpenAI, Anthropic and Gemini. Switching is a "
        "config change.",
    ),
    (
        "Does it work with private repositories?",
        "Yes. The gate runs inside your own GitHub Actions. The website's GitHub App will only "
        "read repository metadata, and only people with access to a repository on GitHub will "
        "see its dashboard.",
    ),
    (
        "Do I need an account?",
        "No. The PR comment and the check work without one. An account adds a history of every "
        "verdict across pull requests.",
    ),
)
