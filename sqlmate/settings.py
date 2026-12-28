"""项目配置：统一从 .env 读取，不把密钥散落在代码里。

测试进程可用 ``SQLMATE_SKIP_DOTENV=1`` 显式跳过 ``.env``：应用正常启动不受影响，
沙箱内的单元测试因此只依赖默认值或显式注入的环境变量。
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"

# 跳过 .env 的开关；必须在 Settings 实例化前设置才生效。
SKIP_DOTENV_ENV = "SQLMATE_SKIP_DOTENV"


def dotenv_disabled() -> bool:
    """测试入口等场景显式跳过 .env，配置只来自环境变量与默认值。"""
    return os.getenv(SKIP_DOTENV_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def load_env_files(paths: Iterable[Path]) -> None:
    """可信运行器入口：把显式配置文件的键注入进程环境。

    调用前已存在的进程变量优先；同一次加载中后文件覆盖前文件。
    只写内存、不回显内容。用于 CLI / 脚本在 ``get_settings()`` 之前加载，
    使下游模块与显式传入的 ``Settings`` 看到同一份配置。
    """
    from dotenv import dotenv_values

    existing = set(os.environ)
    for path in paths:
        for key, value in dotenv_values(path).items():
            if value is not None and key not in existing:
                os.environ[key] = value


ThinkingStyle = Literal["chat_template", "dashscope", "none"]
RateLimitBackend = Literal["auto", "memory", "postgres"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        case_sensitive=False,
    )

    def __init__(self, **values: Any) -> None:
        # 默认读 .env；测试入口置 SQLMATE_SKIP_DOTENV=1 后只认环境变量与默认值。
        if not dotenv_disabled():
            values.setdefault("_env_file", str(ENV_FILE))
        super().__init__(**values)

    # ---------- 数据库 ----------
    sqlmate_dsn: str = "postgresql://olist_ro:CHANGE_ME_OLIST_RO_PW@127.0.0.1:5432/olist"
    # 有界连接池：建连超时、单进程连接上限、等待可用连接的超时（阶段 7.1）
    sqlmate_connect_timeout_s: int = 5
    sqlmate_pool_max_size: int = 10
    sqlmate_pool_acquire_timeout_s: float = 5.0

    # ---------- LLM ----------
    llm_base_url: str = "http://aigw.dlut.edu.cn/v1"
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    llm_fast_model: str | None = None
    llm_thinking_style: ThinkingStyle = "chat_template"
    llm_enable_thinking: bool = False
    llm_temperature: float = 0.0
    llm_timeout: float = 60.0
    llm_http_rpm: int = Field(default=20, ge=1)
    llm_max_retries: int = 3
    llm_max_tokens: int | None = None
    # 网关支持 seed，评测时尽量固定；不保证绝对确定
    llm_seed: int | None = 42

    # ---------- 向量化 ----------
    embedding_base_url: str | None = None
    embedding_api_key: SecretStr | None = None
    embedding_model: str | None = None
    embedding_dim: int = 4096
    embedding_model_version: str | None = None
    sqlmate_knowledge_dsn: SecretStr | None = None
    knowledge_enabled: bool = False  # 在线入口开关，评测使用 --stage v2-rag

    # ---------- 在线规划 ----------
    planning_enabled: bool = False
    planning_max_steps: int = Field(default=10, ge=1)
    planning_max_tool_calls: int = Field(default=8, ge=1)
    planning_max_tokens: int = Field(default=48_000, ge=1)
    planning_timeout_s: float = Field(default=45.0, gt=0, allow_inf_nan=False)

    # ---------- 评测产物 ----------
    artifacts_dir: Path = PROJECT_ROOT / "artifacts" / "runs"
    save_artifacts: bool = True

    # ---------- 会话服务 ----------
    # 逗号分隔的允许来源；开发期默认放行 Vite 开发服务器。
    web_cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    # 部署在反向代理后时设为 true，从 X-Forwarded-For 取客户端 IP 做限流。
    web_trust_proxy: bool = False

    # ---------- 安全与限流（阶段 7.0） ----------
    # 请求体字节上限；问题文本很短，超限直接 413。
    web_request_max_bytes: int = 16 * 1024
    # 在线沙箱覆盖参数：独立于评测默认，公网演示更保守。
    web_sandbox_timeout_ms: int = 5000
    web_sandbox_max_rows: int = 1000
    # 按 (IP, session_id) 固定窗口限流：每分钟最多 N 次 ask/answer。
    web_rate_limit_per_minute: int = 20
    # 按 IP 每日 token 预算：累计模型 token 超过则拒绝下一次调用，不静默重试。
    web_daily_token_budget: int = 200_000
    # 限流 / 会话状态可写库 DSN；留空时限流降级为单进程内存计数（重启/多 worker 不一致）。
    web_state_dsn: str | None = None
    # auto=有 state_dsn 用 postgres，否则 memory。
    web_rate_limit_backend: RateLimitBackend = "auto"

    # ---------- 会话恢复（阶段 7.3） ----------
    # LangGraph checkpointer DSN，使用 olist_session 账号；连接需带
    # options=-csearch_path=session_state，使未限定表名落到会话 schema。
    # 留空表示未配置跨请求会话恢复，在线入口仍走进程内存（阶段 6 行为）。
    session_dsn: str | None = None
    # 会话过期：某 thread 最新 checkpoint 早于该时长即整线程清理（与内存版 TTL 一致）。
    session_ttl_s: int = 2 * 60 * 60
    # D22 受控演示使用固定查询模板及 PostgreSQL 会话，需要独立签名密钥。
    web_d22_enabled: bool = False
    web_d22_memory_enabled: bool = False
    web_d22_signing_key: SecretStr = SecretStr("")
    web_d22_bindings_path: Path = PROJECT_ROOT / "deploy/demo_customer_bindings.json"
    web_d22_customer_pool_path: Path = PROJECT_ROOT / "data/eval/demo_customers.json"

    # ---------- 可观测性（阶段 7.2） ----------
    # environment / release 同时写入日志、Sentry 与看板，便于区分本地与部署。
    sqlmate_env: str = "dev"
    sqlmate_release: str = "local"
    # 日志输出：json 供采集，text 供本地人读；默认不记录问题全文、SQL 结果行与凭据。
    log_format: Literal["json", "text"] = "json"
    log_level: str = "INFO"
    # Sentry 可选：留空自动禁用，不发起任何上报请求。
    sentry_dsn: str | None = None
    sentry_traces_sample_rate: float = 0.0
    # 成本估算单价（每百万 token）；学校网关免费，默认 0 只统计 token。
    llm_price_input_per_1m: float = 0.0
    llm_price_output_per_1m: float = 0.0
    # 看板接口令牌：留空时任何来源可读（本地）；公网部署必须配置。
    web_metrics_token: str | None = None
    # 是否把请求级指标写入 state 库；无 state_dsn 时自动退化为不落盘。
    web_metrics_enabled: bool = True

    @property
    def cors_origins(self) -> list[str]:
        """去空白、去空串后的 CORS 白名单。"""
        return [origin.strip() for origin in self.web_cors_origins.split(",") if origin.strip()]

    def model_for(self, role: Literal["sql", "fast"] = "sql") -> str:
        """按角色取模型名；fast 未配置时回退到主模型。"""
        if role == "fast" and self.llm_fast_model:
            return self.llm_fast_model
        if not self.llm_model:
            raise ValueError("LLM_MODEL 未配置，请检查 .env")
        return self.llm_model

    def resolve_embedding_api_key(self) -> SecretStr:
        """EMBEDDING_API_KEY 留空时复用 LLM_API_KEY。"""
        if self.embedding_api_key and self.embedding_api_key.get_secret_value():
            return self.embedding_api_key
        return self.llm_api_key


@lru_cache
def get_settings() -> Settings:
    return Settings()
