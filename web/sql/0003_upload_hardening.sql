-- Phase 3 security review (2026-12-06).
--
-- `deleted_installations`: GitHub never reuses an installation id, so a `created` (or
-- `installation_repositories`) delivery for an id that was deleted is stale: delivered late or
-- redelivered by hand. Without this record it would bring the installation back after an
-- uninstall.
--
-- `gate_results.event_name` / `run_id`: what the upload's OIDC token says about the workflow run
-- that sent it. The run link shown later is built from these, never from the upload's body.

CREATE TABLE IF NOT EXISTS deleted_installations (
    installation_id  bigint      PRIMARY KEY,
    deleted_at       timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE gate_results ADD COLUMN IF NOT EXISTS event_name text;
ALTER TABLE gate_results ADD COLUMN IF NOT EXISTS run_id text;
