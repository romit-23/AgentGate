"""Baseline result cache and the pre-run cost estimate (PRD 7.5).

Cache: a baseline is reused when a stored run matches the version, dataset hash, judge
fingerprint and repeats, finished `completed`, and covered the whole dataset (`case_limit IS
NULL`, same case count). Partial, failed and budget-exceeded runs are never baselines. Only the
baseline is cached; the candidate is always scored fresh, or an A/A run would compare a run with
itself.

Estimate: the per-case-run cost (agent + judge) of the newest complete run of this version with
this judge and dataset; else of any version with this judge and dataset; else the config's
fallback. The estimate guards the budget before any money is spent; the runner's hard cap still
stops a run that turns out more expensive (e.g. a pricier candidate model).
"""

from __future__ import annotations

import logging
from typing import Literal

from pydantic import BaseModel

from agentgate.config import GateConfig
from agentgate.store import CacheKey, GateStore

logger = logging.getLogger(__name__)

EstimateSource = Literal["same_version", "same_judge", "config_fallback"]


class Estimate(BaseModel):
    per_case_run: float
    total: float
    source: EstimateSource


async def lookup_baseline(store: GateStore, key: CacheKey) -> str | None:
    run_id = await store.find_cached_run(key)
    logger.info(
        "gate.cache_lookup", extra={"version_id": key.version_id, "hit": run_id is not None}
    )
    return run_id


async def estimate_cost(
    store: GateStore,
    cfg: GateConfig,
    *,
    key: CacheKey,
    case_runs: int,
    fallback: float | None = None,
) -> Estimate:
    """`fallback` overrides `budget.fallback_usd_per_case_run` (the security suite has its own)."""
    per: float | None = await store.cost_per_case_run(
        judge_fingerprint=key.judge_fingerprint,
        dataset_id=key.dataset_id,
        version_id=key.version_id,
    )
    source: EstimateSource = "same_version"
    if per is None:
        per = await store.cost_per_case_run(
            judge_fingerprint=key.judge_fingerprint, dataset_id=key.dataset_id, version_id=None
        )
        source = "same_judge"
    if per is None:
        per = fallback if fallback is not None else cfg.budget.fallback_usd_per_case_run
        source = "config_fallback"
    estimate = Estimate(per_case_run=per, total=per * case_runs, source=source)
    logger.info("gate.estimate", extra=estimate.model_dump())
    return estimate
