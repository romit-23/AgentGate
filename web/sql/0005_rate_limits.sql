-- Rate limits (ADR 0014, phase 5). The app runs as serverless functions with no memory between
-- requests, so the counters live here (D5).
--
-- One row per (bucket, key, fixed window). `key` is a keyed hash (HMAC-SHA256, 16 bytes) of a
-- client address or a repository id, never the address itself; the key is derived from the
-- database URL, so the table alone can't be reversed by hashing every IPv4 address.
-- Rows older than a day are deleted as requests come in (`PostgresStore.hit`).

CREATE TABLE IF NOT EXISTS rate_limits (
    bucket        text         NOT NULL,
    key           bytea        NOT NULL,
    window_start  timestamptz  NOT NULL,
    hits          integer      NOT NULL,
    PRIMARY KEY (bucket, key, window_start)
);

CREATE INDEX IF NOT EXISTS rate_limits_window ON rate_limits (window_start);
