-- D22 固定查询模板的会话归属和当前交互。
CREATE TABLE IF NOT EXISTS session_state.demo_sessions (
    session_id text PRIMARY KEY,
    account text,
    owner_id text,
    binding_version bigint,
    report_id text NOT NULL,
    scope text NOT NULL CHECK (scope IN ('global', 'customer')),
    sensitive boolean NOT NULL,
    interaction_id text NOT NULL,
    awaiting_answer boolean NOT NULL,
    pending_preference jsonb,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((account IS NULL AND owner_id IS NULL AND binding_version IS NULL AND scope = 'global')
        OR (account IS NOT NULL AND owner_id IS NOT NULL AND binding_version IS NOT NULL AND binding_version > 0)),
    CHECK (pending_preference IS NULL OR account IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS demo_sessions_updated_at_idx ON session_state.demo_sessions (updated_at);

GRANT SELECT, INSERT, UPDATE, DELETE ON session_state.demo_sessions TO olist_session;
