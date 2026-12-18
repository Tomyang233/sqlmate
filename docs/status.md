# 当前状态

> 更新于 2026-12-18。只保留当前结论、阻塞和下一步；执行经过见阶段历史。

## 当前事项

阶段 0–6 已完成；阶段 7.0 接口与安全、7.1 数据库与部署的前五项、7.2 可观测性已落地，
7.1 的 CI 实跑与 G7 录屏仍待落地（[D19](decisions/d19.md)）。
阶段 6 · M4 可视化通过验收门 G6：会话页完成
「问 → 流式 → SQL → 表 → 图」，6.1 的一句话结论与表列溯源、6.2 能力证据页均已落地。
证据页首屏是吸顶、不可折叠的边界声明，默认 3 块（我理解的问题 / 需要你确认 / 答案）
配 4 个折叠组（A 追问 / B SQL 来源 / C 执行修复 / D 判定依据）；指标卡都带 run_id 与
样本量，误追问率同时给出样本条件（0/N 时补 rule-of-three 上界），对比区固定校验配置并报配对翻转。
页面只读 `artifacts/runs/`，不调模型、不重跑沙箱，演示样本只取 dev。
M2 检测 `v2` 仍为当前澄清版本，dev140 为 128/140、Ambiguous 30/35；
M2+M3 组合 dev140 为 127/140、Ambiguous 27/35，未优于单独 M2，不设为默认。
验收指标与执行记录见 [阶段 4 历史](history/stage_4.md) 与
[阶段 5 历史](history/stage_5.md)。test 继续封存，尚未进入最终评测。
阶段 3 的 A2 未触发、A3 未启用，不阻塞后续工作。
阶段 7.0 接口与安全已完成：凭据仅由后端环境变量注入（`.env.example` 全占位符，
扫描确认源码无硬编码密钥）；CORS 收紧为实际方法/头白名单；新增请求体大小限制
（默认 16KB，超限 413）；全局异常处理器与 SSE worker 异常脱敏，响应不回传堆栈、
SQL 或敏感配置，详情只写日志；按 IP + `session_id` 固定窗口限流（超限 429，带
retry_after）与按 IP 每日 token 预算（超限返回 `budget_exhausted` SSE 事件，
不静默重试，成功调用后回填实际 token）；在线路径透传沙箱 `statement_timeout_ms`
与 `max_rows`（评测链路不传，默认口径不变）；证据页只读 dev 产物、限流但不计
token 预算。限流计数提供 InMemory（本地单进程）与 PostgreSQL（`INSERT ... ON
CONFLICT` 原子递增，多 worker / 重启一致）两种实现，建表脚本 `rate_counters`
与 `olist_state` 可写角色入 `db/init/05_rate_limit.sql`。全量 pytest 通过、
pyright 0 错误。跨请求会话恢复与 LangGraph 引入归阶段 7.3
（[D16](decisions/d16.md)），评测链路不经过 graph。

阶段 7.2 可观测性已完成 [已验等价于单测 / 本地接口]：
1. **结构化日志 + request_id**：新增 `sqlmate/observability/`（context / logging / middleware /
   sentry / metrics / summary），最外层中间件生成或复用来访 `X-Request-ID` 并回写响应头，
   同一 `request_id` 关联 `session_id`、路由、状态码、延迟、错误码、澄清 / 修复轮次与分模型
   token；默认 JSON 一行一条，脱敏规则统一清除密钥、DSN 密码与 Bearer token，不记录问题全文、
   SQL 或结果行。评测 `runner` 不导入该包。
2. **Sentry**：`SENTRY_DSN` 留空自动禁用；启用时按 `SQLMATE_ENV` / `SQLMATE_RELEASE` 区分
   environment / release，中间件打 `request_id` tag，`before_send` 丢弃请求体、headers、
   cookies、query string 与 breadcrumbs。前端 `@sentry/react` 同样可选（`VITE_SENTRY_DSN`），
   请求统一带 `X-Request-ID`，前后端可分别追踪。真实 DSN 未接入上报（无账号），以假 event
   单测覆盖脱敏与 tag 路径 [妥协]。
3. **成本与运行看板**：`db/init/06_web_metrics.sql` 建 `web_request_metrics` /
   `web_llm_usage`（`olist_state` 仅 SELECT/INSERT）；请求级指标由中间件写 `WEB_STATE_DSN`，
   无状态库时退化为只写日志。`GET /api/metrics/summary?days=7`（公网需 `WEB_METRICS_TOKEN`）
   与 `scripts/metrics_report.py` 输出请求量、P95、限流 / 预算拦截、`llm_error`、分模型 token
   与估算成本，并按天与 `rate_counters` 预算计数对账。估算单价默认 0（学校网关免费）。
4. **存活 / 就绪**：`/api/health/live` 只证明进程存活；`/api/health/ready` 检查业务库
   `SELECT 1`、限流 / 指标存储读探针与证据目录，任一硬门槛失败返回 503，不调用模型、不执行
   用户 SQL。容器 `HEALTHCHECK` 已切到 live，旧 `/api/health` 保留兼容。
全量 pytest（741 passed / 19 skipped）与 pyright strict（0 错误）通过，前端 `tsc --noEmit` +
`vite build` 通过；中间件、脱敏、看板聚合与就绪探针均有单测覆盖。

阶段 7.1 数据库与部署（前三项完成）：
1. **有界连接池** [已验]：新增 `execution/pool.py`，按 DSN 复用进程级连接池，
   `SQLMATE_POOL_MAX_SIZE` 限制并发连接、`SQLMATE_POOL_ACQUIRE_TIMEOUT_S` 控制获取超时
   （超时转 `connection_error` 不重试）、`SQLMATE_CONNECT_TIMEOUT_S` 控建连；
   `execute_sql` 改为每次显式 `set_config('statement_timeout', ...)`，池内连接复用不残留上一轮超时；
   限流计数同样走该池。沙箱集成测试（含 `pg_sleep` 超时用例）在真实库上通过。
   账号边界[已验]：`olist_ro` 只读 + `statement_timeout`，`olist_state` 仅 `rate_counters` 可写，
   新增 `tests/unit/test_db_init_roles.py` 锁住这两条，改脚本会先失败。
2. **演示裁剪库** [已验]：`scripts/build_demo_db.py` 按时间窗裁剪订单与引用行、
   geolocation 按邮编聚合去重，导入后建索引并写单行 `demo_snapshot`（标识 / 规则 / 行数 / manifest 哈希）；
   在临时 PG 容器上实跑，315,070 行、`probe_snapshot` 识别正确。`/api/meta` 返回快照标识，
   前端顶部横幅明示「演示裁剪」（浏览器实测 PASS）；评测入口检测到裁剪库直接退出码 2 拒绝运行（实测）。
3. **一键启动** [已验]：根 `docker-compose.yml`（include db/ + api + web）、`Dockerfile`
   （uv 锁版本、2 worker、健康检查）、前端 `Dockerfile`（Node 20 构建 + nginx 静态站与 `/api` 反代）、
   `README.md` 与 `docs/deployment.md`（初始化顺序 / 健康检查 / 停止 / 证书 / 回滚）。
   `docker compose config`（根与 prod）通过；nginx 静态 + `/api` 反代、SSE 逐条到达实测通过。
   2026-12-17 在干净数据卷上实跑 `docker compose up -d --build`：镜像构建成功、三服务健康、
   全量数据导入（orders 99,441 / order_items 112,650），`/api/health` 与 `/api/meta` 正常。
4. **CI/CD** [已验；SSH 部署妥协]：GitHub CI `50052191325` 中后端 `pytest + pyright`、
   前端类型检查与构建均实际运行通过；CD `50052505184` 中 API / Web 镜像均推送 GHCR 成功，
   SSH 配置缺失时警告并跳过部署，整体 success。首次 CD 因 owner 含大写触发 GHCR `invalid tag`，
   `55889a5` 将三处镜像路径统一转小写后通过。`vars.FRONTEND_REPOSITORY` 与
   `FRONTEND_REPO_TOKEN` 已配置；`deploy/rollback.sh` 保留上一版 tag 回滚能力，
   服务器 SSH 部署与回滚未实跑 [妥协]。
5. **Nginx + HTTPS** [妥协]：`deploy/docker-compose.prod.yml` + `deploy/nginx/sqlmate.conf.template`
   （80 跳 HTTPS、TLS 1.2/1.3、HSTS、`client_max_body_size 16k`、`/api` 关 `proxy_buffering`/
   `proxy_cache`、读写超时 300s、`X-Accel-Buffering: no`）。SSE 已用本机 nginx 1.18 实链路验证，
   公网域名 + 证书链路不再作为交付项。

公网交付口径已按 [D19](decisions/d19.md) 改写：G7 不再要求固定域名的公网交互 Demo，必做项为
「只读证据页静态托管 + README 一键启动 + 面试窗口临时隧道 + 录屏」。原因是域名要花钱、校园网
通常封入站、用学校机器长期对外服务需另评估管理要求。证据页静态快照导出脚本
`scripts/export_evidence.py` 与前端本地 JSON 回退已落地 [已验]（全量 pytest 与前端
`tsc --noEmit` / `vite build` 通过）；公网证据页已发布到 Cloudflare Pages：
`https://sqlmate-evidence.pages.dev`（4 个 dev run，快照 `generated_at` 2026-12-17T15:06:48+08:00，
headless Chrome 实测 DOM 含边界声明、指标卡、配对比较与 3 个 dev 演示样本，`/api` 请求数为 0）。
交互链路也已在干净数据卷上实测：`docker compose up -d --build` 三服务健康、全量数据导入
（orders 99,441 / order_items 112,650），`cloudflared` HTTP/2 临时隧道下页面可打开、
SSE 首事件 <1s，提问 → 澄清 → 恢复 → 24 行结果 → 折线图全链路通过。
演示窗口结束后已收尾：隧道关闭（原地址返回 530）、`docker compose down` 完成，
数据卷 `sqlmate_pgdata` 保留，下次 `docker compose up -d` 可直接复用、无需重新导数。
尚未完成：G7 录屏。

## 下一步

按 [D19](decisions/d19.md) 收口 7.1 只剩 G7 录屏：隧道链路已实测，原临时地址已关闭；
面试前按 [deployment.md](deployment.md) 5.1 重开 `docker compose up -d` 与 `cloudflared`
隧道即可，数据卷已保留、无需重新导数。CI / GHCR 发布已实跑通过，SSH 部署与回滚仅在
未来有目标服务器时验证，不占 G7 路径；镜像构建已于 2026-12-17 通过，证书签发与固定域名可选。
之后进入阶段 7.3 编排层会话恢复（LangGraph + checkpointer 落 PG、双实现 A/B）。
7.3 五条清单已全部落地：
1. `langgraph` / `langgraph-checkpoint-postgres` 写入 `pyproject.toml` 并锁版本
   （新增依赖声明闸门测试）。
2. `agent/clarify/loop.py` 拆成 `run_first_turn` + `continue_after_choice`，恢复路径可跳过
   检测与 turn 1 生成，单请求回调式行为与轨迹不变。
3. checkpointer 落 PG：`db/init/07_session_state.sql` 建独立 schema `session_state`
   （对应上游 MIGRATIONS v0..v9 并登记版本）与 `olist_session` 账号（仅会话表 DML）；
   新增 `SESSION_DSN` / `SESSION_TTL_S` 配置。注意 `PostgresSaver.setup()` 的
   `CREATE TABLE IF NOT EXISTS` 需要 schema CREATE 权限，故运行时不调 setup、只校验
   迁移版本；过期清理由 `prune_expired_sessions` 按 thread 最新 checkpoint 判定并整线程删除。
4. `sqlmate/orchestration/`（state / graph / checkpointer）：节点 1:1 包装澄清内核，
   `interrupt` / `Command(resume=option_id)` 承接作答，恢复后结果与单请求路径
   `to_dict()` 完全一致；新增「evaluation / agent 不得导入图编排」静态扫描测试。
5. 在线入口替换：`sqlmate/web/session_graph.py` 在配置 `SESSION_DSN` 时接管
   `/api/ask` / `/api/answer`（`session_id` → `thread_id`，作答走 `Command(resume=...)`），
   未知 / 过期会话、槽位不符、非法选项返回 `session_not_found` / `slot_mismatch` /
   `invalid_option` 结构化错误且不静默新建会话；未配置时仍走 `SessionStore`，两条路径
   共用同一套 SSE 契约，即双实现 A/B 的对照侧。同步接上启动清理与请求侧节流清理
   （10 分钟一次）、`/api/health/ready` 的会话库探针与 `/api/health` 的 `session_backend`。
6. 双实现 A/B（[artifacts/ab/](../artifacts/ab/)）：dev 样本、脚本化作答（固定协议默认项），
   不读 gold、不算 EX。ambiguous 3 条：等价性 100%、恢复正确率 100%、首轮复用率 100%，
   token 两侧完全相同（13909 = 13909）；clear 3 条等价性 100%、token 6883 = 6883。
   样本量小、含首次调用暖机（P95 受单条 60s+ 冷启动拉高），只作方向证据，不用于 EX。
7. 跨进程恢复实测：`uvicorn --workers 2` 下 `/api/ask` 拿到待澄清载荷 → 停服重启 →
   `/api/answer` 续答成功（`final_turn=2`、`terminated_reason=clarified`、结果 1 行、
   无错误），同一进程内再走一轮亦通过；两次请求由不同 worker 处理，状态均来自会话库。
验证：全量 pytest 799 passed / 2 skipped、pyright 0 错误、前端 vitest 8 passed；
真实 PG 集成测试通过（跨连接恢复、过期清理、`olist_session` 无法读业务表或写 `rate_counters`）。
交付前自检 `scripts/preflight.py` 已接入 README / AGENTS 快速命令，覆盖沙箱只读、计数器往返、
会话库迁移版本与模型配置，输出对 DSN 口令脱敏。
7.3 剩余：G7 录屏；是否在生产 compose 打开 `SESSION_DSN` 由部署决定（不配置即阶段 6 行为）。
接口契约文档（端点表 / SSE 事件表 / 错误码 / 会话状态机、事件常量与快照测试）不在 7.3 冻结，
移交阶段 8.1；当前 `/docs` 只有请求体 schema，响应与 SSE 无声明。
7.2 收尾项：公网部署需设置 `WEB_METRICS_TOKEN` 与前端 / 后端 `SENTRY_DSN`（留空即禁用），
并在真实数据卷上跑一次 `scripts/metrics_report.py` 确认两张指标表可写；根 compose 已把
限流切到 PG（`WEB_STATE_DSN`），本地 `uvicorn` 直跑时仍需自行配置。
对外长期开放前仍需修改 `olist_ro` / `olist_state` / `olist_session` 初始密码。收敛期间保持 test 封存。

阶段 0–6 的清单、验收门与易错点已迁至 `docs/history/stage_N.md`；`plan.md` 只保留
目标、结论与链接，按「阅读入口」定位后读对应阶段段即可，不必整读。

## 已知问题

- 检测 v2 仍有两处边界：ambiguous_013 的两种时间解释在该客户数据上结果相等，
  按「无分歧不追问」保持不检测；ambiguous_025 被检测为 `amount_basis`，
  但数据集标注为 `sales_amount`，评测 oracle 会判 wrong_slot 并回退。
- 评测运行偶发网关限流：本次 dev140 与组合 run 各有 9 / 5 条 `llm_error`，
  已按「剔除失败记录后 `--resume`」复跑；后续长跑仍需预留成本与复跑时间。
- 成本守卫生效：`--max-total-tokens` 在记录当前题后中止并返回码 2，
  `scripts/calibrate_detection.py` 同名参数超限时保留已处理样本。
- 检测比较器归属仍待整理；低优先的归因负向用例和部分歧义标签精化按需处理。
- 6.1 结论按结果集模板生成（单行值 / 最高最低），不做自由改写；措辞偏机械是
  已知取舍，换来可复现与零幻觉。
- 评测产物不落盘结果行：证据页「答案」块只展示行数 / 是否截断 / 耗时与折叠 SQL，
  D 组只对比行数与结果哈希；列 / 行级差异不可还原。这是既有产物的取舍，不回改历史 run。
- 证据页配对比较允许 stage 不同（如 M2 → M2+M3，stage 即实验变量），但数据集 hash、
  模型、seed、温度、数据库快照与代码 hash 必须一致，否则只报不可配对原因。
- 当前 Agent 环境的全量集成测试与真实 smoke 仍受受保护配置的访问限制；
  最近验证范围见 [阶段 5 历史](history/stage_5.md)。Pyright 既有错误已清零。
- 执行错误样本较少，修复率只报方向；网关延迟尖峰对 P95 的影响仍需更多样本判断。
- 本地数据卷口令：`db/init` 用占位符建 `olist_ro` / `olist_state` / `olist_session`，若 `.env`
  已配真实口令，`down -v` 重建卷后需用管理员 `ALTER ROLE ... PASSWORD` 同步，否则沙箱全部
  `connection_error`、图入口 `SESSION_DSN` 认证失败。2026-12-18 已同步 `olist_ro`，
  smoke 10/10 EX（执行率 100%），确认 7.3 的 loop 拆分无退化；同日为 `olist_session`
  轮换本地口令后跑通 PG 集成测试与 2 worker 恢复实测（口令不入库、不写文档）。
- 会话 UI 的澄清续跑：内存实现（未配置 `SESSION_DSN`）仍复用检测结论但会重跑基线生成（多一次
  模型调用）；配置 `SESSION_DSN` 的图入口由 `interrupt()` / `Command(resume=...)` 承接，恢复
  实测不重跑首轮、token 与单请求路径相同。
- 前端开发与构建需要 Node 20+，本机默认 Node 为 12，需先用 nvm 切换；
  启动命令见 [AGENTS.md](../AGENTS.md)。
- 数据库重建后须同步只读账号密码与配置，避免沙箱认证失败。
- 指标表 `web_request_metrics` / `web_llm_usage` 只在空数据卷初始化时创建；
  已有卷需执行 `docker compose down -v` 重建（会丢数据）或手工补跑 `db/init/06_web_metrics.sql`，
  否则看板接口返回 503、中间件只记日志。
- `/api/health/ready` 的业务库探针复用有界连接池的建连 / 获取超时（默认 5s 量级），
  数据库完全不可达时单次探针可能耗时数秒；容器自身健康检查用 `live`，不受影响。
- 前端打包体积因 `@sentry/react` 与 ECharts 超过 Vite 500KB 提示阈值，属已知取舍；
  无 DSN 时 Sentry 只初始化空操作，不上报。
- 限流多 worker 一致性依赖 `WEB_STATE_DSN` 指向的 PG 计数表（`rate_counters`）；
  未配置时降级为单进程内存计数，重启丢失且多 worker 限额被放大，仅可用于本地
  开发，不满足公网验收。公网部署还需修改 `olist_state` 初始密码并填精确 CORS 域名。
- 镜像构建曾受外网镜像源限制（ghcr.io 不可达、Docker Hub 限流）；2026-12-17 已实跑通过，
  后续升级需同步 `Dockerfile` 的 `uv==0.12.16`。
- 根与生产 compose 使用 `include`，要求 Docker Compose v2.20+；旧版本需改成
  `-f db/docker-compose.yml -f docker-compose.yml` 组合启动。
- 生产镜像从 GHCR 拉取（`API_IMAGE` / `WEB_IMAGE`），而根 compose 仍保留
  `build:` 供本地构建；发布时以 `.env` 里的镜像变量为准，别混用两种来源。
- 无固定域名与常驻主机：公网只提供只读证据页，交互 Demo 依赖面试窗口的临时隧道
  （`*.trycloudflare.com`，地址每次重启变化、需提前开启）；固定域名可选，不作验收前提
  （[D19](decisions/d19.md)）。
- 证据页静态快照由 `scripts/export_evidence.py` 导出到前端 `public/evidence/`（已 gitignore），
  页面在静态模式显示 `generated_at`；快照不会自动更新，新 run 落地后需重新导出、构建并
  `npx wrangler pages deploy dist --project-name sqlmate-evidence` 重新发布
  （当前公网地址 `https://sqlmate-evidence.pages.dev`）。

## 历史与协议入口

- 历史：[阶段 0](history/stage_0.md) · [阶段 1](history/stage_1.md) ·
  [阶段 2](history/stage_2.md) · [阶段 3](history/stage_3.md) ·
  [阶段 4](history/stage_4.md) · [阶段 5](history/stage_5.md) ·
  [阶段 6](history/stage_6.md)
- 规则与命令：[评测协议](evaluation.md) · [数据与数据库](data.md)
- 架构：[总览](architecture.md) · [Agent 流程](architecture/agent-flow.md) ·
  [契约与运行约束](architecture/contracts.md)

架构子文档统一放在 `docs/architecture/`，由总览链接进入，直接维护，无需拆分清单。
