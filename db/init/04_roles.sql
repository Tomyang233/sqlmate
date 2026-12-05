-- SQL 沙箱只读账号（阶段 0 验收要求：只读 + statement_timeout）
-- 仅本地开发使用，部署前务必修改密码
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'olist_ro') THEN
        CREATE ROLE olist_ro LOGIN PASSWORD 'CHANGE_ME_OLIST_RO_PW' NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
END
$$;

GRANT CONNECT ON DATABASE olist TO olist_ro;
GRANT USAGE ON SCHEMA public TO olist_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO olist_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO olist_ro;

-- 会话级只读 + 超时，防止沙箱里跑出写操作或慢查询
ALTER ROLE olist_ro SET default_transaction_read_only = on;
ALTER ROLE olist_ro SET statement_timeout = '5s';
