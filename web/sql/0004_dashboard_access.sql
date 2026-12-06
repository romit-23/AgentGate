-- Per-repository dashboards (ADR 0014, phase 4).
--
-- Who may see a repository's results: whoever GitHub says can access it through the AgentGate
-- App. Sign-in keeps no GitHub token, so the callback asks GitHub once, before it revokes the
-- token, which installations and repositories this user can access, and stores the answer with
-- the session (`session_repos`). The list is trusted until `sessions.access_until` (24 hours);
-- after that the dashboard shows nothing until the user signs in again.
--
-- Every dashboard query joins `session_repos` on both the repository and its installation, so a
-- repository that left the App, or moved to another installation, is hidden at once.
--
-- `repos.last_upload_*`: the last upload attempt that carried a valid token for this
-- repository, and what happened to it. The setup checklist reads it ("the workflow sends
-- results"); it holds no part of the upload.

ALTER TABLE sessions ADD COLUMN IF NOT EXISTS access_until timestamptz;

CREATE TABLE IF NOT EXISTS session_repos (
    id_hash          bytea   NOT NULL REFERENCES sessions (id_hash) ON DELETE CASCADE,
    repository_id    bigint  NOT NULL,
    installation_id  bigint  NOT NULL,
    PRIMARY KEY (id_hash, repository_id)
);

CREATE INDEX IF NOT EXISTS session_repos_repo ON session_repos (repository_id);

ALTER TABLE repos ADD COLUMN IF NOT EXISTS last_upload_at timestamptz;
ALTER TABLE repos ADD COLUMN IF NOT EXISTS last_upload_outcome text
    CHECK (last_upload_outcome IN
           ('stored', 'duplicate', 'rate_limited', 'full', 'too_large', 'invalid'));

-- Repository pages look a repository up by its name, which GitHub compares case-insensitively.
CREATE INDEX IF NOT EXISTS repos_full_name ON repos (lower(full_name));
