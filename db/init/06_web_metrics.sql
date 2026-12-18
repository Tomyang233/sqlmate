-- 阶段 7.2：请求级指标与模型用量（多 worker 共享，供成本 / 运行看板聚合）
-- 只存标识、计数与估算成本：不存问题全文、SQL、结果行或凭据。
-- 写入账号沿用 05_rate_limit.sql 的 olist_state，只能碰状态表，不得访问 olist 业务数据。

CREATE TABLE IF NOT EXISTS web_request_metrics (
    id BIGSERIAL PRIMARY KEY,
    ts TIMESTAMPTZ NOT NULL DEFAULT now(),
    request_id TEXT NOT NULL,
    session_id TEXT,
    route TEXT NOT NULL,
    method TEXT NOT NULL DEFAULT '',
    status INTEGER NOT NULL,
    latency_ms INTEGER NOT NULL,
    rate_limited BOOLEAN NOT NULL DEFAULT false,
    budget_blocked BOOLEAN NOT NULL DEFAULT false,
    error_code TEXT,
    clarify_turns INTEGER NOT NULL DEFAULT 0,
    repair_turns INTEGER NOT NULL DEFAULT 0,
    env TEXT NOT NULL DEFAULT 'dev',
    release TEXT NOT NULL DEFAULT 'local'
);
CREATE INDEX IF NOT EXISTS idx_web_request_metrics_ts ON web_request_metrics (ts);
CREATE INDEX IF NOT EXISTS idx_web_request_metrics_request ON web_request_metrics (request_id);

CREATE TABLE IF NOT EXISTS web_llm_usage (
    id BIGSERIAL PRIMARY KEY,
    ts TIMESTAMPTZ NOT NULL DEFAULT now(),
    request_id TEXT NOT NULL,
    session_id TEXT,
    role TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    est_cost NUMERIC(12, 6) NOT NULL DEFAULT 0,
    error_code TEXT,
    env TEXT NOT NULL DEFAULT 'dev',
    release TEXT NOT NULL DEFAULT 'local'
);
CREATE INDEX IF NOT EXISTS idx_web_llm_usage_ts ON web_llm_usage (ts);
CREATE INDEX IF NOT EXISTS idx_web_llm_usage_request ON web_llm_usage (request_id);

-- 看板只读聚合与在线写入都不需要 UPDATE / DELETE。
GRANT SELECT, INSERT ON web_request_metrics TO olist_state;
GRANT SELECT, INSERT ON web_llm_usage TO olist_state;
GRANT USAGE, SELECT ON SEQUENCE web_request_metrics_id_seq TO olist_state;
GRANT USAGE, SELECT ON SEQUENCE web_llm_usage_id_seq TO olist_state;
