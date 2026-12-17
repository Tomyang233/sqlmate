"""项目配置：统一从 .env 读取，不把密钥散落在代码里。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"

ThinkingStyle = Literal["chat_template", "dashscope", "none"]
RateLimitBackend = Literal["auto", "memory", "postgres"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        case_sensitive=False,
    )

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
    llm_max_retries: int = 3
    llm_max_tokens: int | None = None
    # 网关支持 seed，评测时尽量固定；不保证绝对确定
    llm_seed: int | None = 42

    # ---------- 向量化 ----------
    embedding_base_url: str | None = None
    embedding_api_key: SecretStr | None = None
    embedding_model: str | None = None
    embedding_dim: int = 4096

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
