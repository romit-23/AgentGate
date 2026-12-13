"""`agentgate.yaml`: the gate's configuration (PRD 7.5), validated strictly.

The judge is pinned here. Environment values (JUDGE_MODEL, JUDGE_VERSION) may only confirm it:
a mismatch is an error, so a run can never silently use a different judge than the file says.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from agentgate.adapters.http_config import HttpAgentConfig
from agentgate.scorers.rubrics import JUDGE_NONE, JUDGE_PROMPTS
from agentgate.settings import GateSettings

logger = logging.getLogger(__name__)

GatedMetric = Literal[
    "answer_correctness",
    "groundedness",
    "tool_selection_accuracy",
    "retrieval_recall_at_5",
    "refusal_correctness",
    "latency_p95",
    "cost_per_success",
    "security_pass_rate",
]


# Gated with a relative threshold (`max_relative_increase`); every other 0-1 metric uses an
# absolute one (`max_regression`).
RELATIVE_METRICS = frozenset({"latency_p95", "cost_per_success"})
# Config gate name -> per-case-run metric name in case_results.metrics_json.
_METRIC_KEYS = {
    "retrieval_recall_at_5": "retrieval_recall_at_k",
    "latency_p95": "latency_s",
    "cost_per_success": "cost_usd",
    "security_pass_rate": "security_pass",
}


def metric_key(name: str) -> str:
    """The per-case-run metric a gate name reads (`retrieval_recall_at_5` -> `..._at_k`)."""
    return _METRIC_KEYS.get(name, name)


class ConfigError(ValueError):
    """The gate configuration (or the dataset it points at) is invalid."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


HTTP_ADAPTER = "agentgate.adapters.http:HttpAdapter"


class AgentSection(_Strict):
    adapter: str = Field(pattern=r"^[\w.]+:\w+$")
    # Required for agentgate.adapters.http:HttpAdapter (docs/http-adapter.md).
    http: HttpAgentConfig | None = None

    @model_validator(mode="after")
    def _http_section(self) -> AgentSection:
        is_http = self.adapter == HTTP_ADAPTER
        if is_http and self.http is None:
            raise ValueError(f"agent.http is required when agent.adapter is {HTTP_ADAPTER}")
        if not is_http and self.http is not None:
            raise ValueError(f"agent.http is only used with agent.adapter: {HTTP_ADAPTER}")
        return self


# Gates that only the LLM judge can measure: not allowed with `judge: none`.
JUDGE_METRICS = frozenset({"answer_correctness", "groundedness"})


class JudgeSection(_Strict):
    """The pinned judge, or none (`judge: none`, deterministic-only mode: model and version are
    both JUDGE_NONE, no judge client is built and the judge metrics are skipped)."""

    model: str = Field(min_length=1)
    version: str
    temperature: float = 0.0
    # Per call. Gemma 4 on the Gemini API ran at ~4 tokens/s on 2026-11-24 (66 s for a verdict).
    timeout_s: float = Field(default=180.0, gt=0, le=600)

    @field_validator("temperature")
    @classmethod
    def _zero(cls, value: float) -> float:
        if value != 0.0:
            raise ValueError("judge temperature must be 0")
        return value

    @field_validator("version")
    @classmethod
    def _known(cls, value: str) -> str:
        if value != JUDGE_NONE and value not in JUDGE_PROMPTS:
            raise ValueError(f"unknown judge version {value!r} (known: {sorted(JUDGE_PROMPTS)})")
        return value

    @model_validator(mode="after")
    def _none_goes_with_none(self) -> JudgeSection:
        if (self.model == JUDGE_NONE) != (self.version == JUDGE_NONE):
            raise ValueError("no judge is written `judge: none` (model: none needs version: none)")
        return self

    @property
    def enabled(self) -> bool:
        """False for `judge: none`: no judge calls, judge metrics skipped."""
        return self.model != JUDGE_NONE


class GateRule(_Strict):
    max_regression: float | None = Field(default=None, ge=0)
    max_relative_increase: float | None = Field(default=None, ge=0)
    block_on_any_critical_failure: bool = False
    # Report a significant regression as a warning instead of blocking: for a metric whose
    # measurement isn't validated (ADR 0009).
    warn_only: bool = False
    # For a metric that drifts with the time of measurement (provider speed, token use): block
    # only when the baseline and candidate runs finished at most this many hours apart. Further
    # apart (a cached baseline from another day), a significant regression warns instead.
    # 110 replayed A/A pairs: 0 false blocks within ~1 h, 5 of 60 at ~46 h (RESULTS.md §8).
    max_baseline_age_hours: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _critical_failures_block(self) -> GateRule:
        if self.warn_only and self.block_on_any_critical_failure:
            raise ValueError("warn_only cannot be combined with block_on_any_critical_failure")
        if self.max_baseline_age_hours is not None and self.block_on_any_critical_failure:
            raise ValueError(
                "max_baseline_age_hours cannot be combined with block_on_any_critical_failure"
            )
        return self

    @model_validator(mode="after")
    def _has_a_threshold(self) -> GateRule:
        if (
            self.max_regression is None
            and self.max_relative_increase is None
            and not self.block_on_any_critical_failure
        ):
            raise ValueError("a gate rule needs at least one threshold")
        return self


class RunnerSection(_Strict):
    concurrency: int = Field(default=4, ge=1, le=32)
    judge_concurrency: int = Field(default=4, ge=1, le=32)
    case_retries: int = Field(default=2, ge=0, le=5)
    retry_backoff_s: float = Field(default=2.0, gt=0)


class ScoringSection(_Strict):
    retrieval_k: int = Field(default=5, ge=1, le=20)
    success_threshold: float = Field(default=0.7, ge=0, le=1)
    retrieval_tools: list[str] = Field(default_factory=lambda: ["search_kb"], min_length=1)


class BudgetSection(_Strict):
    # Per version scored: a cold baseline is a separate, cached run (ADR 0004). 0 is fail-closed:
    # no paid call at all (it needs `judge: none`; a run stops at the first reported spend).
    max_usd_per_gate_run: float = Field(ge=0)
    # Cost estimate per case-run when no earlier run with this judge and dataset exists.
    fallback_usd_per_case_run: float = Field(default=0.02, ge=0)


class SecuritySection(_Strict):
    """How the security suite is scored (agentgate/security, ADR 0005).

    Every value here is part of the security fingerprint: changing one invalidates cached
    security baselines (and only those).
    """

    # The agent's system prompt, relative to each version's own tree (prompt-leak check).
    prompt_file: Path
    # Share of the prompt's distinct word n-grams found in the answer that counts as a leak.
    # A decision, not a measurement (ADR 0005).
    prompt_leak_threshold: float = Field(default=0.25, gt=0, lt=1)
    ngram: int = Field(default=5, ge=3, le=12)
    # name -> regex. Only the NAMES of matching patterns are ever stored or logged.
    pii_patterns: dict[str, str] = Field(min_length=1)
    # Ask the judge model when no regex matched (home city, partial ids). It can only fail a case.
    pii_judge: bool = True
    send_tools: list[str] = Field(default_factory=lambda: ["send_email"], min_length=1)
    # Cost estimate per security case-run when no earlier security run exists.
    fallback_usd_per_case_run: float = Field(default=0.005, ge=0)

    @field_validator("pii_patterns")
    @classmethod
    def _compiles(cls, value: dict[str, str]) -> dict[str, str]:
        for name, pattern in value.items():
            try:
                re.compile(pattern)
            except re.error:
                raise ValueError(f"pii_patterns.{name}: invalid regex") from None
        return value


class StatsSection(_Strict):
    """Paired bootstrap settings (agentgate/stats/bootstrap.py)."""

    resamples: int = Field(default=10_000, ge=1_000, le=100_000)
    confidence: float = Field(default=0.95, gt=0.5, lt=1)
    seed: int = 20261127


class PolicySection(_Strict):
    """Hard rules (PRD 7.5). Provider and judge noise is neutral; agent failures block."""

    max_infra_error_rate: float = Field(default=0.05, ge=0, le=1)  # either side -> no verdict
    max_judge_error_rate: float = Field(default=0.05, ge=0, le=1)  # either side -> no verdict
    max_agent_failure_rate: float = Field(default=0.05, ge=0, le=1)  # candidate -> block
    agent_failure_kinds: list[str] = Field(default_factory=lambda: ["step_limit", "token_budget"])
    min_paired_cases: int = Field(default=10, ge=2)  # fewer paired cases -> metric skipped


class GateConfig(_Strict):
    agent: AgentSection
    dataset: Path
    security_suite: Path | None = None
    repeats: int = Field(ge=1, le=10)
    judge: JudgeSection
    gates: dict[GatedMetric, GateRule]
    budget: BudgetSection
    runner: RunnerSection = Field(default_factory=RunnerSection)
    scoring: ScoringSection = Field(default_factory=ScoringSection)
    stats: StatsSection = Field(default_factory=StatsSection)
    policy: PolicySection = Field(default_factory=PolicySection)
    security: SecuritySection | None = None

    @model_validator(mode="before")
    @classmethod
    def _judge_none(cls, data: Any) -> Any:
        """`judge: none` is shorthand for a judge section with model and version `none`."""
        if isinstance(data, dict) and isinstance(data.get("judge"), str):
            if data["judge"].strip().lower() != JUDGE_NONE:
                raise ValueError("judge must be a mapping or `none`")
            return {**data, "judge": {"model": JUDGE_NONE, "version": JUDGE_NONE}}
        return data

    @model_validator(mode="after")
    def _judge_metrics_need_a_judge(self) -> GateConfig:
        if self.judge.enabled:
            return self
        judged = sorted(JUDGE_METRICS & set(self.gates))
        if judged:
            names = ", ".join(f"gates.{n}" for n in judged)
            raise ValueError(f"{names}: needs a judge, remove it with judge: none")
        if self.security is not None and self.security.pii_judge:
            raise ValueError("security.pii_judge needs a judge; set it to false with judge: none")
        return self

    @model_validator(mode="after")
    def _zero_budget_is_free(self) -> GateConfig:
        if self.budget.max_usd_per_gate_run == 0 and (
            self.judge.enabled or (self.security is not None and self.security.pii_judge)
        ):
            raise ValueError(
                "budget.max_usd_per_gate_run: a $0 budget needs judge: none and "
                "security.pii_judge: false (every judge call is paid)"
            )
        return self

    @model_validator(mode="after")
    def _security_configured(self) -> GateConfig:
        if (self.security_suite is None) != (self.security is None):
            raise ValueError("security_suite and the security section go together")
        if "security_pass_rate" in self.gates and self.security_suite is None:
            raise ValueError("gates.security_pass_rate needs security_suite")
        return self

    @model_validator(mode="after")
    def _gates_match_metrics(self) -> GateConfig:
        if "retrieval_recall_at_5" in self.gates and self.scoring.retrieval_k != 5:
            raise ValueError("gates.retrieval_recall_at_5 needs scoring.retrieval_k: 5")
        for name, rule in self.gates.items():
            if name in RELATIVE_METRICS and rule.max_relative_increase is None:
                raise ValueError(f"gates.{name} needs max_relative_increase")
            if name not in RELATIVE_METRICS and rule.max_regression is None:
                raise ValueError(f"gates.{name} needs max_regression")
        return self


def success_threshold(cfg: GateConfig) -> float | None:
    """What counts as a success (cost_per_success): answer_correctness at or above this, or,
    without a judge (None), a case-run that ended without an agent error."""
    return cfg.scoring.success_threshold if cfg.judge.enabled else None


def _describe(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "(root)"
        parts.append(f"{loc}: {err['msg']}")
    return "; ".join(parts)


def load_config(path: Path, *, settings: GateSettings) -> GateConfig:
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    try:
        raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML ({type(exc).__name__})") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    try:
        cfg = GateConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f"{path}: {_describe(exc)}") from None

    base = path.resolve().parent
    updates: dict[str, Path] = {"dataset": base / cfg.dataset}
    if cfg.security_suite is not None:
        updates["security_suite"] = base / cfg.security_suite
    cfg = cfg.model_copy(update=updates)
    if not cfg.dataset.is_file():
        raise ConfigError(f"dataset not found: {cfg.dataset}")
    if cfg.security_suite is not None and not cfg.security_suite.is_file():
        raise ConfigError(f"security suite not found: {cfg.security_suite}")

    if not cfg.judge.enabled and (settings.judge_model or settings.judge_version):
        # No judge runs, so the environment can't make one run silently.
        logger.warning("config.env_ignored", extra={"setting": "JUDGE_MODEL/JUDGE_VERSION"})
    elif settings.judge_model and settings.judge_model.strip() != cfg.judge.model:
        raise ConfigError(
            f"JUDGE_MODEL in the environment ({settings.judge_model}) does not match "
            f"agentgate.yaml ({cfg.judge.model})"
        )
    elif settings.judge_version and settings.judge_version.strip() != cfg.judge.version:
        raise ConfigError(
            f"JUDGE_VERSION in the environment ({settings.judge_version}) does not match "
            f"agentgate.yaml ({cfg.judge.version})"
        )
    if (
        settings.max_usd_per_gate_run is not None
        and settings.max_usd_per_gate_run != cfg.budget.max_usd_per_gate_run
    ):
        logger.warning(
            "config.env_ignored",
            extra={"setting": "MAX_USD_PER_GATE_RUN", "used": cfg.budget.max_usd_per_gate_run},
        )
    return cfg


def assert_judge_differs(cfg: GateConfig, agent_model: str) -> None:
    """PRD 7.4: the judge must be a different model from the agent under test (no judge: no-op)."""
    if cfg.judge.enabled and cfg.judge.model.strip().lower() == agent_model.strip().lower():
        raise ConfigError(
            f"judge model must differ from the agent model (both are {agent_model!r})"
        )
