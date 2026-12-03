-- Read-only role for the public dashboard (AGENTGATE_SERVE_AGENT=false, docs/deploy.md).
-- Run once, as the database owner, on the database the dashboard reads (the CI Neon database):
--   psql "$OWNER_URL" -f deploy/readonly-role.sql
-- then set its password interactively, so it never lands in shell history:
--   psql "$OWNER_URL" -c '\password agentgate_dashboard'
-- Safe to run again. tests/integration/test_dashboard_only.py runs this file as written.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agentgate_dashboard') THEN
        CREATE ROLE agentgate_dashboard LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END
$$;

-- Read-only even if a grant is added by mistake later, and no runaway queries.
ALTER ROLE agentgate_dashboard SET default_transaction_read_only = on;
ALTER ROLE agentgate_dashboard SET statement_timeout = '10s';

GRANT USAGE ON SCHEMA public TO agentgate_dashboard;
-- Exactly what agentgate/reads.py queries. Not the KB, the checkpoints or the mock outbox.
GRANT SELECT ON agent_versions, datasets, eval_runs, case_results, gate_decisions
    TO agentgate_dashboard;
