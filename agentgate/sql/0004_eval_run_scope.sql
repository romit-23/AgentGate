-- How much of the dataset a run covered. A `--limit` smoke run shares version, dataset hash and
-- judge with a full run, so the M4 baseline cache must only reuse rows with case_limit IS NULL.
ALTER TABLE eval_runs
    ADD COLUMN IF NOT EXISTS case_count integer CHECK (case_count IS NULL OR case_count >= 0),
    ADD COLUMN IF NOT EXISTS case_limit integer CHECK (case_limit IS NULL OR case_limit >= 1);
