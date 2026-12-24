-- v2.3.1：独立于 LangGraph checkpoint 的跨会话偏好。
-- 空数据卷自动执行。已有数据卷由维护者在 07_session_state.sql 之后应用本脚本。
BEGIN;

CREATE TABLE IF NOT EXISTS session_state.memory_preferences (
    owner_id TEXT NOT NULL,
    account TEXT NOT NULL,
    binding_version BIGINT NOT NULL CHECK (binding_version > 0),
    preference_key TEXT NOT NULL,
    preference_value TEXT,
    revision BIGINT NOT NULL CHECK (revision > 0),
    confirmation_id TEXT,
    PRIMARY KEY (owner_id, account, binding_version, preference_key),
    CHECK ((preference_value IS NULL) = (confirmation_id IS NULL))
);

GRANT SELECT, INSERT, UPDATE ON TABLE session_state.memory_preferences TO olist_session;

COMMIT;
