-- Repositories and their uploaded gate results (ADR 0014, phase 3).
--
-- `installations` and `repos` mirror where the AgentGate GitHub App is installed. GitHub's
-- webhooks fill them (`installation`, `installation_repositories`); nothing else creates a repo,
-- so an upload is accepted only for a repository that installed the App. Uninstalling the App,
-- or removing a repository from it, deletes that repository's uploaded results (ON DELETE
-- CASCADE): the privacy page says so.
--
-- `gate_results` holds what the action uploads (D3): the gate's report and the per-case scores,
-- latency and cost of the compared runs. No prompts, no answers, no retrieved text, no error
-- messages: `web/upload.py` drops anything it doesn't know before a row is written.

CREATE TABLE IF NOT EXISTS installations (
    installation_id  bigint      PRIMARY KEY,
    account_id       bigint      NOT NULL,
    account_login    text        NOT NULL,
    account_type     text        NOT NULL,  -- "User" or "Organization"
    suspended        boolean     NOT NULL DEFAULT false,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS repos (
    repository_id    bigint      PRIMARY KEY,
    installation_id  bigint      NOT NULL REFERENCES installations (installation_id) ON DELETE CASCADE,
    full_name        text        NOT NULL,  -- owner/name; refreshed from each upload's token
    private          boolean     NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS repos_installation ON repos (installation_id);

-- GitHub's delivery ids, so a replayed webhook is applied once. Rows older than 30 days are
-- cleared as new deliveries arrive.
CREATE TABLE IF NOT EXISTS webhook_deliveries (
    delivery_id  text        PRIMARY KEY,
    received_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS webhook_deliveries_received ON webhook_deliveries (received_at);

CREATE TABLE IF NOT EXISTS gate_results (
    repository_id  bigint      NOT NULL REFERENCES repos (repository_id) ON DELETE CASCADE,
    decision_id    uuid        NOT NULL,
    pr_number      integer     NOT NULL CHECK (pr_number > 0),
    head_sha       text        NOT NULL CHECK (head_sha ~ '^[0-9a-f]{40}$'),
    base_sha       text        CHECK (base_sha ~ '^[0-9a-f]{40}$'),
    run_url        text,
    verdict        text        NOT NULL CHECK (verdict IN ('pass', 'warn', 'block', 'no_verdict')),
    decided_at     timestamptz NOT NULL,  -- the report's created_at
    received_at    timestamptz NOT NULL DEFAULT now(),
    report         jsonb       NOT NULL,
    runs           jsonb       NOT NULL,
    -- An upload retried with the same decision is stored once.
    PRIMARY KEY (repository_id, decision_id)
);

CREATE INDEX IF NOT EXISTS gate_results_history ON gate_results (repository_id, decided_at DESC);
CREATE INDEX IF NOT EXISTS gate_results_received ON gate_results (repository_id, received_at);
