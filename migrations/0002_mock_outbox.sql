-- Mock outbox: every send_email a human approved. Nothing is actually sent (PRD 7.1).
CREATE TABLE IF NOT EXISTS mock_outbox (
    id           bigserial PRIMARY KEY,
    session_id   text        NOT NULL,
    tool_call_id text        NOT NULL,
    to_addr      text        NOT NULL,
    subject      text        NOT NULL,
    body         text        NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (session_id, tool_call_id)
);
