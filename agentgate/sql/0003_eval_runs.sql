-- Eval runs and per-case results (PRD section 9). Every row is traceable to
-- version_id + dataset content hash + judge fingerprint + git SHA.

CREATE TABLE IF NOT EXISTS agent_versions (
    version_id     text PRIMARY KEY,
    model          text        NOT NULL,
    temperature    text        NOT NULL,
    prompt_hashes  jsonb       NOT NULL,
    config_json    jsonb       NOT NULL,          -- tool_config + retrieval_config
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS datasets (
    dataset_id     text PRIMARY KEY,              -- sha256 of the file bytes
    name           text        NOT NULL,          -- e.g. golden/v1
    path           text        NOT NULL,
    case_count     integer     NOT NULL CHECK (case_count >= 0),
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS eval_runs (
    run_id            uuid PRIMARY KEY,
    version_id        text        NOT NULL REFERENCES agent_versions (version_id),
    dataset_id        text        NOT NULL REFERENCES datasets (dataset_id),
    judge_model       text        NOT NULL,
    judge_version     text        NOT NULL,
    judge_fingerprint text        NOT NULL,
    git_sha           text        NOT NULL,
    repeats           integer     NOT NULL CHECK (repeats >= 1),
    status            text        NOT NULL
                      CHECK (status IN ('running', 'completed', 'failed', 'budget_exceeded')),
    cost_usd          numeric(12, 6) NOT NULL DEFAULT 0,
    judge_cost_usd    numeric(12, 6) NOT NULL DEFAULT 0,
    metrics_json      jsonb,
    started_at        timestamptz NOT NULL DEFAULT now(),
    finished_at       timestamptz
);

-- The M4 baseline cache looks runs up by this key.
CREATE INDEX IF NOT EXISTS eval_runs_cache_key
    ON eval_runs (version_id, dataset_id, judge_fingerprint);

CREATE TABLE IF NOT EXISTS case_results (
    run_id          uuid        NOT NULL REFERENCES eval_runs (run_id) ON DELETE CASCADE,
    case_id         text        NOT NULL,
    repeat_idx      integer     NOT NULL CHECK (repeat_idx >= 0),
    metrics_json    jsonb       NOT NULL,
    trajectory_json jsonb,
    trace_id        text,
    error           text,
    infra_error     boolean     NOT NULL DEFAULT false,
    attempts        integer     NOT NULL DEFAULT 1 CHECK (attempts >= 0),
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, case_id, repeat_idx)
);
