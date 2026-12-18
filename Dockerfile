# 后端 API 镜像（阶段 7.1）：uv 锁版本安装，只带运行期依赖
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_LINK_MODE=copy

WORKDIR /app

# 固定 uv 版本，避免构建机与本地解析出不同依赖；Dockerfile 之外不需要 uv
RUN pip install "uv==0.12.16"

# 先只装依赖，改业务代码不会触发依赖层重建
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY sqlmate ./sqlmate
RUN uv sync --frozen --no-dev

ENV PATH="/app/.venv/bin:$PATH"

# 证据页只读挂载运行产物；数据与 .env 不进镜像
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health/live', timeout=3)"

# 2 个 worker：限流 / 预算计数走 PG（WEB_STATE_DSN），多 worker 一致
CMD ["uvicorn", "sqlmate.web.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
