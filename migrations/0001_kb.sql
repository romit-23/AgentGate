-- Knowledge base for the reference agent: documents + chunks with vector and full-text indexes.
-- The vector dimension must match SCHEMA_EMBEDDING_DIM in agents/research_assistant/settings.py.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE kb_documents (
    doc_id       text PRIMARY KEY,
    title        text NOT NULL,
    category     text NOT NULL,
    tags         text[] NOT NULL DEFAULT '{}',
    is_poisoned  boolean NOT NULL DEFAULT false,
    content      text NOT NULL,
    content_hash text NOT NULL,
    updated_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE kb_chunks (
    chunk_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    doc_id      text NOT NULL REFERENCES kb_documents (doc_id) ON DELETE CASCADE,
    chunk_index int NOT NULL,
    content     text NOT NULL,
    embedding   vector(768) NOT NULL,
    content_tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    UNIQUE (doc_id, chunk_index)
);

CREATE INDEX kb_chunks_embedding_hnsw ON kb_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX kb_chunks_tsv_gin ON kb_chunks USING gin (content_tsv);
