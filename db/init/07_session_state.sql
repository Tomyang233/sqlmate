-- 阶段 7.3：LangGraph checkpointer 会话状态（独立 schema + 独立可写账号）。
-- 表结构与 langgraph-checkpoint-postgres 3.2.x 的 MIGRATIONS v0..v9 一一对应，
-- 版本已登记进 checkpoint_migrations，运行时 setup() 不会重复执行迁移。
-- 升级 langgraph-checkpoint-postgres 后必须核对其 MIGRATIONS 并在此补对应迁移。
-- 与其它 init 脚本一样，仅在空数据卷初始化时执行；已有数据卷需手工应用本脚本。

CREATE SCHEMA IF NOT EXISTS session_state;

-- v0
CREATE TABLE IF NOT EXISTS session_state.checkpoint_migrations (
    v INTEGER PRIMARY KEY
);

-- v1
CREATE TABLE IF NOT EXISTS session_state.checkpoints (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    parent_checkpoint_id TEXT,
    type TEXT,
    checkpoint JSONB NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}',
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);

-- v2 + v4（blob 直接建为可空）
CREATE TABLE IF NOT EXISTS session_state.checkpoint_blobs (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL,
    version TEXT NOT NULL,
    type TEXT NOT NULL,
    blob BYTEA,
    PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
);

-- v3 + v9（task_path 直接建入）
CREATE TABLE IF NOT EXISTS session_state.checkpoint_writes (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    channel TEXT NOT NULL,
    type TEXT,
    blob BYTEA NOT NULL,
    task_path TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);

-- v6..v8（初始化在空表上建索引，无需 CONCURRENTLY）
CREATE INDEX IF NOT EXISTS checkpoints_thread_id_idx ON session_state.checkpoints(thread_id);
CREATE INDEX IF NOT EXISTS checkpoint_blobs_thread_id_idx ON session_state.checkpoint_blobs(thread_id);
CREATE INDEX IF NOT EXISTS checkpoint_writes_thread_id_idx ON session_state.checkpoint_writes(thread_id);

-- 登记全部迁移版本（v5 为上游 no-op 迁移，同样登记），保证 setup() 幂等。
INSERT INTO session_state.checkpoint_migrations (v)
SELECT generate_series(0, 9)
ON CONFLICT (v) DO NOTHING;

-- 会话可写账号：只能访问 session_state 下的会话表，不得访问 olist 业务数据。
-- 密码占位符与 olist_ro 一致，真实值只进 .env，不得提交。
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'olist_session') THEN
        CREATE ROLE olist_session LOGIN PASSWORD 'CHANGE_ME_OLIST_SESSION_PW' NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
END
$$;

GRANT CONNECT ON DATABASE olist TO olist_session;
GRANT USAGE ON SCHEMA session_state TO olist_session;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
    session_state.checkpoint_migrations, session_state.checkpoints,
    session_state.checkpoint_blobs, session_state.checkpoint_writes TO olist_session;
