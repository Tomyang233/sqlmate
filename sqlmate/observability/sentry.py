"""Sentry 接入（阶段 7.2）。

``SENTRY_DSN`` 留空时自动禁用，不发起任何网络请求（本地 / 评测环境默认如此）。
启用时：

- ``environment`` / ``release`` 取 ``SQLMATE_ENV`` / ``SQLMATE_RELEASE``；
- 中间件为每次请求打 ``request_id`` tag，与日志、指标同一标识；
- ``before_send`` 复用 :func:`sqlmate.observability.logging.scrub`，并丢弃请求体、
  headers、cookies、query string 与 breadcrumbs，避免上报问题全文或凭据。

前端使用 ``@sentry/react``，同样以 request_id 关联；前后端各自独立上报。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlmate.settings import Settings

from .logging import scrub

logger = logging.getLogger("sqlmate.sentry")

_initialized = False


def scrub_event(event: dict[str, Any], hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """上报前清理敏感字段；纯函数，便于单测不依赖网络。"""
    del hint  # 仅为满足 before_send 签名，未使用
    request = event.get("request")
    if isinstance(request, dict):
        for key in ("data", "headers", "cookies", "query_string", "env", "cookies"):
            request.pop(key, None)
        url = request.get("url")
        if isinstance(url, str):
            request["url"] = url.split("?", 1)[0]
    for key in ("message", "culprit", "transaction"):
        value = event.get(key)
        if isinstance(value, str):
            event[key] = scrub(value)
    exception = event.get("exception")
    if isinstance(exception, dict):
        values = exception.get("values")
        if isinstance(values, list):
            for item in values:
                if isinstance(item, dict) and isinstance(item.get("value"), str):
                    item["value"] = scrub(item["value"])
    event.pop("breadcrumbs", None)
    user = event.get("user")
    if isinstance(user, dict):
        for key in list(user):
            if key != "id":
                user.pop(key, None)
    return event


def init_sentry(settings: Settings) -> bool:
    """按配置初始化 Sentry；返回是否启用。已初始化时重复调用直接返回 True。"""
    global _initialized
    if _initialized:
        return True
    dsn = (settings.sentry_dsn or "").strip()
    if not dsn:
        logger.info("sentry disabled: SENTRY_DSN 未配置")
        return False
    try:
        import sentry_sdk
        from sentry_sdk.integrations.fastapi import FastApiIntegration
        from sentry_sdk.integrations.starlette import StarletteIntegration
    except ImportError:
        logger.exception("sentry disabled: sentry-sdk 未安装")
        return False
    try:
        sentry_sdk.init(
            dsn=dsn,
            environment=settings.sqlmate_env,
            release=settings.sqlmate_release,
            traces_sample_rate=settings.sentry_traces_sample_rate,
            before_send=scrub_event,  # type: ignore[arg-type]
            integrations=[StarletteIntegration(), FastApiIntegration()],
        )
    except Exception:
        logger.exception("sentry init failed: 已跳过上报")
        return False
    _initialized = True
    logger.info(
        "sentry enabled environment=%s release=%s",
        settings.sqlmate_env,
        settings.sqlmate_release,
    )
    return True


def is_enabled() -> bool:
    return _initialized


def tag_request_id(request_id: str) -> None:
    """给当前 Sentry scope 打 request_id；未启用时是空操作。"""
    if not _initialized:
        return
    try:
        import sentry_sdk

        sentry_sdk.set_tag("request_id", request_id)
    except Exception:
        logger.debug("sentry tag failed", exc_info=True)
