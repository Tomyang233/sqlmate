CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;
CREATE SCHEMA IF NOT EXISTS knowledge;

CREATE TABLE IF NOT EXISTS knowledge.builds (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    snapshot_version text NOT NULL,
    snapshot_sha256 text NOT NULL CHECK (snapshot_sha256 ~ '^[0-9a-f]{64}$'),
    embedding_model text NOT NULL,
    embedding_version text NOT NULL,
    embedding_dim integer NOT NULL CHECK (embedding_dim = 4096),
    distance_metric text NOT NULL CHECK (distance_metric = 'cosine'),
    entry_count integer NOT NULL CHECK (entry_count > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (snapshot_sha256, embedding_model, embedding_version, embedding_dim, distance_metric)
);

CREATE TABLE IF NOT EXISTS knowledge.entries (
    build_id bigint NOT NULL REFERENCES knowledge.builds (id),
    entry_id text NOT NULL,
    entry_version integer NOT NULL CHECK (entry_version > 0),
    document jsonb NOT NULL,
    embedding public.vector(4096) NOT NULL,
    PRIMARY KEY (build_id, entry_id)
);

CREATE TABLE IF NOT EXISTS knowledge.active_build (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    build_id bigint NOT NULL REFERENCES knowledge.builds (id)
);
