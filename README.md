# SQLMate · Olist 中文 Text-to-SQL Agent

在 Olist 巴西电商公开数据集上用中文提问，系统生成 SQL、在只读沙箱执行，并把结果画成表 / 图；
遇到口径歧义会先追问。评测链路可通过 `--repair` 启用 SQL 自修复，证据页展示已落盘的评测结果。

## 能力与边界

- 会话页 `#/chat`：提问 → 流式进度 → 澄清 → SQL → 结果表 → 图表。默认使用进程内会话，
  配置 `SESSION_DSN` 后支持 PostgreSQL 会话恢复。
- 能力证据页 `#/evidence`：只读 `artifacts/runs/` 的 dev 运行产物，不调模型、不重跑沙箱；
  误追问率、澄清 / 修复 / 归因指标都带 run_id 与样本量。
- 只回答 Olist 数据集范围内的问题；SQL 与结论由模型生成，可能有误，不作为业务结论。
- v2 增加可选的业务知识检索、工具规划和跨会话 Memory。RAG 可通过 `KNOWLEDGE_ENABLED` 启用，
  Planning 和 Memory 默认关闭。验收结论见 [v2 计划](docs/v2-plan.md)及其历史归档。
- `test` 切分封存，只允许最终版跑一次；**公开仓库不含 test，dev 集为 `data/eval/dev.json`（140 条）**，
  test 67 条已移到仓库外只读副本，不入库、不参与 few-shot 与调参；证据页与演示只用 dev 样本。
- 演示录屏（2026-12-17 录制，82 秒，文件不入仓库）：[Release 资产](https://github.com/Tomyang233/sqlmate/releases/download/demo-v1/demo.mp4)；
  两题演示提问 → 澄清 → SQL → 表格 → 图表，输入过程 4 倍速、结果展示原速，无凭据、无 test 样本。

## 目录

```text
sqlmate/            # 后端：生成 / 澄清 / 修复 / 沙箱 / 评测 / Web API
  execution/        #   只读 SQL 沙箱、有界连接池、快照标识
  web/              #   FastAPI 入口、SSE、限流与预算、证据聚合
  evaluation/       #   评测 runner、裁决层、汇总
db/                 # Docker Compose 与初始化 SQL（建表 / 导入 / 索引 / 账号 / 限流表）
deploy/             # 生产反代：Nginx HTTPS、prod compose
docs/               # 计划、状态、架构、决策与部署手册
scripts/            # 一次性脚本：数据规范化、评测比较、演示库构建
tests/              # 单元 + 集成测试
data/               # 原始快照（只读、不提交 CSV）与派生数据
artifacts/runs/     # 实验产物（不提交，证据页只读它）
```

前端在独立仓库，与本仓并列 checkout：

```text
workspace/
  sqlmate/            # 本仓
  sqlmate_frontend/   # React + TS + Vite（Node 20+）
```

## 快速开始（Docker 一键启动）

前置：Docker 24+、Docker Compose v2.20+（用到 `include`）、`uv`，以及并列 checkout 的前端仓。

首次使用空数据卷时，先另行获取 Olist 原始快照的 9 个 CSV，放入 `data/raw/`。
文件名、行数和 SHA-256 见[数据快照清单](data/manifest.md)。在仓库根目录生成派生数据：

```bash
uv run python scripts/normalize_olist.py     # 生成 data/derived/
```

```bash
cp .env.example .env          # 填 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL
docker compose up -d --build  # 依次启动 postgres → api → web
docker compose ps             # 三个服务都应是 healthy / running
curl -s localhost:8080/api/health/live   # 存活；就绪用 /api/health/ready
uv run python scripts/preflight.py       # 交付前自检：沙箱只读、计数器、会话库与模型配置
```

- 会话页：<http://localhost:8080/#/chat>；能力证据页：<http://localhost:8080/#/evidence>
- 停止：`docker compose down`；连数据一起删：`docker compose down -v`（**只在需要重新导入时用**）

初始化顺序（`db/init/` 按文件名执行，只在数据卷为空时跑）：

- `01–03` 建表、导入 CSV、建索引与外键。
- `04–06` 创建只读账号、限流与指标表。
- `07–10` 创建会话库、知识索引、偏好与 D22 演示会话表。

已有数据卷不会自动执行新增脚本。迁移与权限说明见 [数据说明](docs/data.md)，
验证方法见 [隔离迁移验收](db/migration-test/README.md)。

`02_load.sql` 读取 `data/raw/` 与 `data/derived/`（派生城市列由 `scripts/normalize_olist.py` 生成）；
两个目录都以只读方式挂进数据库容器。首次导入约 155 万行，`docker compose ps` 显示 healthy 后即可用。

## 本地开发（不用容器跑 API / 前端）

```bash
uv sync                                     # 后端依赖（uv 锁版本）
uv run uvicorn sqlmate.web.app:app --port 8000

cd ../sqlmate_frontend && source ~/.nvm/nvm.sh && nvm use 20
npm ci && npm run dev -- --port 5173        # Vite 代理 /api 到 8000
```

数据库可单独用 `cd db && docker compose up -d`（与根 compose 二选一，别同时起，端口与容器名会冲突）。

## 环境变量

应用从环境变量或 `.env` 读取配置，**真实密钥只进后端**，不写入前端、日志、实验产物与仓库。
`.env.example` 只有占位符；`.env` 不要提交，建议 `chmod 400`。

| 变量 | 说明 |
|---|---|
| `SQLMATE_DSN` | 沙箱只读账号连接串（`olist_ro`） |
| `SQLMATE_POOL_MAX_SIZE` / `SQLMATE_POOL_ACQUIRE_TIMEOUT_S` | 有界连接池上限与获取超时 |
| `LLM_*` | 模型网关、密钥、模型名、温度、seed |
| `WEB_CORS_ORIGINS` | 允许跨域的前端来源，精确白名单，禁止 `*` |
| `WEB_TRUST_PROXY` | 反代后设为 `true`，按 `X-Forwarded-For` 取真实 IP |
| `WEB_RATE_LIMIT_PER_MINUTE` / `WEB_DAILY_TOKEN_BUDGET` | 按 IP 限流与每日 token 预算 |
| `WEB_STATE_DSN` | 限流 / 预算计数库（可写账号 `olist_state`），多 worker 一致 |
| `SESSION_DSN` | PostgreSQL 会话库（`olist_session`），需带 `session_state` 搜索路径 |
| `KNOWLEDGE_ENABLED` / `EMBEDDING_*` / `SQLMATE_KNOWLEDGE_DSN` | 在线 RAG 开关、向量服务与知识库配置 |
| `PLANNING_ENABLED` | 在线 Planning 开关，默认关闭 |
| `WEB_D22_ENABLED` / `WEB_D22_SIGNING_KEY` | 受控演示开关与独立签名密钥 |
| `WEB_D22_MEMORY_ENABLED` | 已授权查询的偏好复用开关，默认关闭 |
| `WEB_SANDBOX_TIMEOUT_MS` / `WEB_SANDBOX_MAX_ROWS` | 在线沙箱超时与行数上限（评测另有默认值） |

Compose 中连接数据库使用主机名 `postgres`。API 的沙箱与限流连接分别由
`SQLMATE_CONTAINER_DSN`、`WEB_STATE_CONTAINER_DSN` 覆盖。
启用 D22 还需配置 `SESSION_DSN`、签名密钥及绑定文件，详见 [Web 演示接入](docs/architecture/memory-preferences.md#web-演示接入)。

## 评测

```bash
uv run pytest                                                  # 全部测试
uv run python -m sqlmate.evaluation.cli --file data/eval/dev.json --split dev --stage m1 --business-semantics
uv run python -m sqlmate.evaluation.cli --file data/eval/dev.json --split dev --stage m2 --business-semantics --clarify
uv run python scripts/compare_runs.py <run_a> <run_b>          # 配对比较与置信区间
```

- 不带 `--split` 且数据集含 test 时直接拒绝运行；`test` 只在最终版显式传一次。
- 所有 SQL（含 gold）只经 `sqlmate.execution.sandbox.execute_sql`，失败结果按裁决层口径判定。
- 运行产物落在 `artifacts/runs/<run_id>/`，并自动更新 `artifacts/runs/index.md`。
- v2 专项配对口径与结果见 [RAG 历史](docs/history/v2_1.md)、
  [Planning 历史](docs/history/v2_2.md)和 [Memory 配对评测](docs/evaluations/memory-pair.md)。

测试默认不读 `.env`（`tests/conftest.py` 置 `SQLMATE_SKIP_DOTENV=1`），单测只用默认值；
集成测试需显式注入 DSN，未注入即跳过：

```bash
SQLMATE_DSN='postgresql://olist_ro:<pw>@127.0.0.1:5432/olist' uv run pytest tests/integration
SQLMATE_KNOWLEDGE_TEST_DSN=postgresql://... uv run pytest tests/integration/test_knowledge_index.py
```

测试临时结果写入 `.pytest-tmp/current`，每次运行会清空该目录。并行运行时用
`--basetemp=.pytest-tmp/<独立运行名>` 指定各自目录；pytest 缓存位于 `.pytest_cache/`。

应用正常启动逻辑不变：未置 `SQLMATE_SKIP_DOTENV` 时仍从 `.env` 加载。

## 复现顺序（交付核对）

前置：`uv sync` 完成；Docker 24+ / Compose v2.20+；并列 checkout 前端仓（Node 20+）；
`.env` 由 `.env.example` 复制并填入真实值（模型三项 + 两个 DSN，占位符不生效）。
数据卷为空时先按快速开始准备原始快照并生成派生数据。已有数据卷需核对数据库角色口令与连接配置一致。
就绪要求业务库、限流与预算存储以及适用的会话恢复存储可用。证据目录状态单独上报。

```bash
# 1. 一键启动：postgres → api → web
docker compose up -d --build
curl -fsS localhost:8080/api/health/ready      # 就绪时返回 HTTP 200

# 2. 交付前自检：沙箱只读、计数器、会话库与模型配置（不调模型、不写业务数据）
uv run python scripts/preflight.py

# 3. smoke 10 条：确认链路与 EX 未退化（默认 data/eval/smoke.json）
uv run python -m sqlmate.evaluation.cli

# 4. dev 140：最终交付配置（业务口径 + 澄清 + 自修复），产物落 artifacts/runs/<run_id>/
uv run python -m sqlmate.evaluation.cli --file data/eval/dev.json --split dev --stage m2m3 \
    --business-semantics --clarify --repair

# 5. 报告：单 run 指标 + EX / 执行率 / 延迟的 95% bootstrap 区间
uv run python scripts/report_run.py artifacts/runs/<run_id> --ci
```

test 67 条已按 `v1.0-final` 跑过一次并封存，**不要重跑**；核对时使用留存产物复算，见
[最终评测报告](docs/evaluations/final-report.md#复算已有产物)。Git 忽略本地 `artifacts/runs/`，
干净克隆先下载 [dev 产物包](https://github.com/Tomyang233/sqlmate/releases/download/artifacts-dev-v1/artifacts-dev-v1.tar.gz)
（sha256 `77993c7d73f4326b614bc3b4f3fc4f15f5615dc5c5cfaebb5183340eeb19b4eb`，386 KB），
在仓库根 `tar -xzf artifacts-dev-v1.tar.gz` 解出 5 个 dev run；test 逐题记录只保留在授权环境。
v2.2 Planning 的 v6 复验与资格 smoke 产物另以 [dev 产物包 artifacts-dev-v2.2-v6](https://github.com/Tomyang233/sqlmate/releases/download/artifacts-dev-v2.2-v6/artifacts-dev-v2.2-v6.tar.gz)
分发（sha256 `cb54ab725337fc0e137f18cd639f8b7f11099bce4ce3fc1a2a387b9eae1606cc`，197 KB），
解出 `artifacts/runs/v2-planning-retest-v6/` 与 `artifacts/runs/v2-planning-qualify-smoke-20261228-v9/`，
可据此核对 [v6 冻结清单](docs/evaluations/planning-retest-v6.json) 的配对 ID 与资格 smoke 哈希。

## 演示数据与全量数据

云端 Demo 用裁剪库降低体积（geolocation 去重、限制订单时间范围），构建方式：

```bash
uv run python scripts/build_demo_db.py --dry-run      # 先看裁剪后行数
uv run python scripts/build_demo_db.py --target-dsn "postgresql://..."
```

- 裁剪库带 `demo_snapshot` 元信息表，页面顶部会明示「演示裁剪」，`/api/meta` 同步返回快照标识。
- **裁剪库不得用于 dev / test 的 EX 结论**：评测入口检测到 `demo_snapshot` 会直接拒绝运行。
- 评测必须使用全量快照，快照行数与 sha256 见 `data/manifest.md`。

## 部署

公网只托管只读证据页（静态快照 + 平台子域，自带 HTTPS）；交互 Demo 走本地一键启动或面试窗口的
临时隧道（`cloudflared`），固定域名与证书可选。反代配置、SSE 关缓冲、健康检查、回滚与演练命令见
[docs/deployment.md](docs/deployment.md)，口径见 [D19](docs/decisions/d19.md)。

- 公网证据页：<https://sqlmate-evidence.pages.dev>（只读 dev 快照，不含 test；快照过期需重新导出）
- 更新快照：`uv run python scripts/export_evidence.py` → 前端 `VITE_EVIDENCE_STATIC=1 npm run build`
  → `npx wrangler pages deploy dist --project-name sqlmate-evidence`

## 安全基线

- 凭据只由后端环境变量注入；仓库与镜像内不含 `.env`、数据 CSV 与实验产物。
- 数据库端口只绑 `127.0.0.1`；沙箱使用只读账号 `olist_ro`（`statement_timeout` + 只读事务）。
- 请求体上限 16KB；超限 413；未处理异常只回通用 500，不回传堆栈与配置。
- 按 IP + `session_id` 每分钟限流、按 IP 每日 token 预算，超限 429 或 `budget_exhausted`，不静默重试。

## 文档入口

- [当前状态与下一步](docs/status.md) · [阶段计划](docs/plan.md) · [架构](docs/architecture.md)
- [v2 计划](docs/v2-plan.md) · [v2.3 Memory 历史](docs/history/v2_3.md)
- [在线 API 契约](docs/architecture/api-contract.md)（端点 / SSE 事件 / 错误码 / 会话状态机）
- [数据与数据库](docs/data.md) · [评测协议](docs/evaluation.md) · [部署手册](docs/deployment.md)
- [决策记录](docs/decisions.md) · [AI 协作工作流](docs/ai-dev-workflow.md)
