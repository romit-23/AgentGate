-- Website accounts (ADR 0014, phase 2). In the website's own database, never the gate's.
-- A user is a GitHub identity: no email, no password. A session is server-side so that sign-out
-- and account deletion end it at once; the cookie holds a random token and only its SHA-256 is
-- stored here, so a database leak gives no working session.

CREATE TABLE IF NOT EXISTS users (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    github_id      bigint      NOT NULL UNIQUE,
    login          text        NOT NULL,
    avatar_url     text,
    created_at     timestamptz NOT NULL DEFAULT now(),
    last_login_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS sessions (
    id_hash     bytea       PRIMARY KEY CHECK (octet_length(id_hash) = 32),
    user_id     bigint      NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    -- Sent back with every form that changes state; compared in constant time.
    csrf_token  text        NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL
);

CREATE INDEX IF NOT EXISTS sessions_user ON sessions (user_id);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions (expires_at);
