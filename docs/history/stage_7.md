# 阶段 7 · M5 工程化 / 部署

[返回当前状态](../status.md) · [阶段计划](../plan.md) ·
[公网交付口径 D19](../decisions/d19.md) · [会话恢复 D16](../decisions/d16.md) ·
[部署说明](../deployment.md)

阶段 7 已完成（2026-12-18 归档）。7.0 接口与安全、7.1 数据库与部署、7.2 可观测性、
7.3 编排层会话恢复均已落地；验收门 G7 全部达成，演示录屏于 2026-12-17 随部署与 CI
一并完成。本阶段未运行 test，也没有调整模型、prompt、口径、检测 / 修复策略与
EX 计分规则。

本页由 2026-12-18 的状态页归档，测试与实测结果各自对应检查时点，归档时未重新执行
模型调用、评测或浏览器验证。提交范围：`6f64fdb`（工程化、安全与公网交付）、
`22dd2fd`（GHCR 小写路径修复）、`a79ea99`（可观测性、部署、会话恢复与交付前自检）。

## 7.0 接口与安全

- 凭据只由后端环境变量注入，`.env.example` 全占位符，扫描确认源码无硬编码密钥[已验]。
- CORS 收紧为实际方法 / 头白名单；请求体大小上限默认 16KB（超限 413）；全局异常
  处理器与 SSE worker 异常脱敏，响应不回传堆栈、SQL 或敏感配置，详情只写日志[已验]。
- 限流与预算：按 IP + `session_id` 固定窗口限流（超限 429，带 `retry_after`）；
  按 IP 每日 token 预算（超限返回 `budget_exhausted` SSE 事件，不静默重试，成功调用后
  回填实际 token）。计数提供 InMemory（本地单进程）与 PostgreSQL
  （`INSERT ... ON CONFLICT` 原子递增）两种实现，建表脚本
  `db/init/05_rate_limit.sql`（`rate_counters` + 可写角色 `olist_state`）[已验]。
- 在线路径透传沙箱 `statement_timeout_ms` 与 `max_rows`，评测链路不传、默认口径不变[已验]。
- 证据页只读 dev 产物，纳入限流但不计 token 预算[已验]。

## 7.1 数据库与部署

1. **有界连接池** [已验]：新增 `execution/pool.py` 按 DSN 复用进程级连接池，
   `SQLMATE_POOL_MAX_SIZE` 限制并发、`SQLMATE_POOL_ACQUIRE_TIMEOUT_S` 控制获取超时
   （超时转 `connection_error` 不重试）、`SQLMATE_CONNECT_TIMEOUT_S` 控建连；
   `execute_sql` 每次显式 `set_config('statement_timeout', ...)`，池内连接复用不残留
   上一轮超时；限流计数同样走该池。沙箱集成测试（含 `pg_sleep` 超时用例）在真实库通过。
   账号边界由 `tests/unit/test_db_init_roles.py` 锁定：`olist_ro` 只读 + `statement_timeout`，
   `olist_state` 仅 `rate_counters` 可写。
2. **演示裁剪库** [已验]：`scripts/build_demo_db.py` 按时间窗裁剪订单与引用行、
   geolocation 按邮编聚合去重，导入后建索引并写单行 `demo_snapshot`（标识 / 规则 /
   行数 / manifest 哈希）；临时 PG 容器实跑 315,070 行，`probe_snapshot` 识别正确。
   `/api/meta` 返回快照标识，前端顶部横幅明示「演示裁剪」（浏览器实测）；评测入口
   检测到裁剪库直接退出码 2 拒绝运行。
3. **一键启动** [已验]：根 `docker-compose.yml`（include db/ + api + web）、后端
   `Dockerfile`（uv 锁版本、2 worker、健康检查）、前端 `Dockerfile`（Node 20 构建 +
   nginx 静态站与 `/api` 反代）、README 与 `docs/deployment.md`（初始化顺序 /
   健康检查 / 停止 / 证书 / 回滚）。`docker compose config`（根与 prod）通过；
   2026-12-17 在干净数据卷实跑：镜像构建成功、三服务健康、全量导入
   （orders 99,441 / order_items 112,650），`/api/health` 与 `/api/meta` 正常。
4. **CI/CD** [已验；SSH 部署妥协]：CI `50052191325` 中后端 `pytest + pyright`、
   前端类型检查与构建实际通过；CD `50052505184` 中 API / Web 镜像推送 GHCR 成功，
   SSH 配置缺失时警告并跳过部署，整体 success。首次 CD 因 owner 含大写触发 GHCR
   `invalid tag`，`55889a5` 将三处镜像路径统一转小写后通过。`vars.FRONTEND_REPOSITORY`
   与 `FRONTEND_REPO_TOKEN` 已配置；`deploy/rollback.sh` 保留上一版 tag 回滚能力，
   服务器 SSH 部署与回滚未实跑 [妥协]。
5. **Nginx + HTTPS** [妥协]：`deploy/docker-compose.prod.yml` +
   `deploy/nginx/sqlmate.conf.template`（80 跳 HTTPS、TLS 1.2/1.3、HSTS、
   `client_max_body_size 16k`、`/api` 关 `proxy_buffering` / `proxy_cache`、
   读写超时 300s、`X-Accel-Buffering: no`）。SSE 已用本机 nginx 1.18 实链路验证，
   公网域名 + 证书链路不再作为交付项。
6. **公网只读证据页** [已验]：`scripts/export_evidence.py` 与前端本地 JSON 回退落地；
   发布到 Cloudflare Pages `https://sqlmate-evidence.pages.dev`（4 个 dev run，
   快照 `generated_at` 2026-12-17T15:06:48+08:00）。headless Chrome 实测 DOM 含边界
   声明、指标卡、配对比较与 3 个 dev 演示样本，`/api` 请求数为 0。
7. **交互 Demo 隧道** [已验]：`cloudflared` HTTP/2 临时隧道下页面可打开、SSE 首事件
   <1s，提问 → 澄清 → 恢复 → 24 行结果 → 折线图全链路通过。演示窗口结束后隧道关闭
   （原地址返回 530）、`docker compose down` 完成，数据卷 `sqlmate_pgdata` 保留，
   下次 `docker compose up -d` 可直接复用。

### 发布工作流修复与远程验收

2026-12-29 · 阶段 7.1 补充归档。远程结果依据维护者回传的 GitHub Actions 日志和验收脚本输出。

- [已验] `840a933` 修复干净检出时 3 个 RAG 配对报告测试找不到 v1 参考产物的问题。测试夹具在临时目录生成参考配置，干净快照专项 13 项通过，[CI 52435012287](https://github.com/Tomyang233/sqlmate/actions/runs/52435012287) 后端检查通过。
- [已验] 前端独立 CI `457883717` 已启用，核查时最近三次 main 推送均通过。`57cf6b9` 将后端仓的跨仓检查改为仅在配置 `FRONTEND_REPOSITORY` 时运行，升级到 checkout v6、setup-uv v7、setup-node v6。远程 CI 通过，Node.js 20 弃用和前端仓未配置警告均已消除。
- [已验] GHCR 拒绝写入 API 镜像（`permission_denied: write_package`）。为 `Tomyang233/sqlmate` 配置该包的 Actions Write 权限后，[CD 52437410602](https://github.com/Tomyang233/sqlmate/actions/runs/52437410602) 重跑成功，发布了 API 镜像，跳过 Web 镜像和 SSH 部署。该轮仍有 Node.js 20 弃用和 SSH 配置不完整警告。
- [已验] `fe22c27` 将 CD 升级到 checkout v6、setup-buildx-action v4、login-action v4、build-push-action v7。手动发布时默认关闭 SSH。仅发布 API 时保留 Web 镜像和容器，回滚按实际记录的镜像执行。前端发布失败会阻止 SSH 部署。
- [已验] 本地使用项目虚拟环境、独立测试目录、10 ms 事件循环轮询上限和 0.2 秒连接池等待上限，避开本机 socketpair 发送限制。两次 CI 修复各有 1153 项通过。CD 修复后 1156 项通过，含 3 项模拟发布与回滚测试。各轮均有 28 项条件跳过、1 条依赖弃用警告，Pyright 0 错误、0 警告。
- [已验] 最终验收提交 [`fe22c2781e0813b1f43c09cb8b6af9440f73e4f0`](https://github.com/Tomyang233/sqlmate/commit/fe22c2781e0813b1f43c09cb8b6af9440f73e4f0) 的 [CI 52441607832](https://github.com/Tomyang233/sqlmate/actions/runs/52441607832) 和手动 CD 均通过。API 镜像成功推送至 GHCR，`deploy_ssh=false`，SSH 任务按预期跳过。此前两条 CD 警告均未再出现。维护者回传的最终摘要未列出本轮 CD 运行编号。
- [妥协] 生产服务器 SSH 部署和回滚尚未实测。远程验收仅覆盖镜像发布与 SSH 跳过路径，生产服务更新、健康检查及回滚恢复仍待实机验证。操作见[服务器更新与回滚](../deployment.md#服务器更新与回滚)。

## 7.2 可观测性

1. **结构化日志 + request_id** [已验等价于单测 / 本地接口]：新增
   `sqlmate/observability/`（context / logging / middleware / sentry / metrics /
   summary）。最外层中间件生成或复用来访 `X-Request-ID` 并回写响应头，同一
   `request_id` 关联 `session_id`、路由、状态码、延迟、错误码、澄清 / 修复轮次与
   分模型 token；默认 JSON 一行一条，统一脱敏密钥、DSN 密码与 Bearer token，
   不记录问题全文、SQL 或结果行；评测 `runner` 不导入该包。
2. **Sentry**：`SENTRY_DSN` 留空自动禁用；启用时按 `SQLMATE_ENV` / `SQLMATE_RELEASE`
   区分 environment / release，中间件打 `request_id` tag，`before_send` 丢弃请求体、
   headers、cookies、query string 与 breadcrumbs。前端 `@sentry/react` 同样可选
   （`VITE_SENTRY_DSN`），请求统一带 `X-Request-ID`。真实 DSN 未接入上报（无账号），
   以假 event 单测覆盖脱敏与 tag 路径 [妥协]。
3. **成本与运行看板**：`db/init/06_web_metrics.sql` 建 `web_request_metrics` /
   `web_llm_usage`（`olist_state` 仅 SELECT/INSERT）；请求级指标由中间件写
   `WEB_STATE_DSN`，无状态库时退化为只写日志。`GET /api/metrics/summary?days=7`
   （公网需 `WEB_METRICS_TOKEN`）与 `scripts/metrics_report.py` 输出请求量、P95、
   限流 / 预算拦截、`llm_error`、分模型 token 与估算成本，并按天与 `rate_counters`
   预算计数对账；估算单价默认 0（学校网关免费）。
4. **存活 / 就绪**：`/api/health/live` 只证明进程存活；`/api/health/ready` 检查业务库
   `SELECT 1`、限流 / 指标存储读探针与证据目录，任一硬门槛失败返回 503，不调用模型、
   不执行用户 SQL。容器 `HEALTHCHECK` 已切到 live，旧 `/api/health` 保留兼容。

验证：全量 pytest（741 passed / 19 skipped）与 pyright strict（0 错误）通过，
前端 `tsc --noEmit` + `vite build` 通过；中间件、脱敏、看板聚合与就绪探针均有单测覆盖。

### 指标表补建与远程验收

- [已验] `7f36854` 增加[已有卷补建与写入验证脚本](../../scripts/verify_web_metrics_tables.py)。`248f8ac` 记录真实部署卷上的 `web_request_metrics` 和 `web_llm_usage` 已补齐并验证可写，测试行已清理。同卷运行 `scripts/metrics_report.py` 聚合通过。
- [已验] 在 `1e3fa21` 本地复现验证脚本的 Pyright 类型错误。`193678c` 将报告类型补全为 `dict[str, Any]`。沿用阶段 7.1 的本地测试设置，Pyright 0 错误、0 警告，完整 pytest 1156 通过、28 跳过、1 条依赖弃用告警。
- [已验] 据维护者回传，`193678c` 的 [CI 52458591703](https://github.com/Tomyang233/sqlmate/actions/runs/52458591703) 通过，Pyright 0 错误，pytest 1156 通过、28 跳过、1 条弃用告警。此轮未验收生产 SSH 部署或回滚。

## 7.3 编排层会话恢复

1. `langgraph==1.2.25` 与 `langgraph-checkpoint-postgres` 写入 `pyproject.toml` 并锁版本，
   `tests/unit/test_dependencies.py` 守住直接依赖声明。
2. `agent/clarify/loop.py` 拆成 `run_first_turn` + `continue_after_choice`；恢复路径可跳过
   检测与 turn 1 生成，单请求回调式行为与轨迹不变。
3. checkpointer 落 PG：`db/init/07_session_state.sql` 建独立 schema `session_state`
   （对应上游 MIGRATIONS v0..v9 并登记版本）与 `olist_session` 账号（仅会话表 DML）；
   新增 `SESSION_DSN` / `SESSION_TTL_S`（默认 7200）。`PostgresSaver.setup()` 的
   `CREATE TABLE IF NOT EXISTS` 需要 schema CREATE 权限，故运行时不调 setup、只校验
   迁移版本；过期清理由 `prune_expired_sessions` 按 thread 最新 checkpoint 判定并
   整线程删除，启动清理 + 请求侧 600s 节流。
4. `sqlmate/orchestration/`（state / graph / checkpointer）：节点 1:1 包装澄清内核，
   `interrupt` / `Command(resume=option_id)` 承接作答，恢复后结果与单请求路径
   `to_dict()` 完全一致；`tests/unit/test_orchestration_boundaries.py` 以 AST 扫描守住
   「evaluation / agent 不得导入图编排」。
5. 在线入口替换：`sqlmate/web/session_graph.py` 在配置 `SESSION_DSN` 时接管
   `/api/ask` / `/api/answer`（`session_id` → `thread_id`，作答走 `Command(resume=...)`）；
   未知 / 过期会话、槽位不符、非法选项返回 `session_not_found` / `slot_mismatch` /
   `invalid_option` 结构化错误，且不静默新建会话；未配置时仍走 `SessionStore`，两条路径
   共用同一套 SSE 契约，即双实现 A/B 的对照侧。同步接上启动清理、请求侧节流清理与
   `/api/health/ready` 的会话库探针、`/api/health` 的 `session_backend`。
6. 双实现 A/B [方向证据]：`scripts/orchestration_ab.py` 仅收 `--split dev`，脚本化作答
   （固定协议默认项）、不读 gold、不算 EX。产物 `artifacts/ab/20261218T184813_ab_dev3.json`
   与 `20261218T185020_ab_ambiguous3.json`：ambiguous 3 条等价性 / 恢复正确率 /
   首轮复用率均 100%，token 两侧相同（13909 = 13909）；clear 3 条等价性 100%，
   token 6883 = 6883。样本量小且含首次调用暖机（P95 受单条 60s+ 冷启动拉高），
   只作方向证据，不用于 EX。
7. 跨进程恢复实测 [已验]：`uvicorn --workers 2` 下 `/api/ask` 拿到待澄清载荷 →
   停服重启 → `/api/answer` 续答成功（`final_turn=2`、`terminated_reason=clarified`、
   结果 1 行、无错误）；同一进程内再走一轮亦通过。两次请求由不同 worker 处理，
   状态均来自会话库。
8. 验证：全量 pytest 799 passed / 2 skipped、pyright 0 错误、前端 vitest 8 passed；
   真实 PG 集成测试通过（跨连接恢复、过期清理、`olist_session` 无法读业务表或写
   `rate_counters`）。交付前自检 `scripts/preflight.py` 接入 README / AGENTS 快速命令，
   覆盖沙箱只读、计数器往返、会话库迁移版本与模型配置，输出对 DSN 口令脱敏。

## 决策与边界

- [D16](../decisions/d16.md)：LangGraph 只进在线服务层，由进程外 checkpointer 承接状态；
  评测 `runner` 保持自研轻量、永不经过 graph，在线结果不得替代 EX。
- [D19](../decisions/d19.md)：公网交付按「只读证据页静态托管 + README 一键启动 +
  面试窗口临时隧道 + 录屏」验收，不购买域名、不做长期在线服务；固定域名与证书降为可选。
  Nginx 反代与 SSE 关缓冲保留，同一份模板供本地与隧道链路复用。
- 接口契约文档（端点表 / SSE 事件表 / 错误码 / 会话状态机、事件常量与快照测试）
  不在 7.3 冻结，移交阶段 8.1；归档时 `/docs` 只有请求体 schema，响应与 SSE 无声明。

## 验收门 G7 结果

- [已验] 公网 HTTPS 只读证据页可直接点开（边界声明、指标卡 run_id / 样本量、配对比较、
  dev 演示样本，不调模型、不重跑沙箱、不含 test）；「提问 → 流式 → 澄清 → 恢复 → SQL →
  结果表 → 图表」在本地一键启动与面试窗口临时隧道地址上各跑通一次。
- [已验] 演示录屏于 2026-12-17 完成，覆盖「提问 → 流式 → 澄清 → 恢复 → SQL → 结果表 →
  图表」。文件不入仓库，[README](../../README.md) 已补充 [Release 录屏链接](https://github.com/Tomyang233/sqlmate/releases/download/demo-v1/demo.mp4)。
- [已验] 干净环境按 README 一键启动、CI 全部通过、仓库与前端产物无凭据；跨域拒绝、
  限流与每日预算拦截实测生效；数据库无公网端口；所有 SQL 仍经沙箱且超时不产生无界重试。
- [已验] 同一待澄清会话在刷新、服务重启和至少 2 个 worker 下均可恢复，续答不重复首轮
  模型调用；非法恢复有明确错误。
- [已验（本地 / 单测）] 日志、Sentry（假 event）与成本看板能通过 `request_id` 定位同一次
  请求，且不泄露凭据、问题全文或结果行；真实 Sentry DSN 未接入。
- [已验] `runner` 不经过 graph；沿用阶段 5 的模型、seed、温度与全量数据快照复跑 dev140，
  EX 保持 123/140（87.86%）；test 未运行。

## 归档时的问题与验证限制

- [已验] 后续状态记录补充，镜像构建曾受 ghcr.io 不可达和 Docker Hub 限流影响，
  2026-12-17 已实跑通过。当时升级需同步 `Dockerfile` 的 uv 版本固定值 `0.12.16`。
  前端因 Sentry 与 ECharts 超过 Vite 500 KB 提示阈值。

1. [已验] README 已列出录屏链接。面试前按需检查下载可用性并单独保存副本。
2. [妥协] 公网常驻内容仅限只读证据页。为减少长期暴露风险，交互 Demo 只在面试前后按需开启临时隧道，结束后关闭。
   隧道地址（`*.trycloudflare.com`）每次重启变化，固定域名不作验收前提（D19）。
3. 证据页静态快照由 `scripts/export_evidence.py` 导出到前端 `public/evidence/`
   （已 gitignore），不会自动更新；新 run 落地后需重新导出、构建并
   `npx wrangler pages deploy dist --project-name sqlmate-evidence` 重新发布。
4. [妥协] 如开放公网看板，须配置 `WEB_METRICS_TOKEN`。真实错误上报按需配置后端 `SENTRY_DSN` 与前端 `VITE_SENTRY_DSN`，留空禁用。
   根 Compose 已把限流切到 PG（`WEB_STATE_DSN`），本地 `uvicorn` 直跑时仍需自行配置。
5. [已验] 真实部署卷已完成[指标表补建与远程验收](#指标表补建与远程验收)。其他已有卷缺表时可用同一脚本补建，无需删除数据卷。
6. `/api/health/ready` 的业务库探针复用连接池建连 / 获取超时（默认 5s 量级），数据库
   完全不可达时单次探针可能耗时数秒；容器自身健康检查用 live，不受影响。
7. SSH 部署与回滚未实跑 [妥协]；生产镜像从 GHCR 拉取（`API_IMAGE` / `WEB_IMAGE`），
   根 compose 仍保留 `build:`，发布时以 `.env` 镜像变量为准，不混用两种来源。
8. 长期对外服务前仍需修改 `olist_ro` / `olist_state` / `olist_session` 初始密码、
   收敛 CORS 精确域名。
9. 本地数据卷口令：`db/init` 用占位符建三个账号，若 `.env` 已配真实口令，`down -v`
   重建卷后需管理员 `ALTER ROLE ... PASSWORD` 同步，否则沙箱全部 `connection_error`、
   图入口 `SESSION_DSN` 认证失败；2026-12-18 已同步 `olist_ro`，smoke 10/10 EX。
10. 会话 UI 的澄清续跑：内存实现（未配置 `SESSION_DSN`）仍复用检测结论但会重跑基线生成
    （多一次模型调用）；配置 `SESSION_DSN` 的图入口由 `interrupt()` /
    `Command(resume=...)` 承接，恢复实测不重跑首轮、token 与单请求路径相同。
11. 本页按状态页与提交记录归档，未在归档时重跑测试、评测或浏览器验证；各数字对应
    各自检查时点。

## 原阶段清单与验收门（自 plan.md 迁入，2026-12-18）

#### 7.0 接口与安全

- 凭据只由后端环境变量注入；CORS 精确白名单，统一请求大小与超时，结构化错误不回传
  堆栈或敏感配置
- 按 IP + `session_id` 限流并设每日 token 预算；多 worker 下计数一致
- SQL 只经 `execute_sql`；只读库与 `olist_ro`，保留超时、行数上限与表白名单；数据库
  端口不暴露公网
- 证据页只读已有产物，公网入口不触发模型重算、沙箱重跑或 test 展示

#### 7.1 数据库与部署

- PG 有界连接池，连接与获取超时；只读账号与会话可写账号分离
- 云端 DB 可裁剪并明示「演示裁剪、评测全量」，记录快照标识；裁剪库不用于 EX 结论
- README、环境变量示例、Compose 与初始化脚本；干净环境一键启动、健康检查、停止命令
- CI 覆盖 `pytest`、Pyright、前端类型检查与构建；CD 仅 CI 通过后发布并保留回滚
- Nginx 反代与 SSE 关缓冲实链路验证
- 公网只读证据页：静态快照 + HTTPS 托管，标注 run_id 与生成时间，不含 test 与
  `candidate_sqls`
- 交互 Demo 用 `cloudflared` 临时隧道，只按面试窗口开启；固定域名为可选

#### 7.2 可观测性

- 结构化日志以 `request_id` 关联会话、路由、状态码、延迟、错误码与轮次；不记录凭据、
  问题全文与结果行；Sentry 区分 environment / release 并脱敏
- 成本与运行看板覆盖请求量、P95、限流 / 预算拦截、`llm_error`、分模型 token 与估算成本，
  每日消耗可与预算计数核对
- 存活 / 就绪检查覆盖 API、业务库与会话存储，健康检查不调用 LLM、不产生费用

#### 7.3 编排层会话恢复

- `langgraph` 写入直接依赖并锁版本；`session_id` 映射 `thread_id`，追问用 `interrupt()` /
  `Command(resume=option_id)`；非法恢复返回结构化错误，不静默新建会话
- checkpointer 落 PostgreSQL，独立可写账号；注明空卷初始化要求，定义过期与清理策略
- graph 节点 1:1 包装 `run_turn` / `detect_ambiguity` / `run_repair`；守住 `runner` 不导入图编排
- 刷新、重启与至少 2 个 worker 下可恢复待澄清槽位、固定选项与当前轮次；恢复不重跑首轮、
  不重复计费
- 双实现 A/B 只用 dev 与脚本化作答，记录依赖版本、样本量、恢复正确率、等价性、P95 与
  token；graph 结果不作为 EX 依据

**验收门 G7**

- 公网 HTTPS 只读证据页可直接点开；交互链路在本地一键启动与临时隧道各跑通一次，并留录屏
- 干净环境按 README 一键启动、CI 全通过、无凭据；跨域拒绝、限流与预算拦截实测生效；
  数据库无公网端口；SQL 经沙箱且超时无无界重试
- 同一待澄清会话在刷新、重启与 2 worker 下可恢复，续答不重复首轮模型调用；非法恢复有明确错误
- 日志、Sentry 与成本看板能通过 `request_id` 定位同一次请求，且不泄露凭据、问题全文或结果行
- `runner` 不经过 graph；沿用阶段 5 配置复跑 dev140，EX 保持 123/140（87.86%）；
  `llm_error` 按既有协议处理；test 未运行

**易错点**

- 把 graph 接入 `runner` 或用在线 graph 结果替代 EX
- checkpointer、限流或预算仍存进程内存，或 `resume` 后重跑首轮生成 / 检测
- 会话表复用 `olist_ro`，破坏账号边界
- 只验证本地 SSE，忽略 Nginx 默认缓冲或超时
- 用云端裁剪库跑评测，或用 test 做 A/B
- 把固定域名 / 长期在线服务当成 G7 前提
- 用录屏替代公网证据页，或只给地址不给可跑的交互
