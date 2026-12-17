-- 阶段 7.0：限流 / 每日 token 预算计数表（多 worker 共享，重启不丢）
-- 仅存非敏感整数计数，不存问题全文、结果行或凭据；键已含窗口 / 日期。
-- 会话状态表在阶段 7.3 加入同库，届时单独授权，不复用本表权限。

CREATE TABLE IF NOT EXISTS rate_counters (
    key TEXT PRIMARY KEY,
    value BIGINT NOT NULL DEFAULT 0,
    expires_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_rate_counters_expires ON rate_counters (expires_at);

-- 状态可写账号：仅能写 rate_counters，不得访问 olist 业务数据。
-- 部署前务必修改密码；本地开发可复用管理员账号，生产必须用独立账号。
-- 密码占位符与 olist_ro 一致，真实值只进 .env，不得提交。
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'olist_state') THEN
        CREATE ROLE olist_state LOGIN PASSWORD 'CHANGE_ME_OLIST_STATE_PW' NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
END
$$;

GRANT CONNECT ON DATABASE olist TO olist_state;
GRANT USAGE ON SCHEMA public TO olist_state;
GRANT SELECT, INSERT, UPDATE ON rate_counters TO olist_state;
