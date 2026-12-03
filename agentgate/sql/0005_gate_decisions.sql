-- Gate verdicts (PRD section 9). One row per baseline-vs-candidate decision, no-verdict ones
-- included (then a run id may be NULL: that side was never scored). report_json holds the full
-- GateReport, so a decision can be re-rendered without recomputing it.

CREATE TABLE IF NOT EXISTS gate_decisions (
    decision_id        uuid PRIMARY KEY,
    baseline_run_id    uuid REFERENCES eval_runs (run_id),
    candidate_run_id   uuid REFERENCES eval_runs (run_id),
    baseline_ref       text,
    candidate_ref      text,
    verdict            text        NOT NULL
                       CHECK (verdict IN ('pass', 'warn', 'block', 'no_verdict')),
    metric_deltas_json jsonb       NOT NULL,
    reasons            jsonb       NOT NULL,
    flipped_cases      jsonb       NOT NULL,
    report_json        jsonb       NOT NULL,
    seed               bigint      NOT NULL,
    resamples          integer     NOT NULL CHECK (resamples > 0),
    pr_number          integer,
    git_sha            text        NOT NULL,
    created_at         timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS gate_decisions_runs
    ON gate_decisions (candidate_run_id, baseline_run_id);
