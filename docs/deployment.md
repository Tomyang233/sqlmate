# 部署手册（阶段 7.1）

目标：把阶段 6 的本地 Demo 变成可点开验证、可回滚、凭据不外泄的交付物：公网只托管只读证据页，
交互链路走本地一键启动或面试窗口的临时隧道（[D19](decisions/d19.md)）。所有命令都在仓库根目录执行。

## 1. 拓扑与前置

```text
浏览器 ──HTTPS──> proxy(Nginx, deploy/) ──> web(前端静态站, nginx)
                                      └──> api(FastAPI, 2 worker) ──> postgres(olist)
                                                                  └─> rate_counters(限流/预算)
```

- Docker 24+、Docker Compose v2.20+（根 compose 使用 `include`）。
- 本仓与前端仓并列 checkout：`workspace/sqlmate`、`workspace/sqlmate_frontend`。
- 可选（只在固定域名方案下需要）：已解析到服务器的域名，例如 `demo.example.com`，80 / 443 放行；
  不买域名时按 [5.1 节](#51-无固定域名--无常驻主机时的公网路径)执行。

## 2. 账号与凭据

| 账号 | 用途 | 权限 |
|---|---|---|
| `olist` | 数据库管理员，仅初始化 | 建库建表、导入 |
| `olist_ro` | SQL 沙箱（`SQLMATE_DSN`） | 只读事务 + `statement_timeout`，仅 SELECT |
| `olist_state` | 限流 / 预算 / 指标（`WEB_STATE_DSN`） | `rate_counters`、`web_request_metrics`、`web_llm_usage` 的 SELECT/INSERT（指标表不授予 UPDATE/DELETE） |
| `olist_session` | 会话恢复 checkpointer（`SESSION_DSN`，可选） | 仅 `session_state` schema 下四张会话表的 DML，不得访问业务表 |

部署前必须完成的三件事（否则不满足阶段 7.0 的安全基线）：

1. 修改 `db/init/04_roles.sql`、`db/init/05_rate_limit.sql` 里的占位密码（`CHANGE_ME_*`），
   重建数据卷后生效：`docker compose down -v && docker compose up -d`。
2. 在 `.env` 填真实 `SQLMATE_DSN`、`WEB_STATE_DSN`，并把 `WEB_RATE_LIMIT_BACKEND=postgres`；
   未配置 `WEB_STATE_DSN` 时降级为单进程内存计数，重启即丢、多 worker 限额被放大。
3. `WEB_CORS_ORIGINS` 只填自己的域名（`https://demo.example.com`），不要用 `*`；
   `WEB_TRUST_PROXY=true`，限流才能按真实客户端 IP 计。
4. 需要「刷新 / 重启 / 多 worker 后续答」时再设 `SESSION_DSN`（容器内主机名用 `postgres`，
   并带 `options=-csearch_path%3Dsession_state`）；不配置时在线入口保持进程内存会话，
   行为与阶段 6 一致。

`.env` 不提交、不进镜像：`chmod 400 .env`。Compose 通过 `env_file` 注入，前端产物里没有任何密钥。

## 3. 首次启动与初始化顺序

```bash
cp .env.example .env          # 按上一节填写
docker compose up -d --build  # postgres → api → web
docker compose ps             # postgres/api/web 均为 healthy
```

`db/init/` 只在数据卷为空时按文件名顺序执行：

1. `01_schema.sql` 建 9 张表；
2. `02_load.sql` 从只读挂载的 `data/raw`、`data/derived` COPY 全量 CSV；
3. `03_indexes.sql` 导入后建索引与外键（先建外键会非常慢）；
4. `04_roles.sql` 建只读账号；
5. `05_rate_limit.sql` 建 `rate_counters` 与可写账号；
6. `06_web_metrics.sql` 建 `web_request_metrics` / `web_llm_usage`（成本与运行看板）；
7. `07_session_state.sql` 建 `session_state` schema 与会话表、`olist_session` 账号（可选，供会话恢复）。

改过 `db/init/` 的脚本必须重建数据卷才会生效（`down -v` 会删数据，谨慎）。
`data/derived/` 由 `uv run python scripts/normalize_olist.py` 生成，缺失时 `02_load.sql` 会直接失败。

## 4. 健康检查

| 检查 | 命令 | 期望 |
|---|---|---|
| 容器 | `docker compose ps` | 三个服务 `healthy` |
| API 存活 | `curl -fsS localhost:8080/api/health/live` | `{"ok":true,"status":"live"}` |
| API 就绪 | `curl -fsS localhost:8080/api/health/ready` | 业务库、限流与预算存储及适用的会话恢复存储均可用时返回 200，任一失败返回 503 |
| 数据口径 | `curl -fsS localhost:8080/api/meta` | `demo_trimmed` 为 `true/false/null` |
| 数据库 | `docker exec sqlmate-pg pg_isready -U olist -d olist` | `accepting connections` |
| 端口暴露 | `ss -ltnp \| grep 5432` | 只有 `127.0.0.1:5432`，没有 `0.0.0.0` |

`live` 只证明进程能响应。`ready` 在配置 `SESSION_DSN` 或启用 D22 时纳入 `components.session_graph`，
D22 启用时要求配置 `SESSION_DSN`。`components.artifacts` 单独上报证据目录是否存在，目录缺失时仍可返回 200。
就绪探针不调用模型、不执行用户 SQL。容器 `HEALTHCHECK` 使用 `live`，`ready` 供外部探针使用。

### 4.1 可观测性

- **日志**：`LOG_FORMAT=json` 一行一条，字段含 `request_id`、`session_id`、`route`、`status`、
  `latency_ms`、`error_code`、`clarify_turns`、`repair_turns`；响应头回写 `X-Request-ID`，
  前端每个请求自带同一格式 id。默认不记录问题全文、SQL 结果行与凭据。
- **Sentry**（可选）：`SENTRY_DSN` 留空即禁用，不发起任何上报；启用后以 `SQLMATE_ENV` /
  `SQLMATE_RELEASE` 区分环境与版本，上报前清除请求体、headers、cookies、query string 与
  breadcrumbs，并给事件打 `request_id` tag。前端用 `VITE_SENTRY_DSN` 独立初始化。
- **成本与运行看板**：请求级指标写入 `WEB_STATE_DSN` 的 `web_request_metrics` /
  `web_llm_usage`（`06_web_metrics.sql`）。可读 `GET /api/metrics/summary?days=7`
  （公网必须设置 `WEB_METRICS_TOKEN`，请求头 `X-Metrics-Token` 一致），或运行
  `uv run python scripts/metrics_report.py` 生成静态 HTML（默认 `artifacts/reports/metrics_report.html`）。
  看板给出请求量、P95、限流 / 预算拦截、`llm_error`、分模型 token 与估算成本，以及每日 token
  与 `rate_counters` 预算计数的对账差额。

## 5. HTTPS 与 SSE

```bash
cd deploy
SERVER_NAME=demo.example.com docker compose -f docker-compose.prod.yml up -d
```

`deploy/nginx/sqlmate.conf.template` 由 nginx 官方镜像的 envsubst 渲染，提供：

- 80 端口：仅保留 `/.well-known/acme-challenge/`，其余 301 跳 HTTPS；
- 443：TLS 1.2/1.3、HSTS、`client_max_body_size 16k`（与后端请求体上限一致）；
- `/api/`：`proxy_buffering off`、`proxy_cache off`、读写超时 300s、`X-Accel-Buffering: no`；
  后端 SSE 心跳 15s，超时若小于心跳会掐断长连接。

首次签发证书（webroot 方式）：

```bash
docker run --rm -v sqlmate_certbot-certs:/etc/letsencrypt \
  -v sqlmate_certbot-www:/var/www/certbot \
  certbot/certbot certonly --webroot -w /var/www/certbot \
  -d demo.example.com --email you@example.com --agree-tos --no-eff-email
docker compose -f docker-compose.prod.yml exec proxy nginx -s reload
```

续期：把同一条 `certonly --webroot` 命令放进 cron（每周一次），续期后 `nginx -s reload`。

**验证公网链路，而不是只验证 localhost**：

```bash
curl -fsS https://demo.example.com/api/health
# -N 禁止 curl 缓冲：应看到 session/phase/... 逐条到达，而不是最后一次性吐出
curl -N -H 'Content-Type: application/json' \
  -d '{"question":"按月统计成交金额"}' https://demo.example.com/api/ask
```

观察点：首个事件在 1s 内出现、`phase` 事件逐条到达、`done` 收尾；若整段卡住到最后才出现，
说明反代仍在缓冲（检查 `proxy_buffering` 与中间是否还有一层代理）。
若用了 Cloudflare 等 CDN，需对其关闭响应缓冲或缓存 `/api/*`。

## 5.1 无固定域名 / 无常驻主机时的公网路径

[D19](decisions/d19.md) 的口径：公网只托管**只读证据页**，交互 Demo 不常驻。三条路径互不替代：

1. **只读证据页（必做，公网唯一入口）**：由 `artifacts/runs/` 导出静态快照，部署到
   Cloudflare Pages / GitHub Pages 子域，自带 HTTPS，不占自有设备、不走校园网。

   ```bash
   # 1) 导出 dev 完整 run 的快照（默认全部 run，并为每个 run 预配对比基线）
   uv run python scripts/export_evidence.py
   # 只导指定 run / 指定基线
   uv run python scripts/export_evidence.py --run-id <run_id> --baseline-run-id <run_id>

   # 2) 静态构建：产物自带证据快照，证据页不请求 /api
   cd ../sqlmate_frontend
   VITE_EVIDENCE_STATIC=1 npm run build

   # 3) 发布 dist/（二选一）
   npx wrangler pages deploy dist --project-name sqlmate-evidence
   # 或用 GitHub Pages workflow 发布 dist/
   ```

   导出物默认写入 `sqlmate_frontend/public/evidence/`（已 gitignore），包含 `index.json`
   （run 列表、每个 run 的 `baseline_run_id`、`generated_at`）与
   `runs/<run_id>.json`、`runs/<run_id>__vs__<baseline>.json`；只含 dev，导出前校验不含
   test 样本与 `candidate_sqls`。静态模式下页面显示导出时间，新 run 落地后需重新导出；
   `/api/evidence` 不可用时前端自动回退到本地 JSON。GitHub Pages 若挂在子路径，需在
   `vite.config.ts` 配 `base`；`VITE_EVIDENCE_STATIC=1` 时会话页提示交互 Demo 需本地或隧道，
   并禁用提问输入。

   当前发布：<https://sqlmate-evidence.pages.dev>（Cloudflare Pages，项目名 `sqlmate-evidence`）。
2. **交互 Demo（本地）**：`docker compose up -d --build` 后访问 `http://127.0.0.1:8080`；
   G7 的「一键启动」验收走这条，面试官也可自行复跑。
3. **交互 Demo（临时隧道）**：面试窗口内从本机发起出站隧道，不需要公网 IP、不改路由器：

   ```bash
   # QUIC 被网络拦截时改走 HTTP/2
   cloudflared tunnel --url http://127.0.0.1:8080 --no-autoupdate --protocol http2
   ```

   隧道指向 `web` 容器（8080），前端与 `/api` 同源，经 nginx 反代，因此**不需要**把
   `*.trycloudflare.com` 加进 `WEB_CORS_ORIGINS`；根 compose 已设 `WEB_TRUST_PROXY=true`，
   限流按 `X-Forwarded-For` 取真实 IP。实测：页面可直接打开，SSE 首事件 <1s，
   提问 → 澄清 → 恢复 → 24 行结果 → 折线图全链路通过（2026-12-17）。
   测完停掉隧道与栈；地址每次重启变化，只按窗口开启——长期以学校机器对外提供服务
   不符合学校管理要求。

固定域名（DuckDNS / is-a.dev / `.xyz` 等）+ Let's Encrypt 仍可按第 5 节执行，属「想要」不是「需要」。

## 6. 连接池与并发

- 应用侧：`SQLMATE_POOL_MAX_SIZE`（默认 10）限制单进程连接数，`SQLMATE_POOL_ACQUIRE_TIMEOUT_S`
  控制等待可用连接的时长，超时返回结构化错误而不是无限排队。
- 多 worker：`api` 默认 `--workers 2`，每个 worker 各有独立连接池，总连接数 = worker 数 × 池上限。
- 需要再收口时，可在 PG 前加 pgbouncer（事务级池化）并把 `SQLMATE_DSN` 指到它：
  本项目不强制，单机 2 worker 直接用应用侧连接池即可。

## 7. 演示裁剪库

演示可以换更小的裁剪库（订单时间窗 + geolocation 去重）：

```bash
uv run python scripts/build_demo_db.py --dry-run
uv run python scripts/build_demo_db.py --target-dsn "postgresql://olist:***@127.0.0.1:5432/olist_demo"
```

- 裁剪库写入单行 `demo_snapshot`，`/api/meta` 返回快照标识，页面顶部横幅明示「演示裁剪」；
- 评测入口检测到 `demo_snapshot` 会拒绝运行，避免裁剪库上的结果被当成 dev / test 结论；
- 裁剪库只服务演示，回归与论文数字仍用全量快照（行数与 sha256 见 `data/manifest.md`）。

## 8. CI / CD 与回滚

- 后端 `.github/workflows/ci.yml` 依次执行 `uv sync --frozen`、`pytest` 和 `pyright`。
  前端仓独立运行 CI。后端仓未设置 `vars.FRONTEND_REPOSITORY` 时，跨仓检查显示为跳过。
  如需额外检查前端，在后端仓将该变量设为 `owner/repo`，并按项目约定为公开或私有前端仓配置
  `FRONTEND_REPO_TOKEN`（仅授予前端仓 `contents: read`）。跨仓任务运行 `npm ci`、
  `npm test` 和 `npm run build`。该变量也控制手动 CD 的前端镜像发布。
### 手动发布

在 Actions → CD → Run workflow 选择提交所在分支。默认只发布镜像，推送到 `main` 不会触发 CD。
后端镜像发布到 GHCR，设置 `FRONTEND_REPOSITORY` 后还会发布前端镜像。
每个镜像都有 `sha-<后端提交>` 和 `latest` 两个标签。已有包需要在 Package settings →
Manage Actions access 为运行 CD 的仓库授予 Write 权限。

勾选 `deploy_ssh` 才会进入 production 环境。镜像发布失败或取消时不会部署。
需要配置 Secrets `SSH_HOST`、`SSH_USER`、`SSH_KEY`、`DEPLOY_PATH`（服务器项目根目录）
和变量 `PUBLIC_HOST`（域名，不含协议）。勾选后缺少任一配置会在连接前报错。

### 服务器更新与回滚

SSH 更新面向按第 5 节初始化的运行中环境。服务器需要可拉取 GHCR 镜像，项目根目录的
部署配置需可写。发布脚本由 Actions 从本次提交发送到服务器。服务器上的 Compose 文件和
`deploy/rollback.sh`、`deploy/release.sh` 也应同步到对应版本，以便本地回滚。

- 前端发布成功时，更新 API 和 Web。未配置前端仓库时只更新 API，保留原有 `WEB_IMAGE` 和前端容器。
- 拉取成功后记录当前容器的镜像引用，更新服务器部署配置中的对应字段，等待服务就绪，
  重载 Nginx 并访问 `https://<PUBLIC_HOST>/api/health`。拉取失败不会改写配置。
- 在服务器项目根目录运行 `PUBLIC_HOST=demo.example.com ./deploy/rollback.sh`，将示例域名换成实际域名。
  根目录 `.last-good-tag` 第一行记录 API 镜像，第二行仅在同时更新前端时记录 Web 镜像。
  旧版单行记录仅回滚 API。保留上一版镜像以便回滚。

## 9. 停止与排查

```bash
docker compose down                                  # 停服务，保留数据卷
docker compose -f deploy/docker-compose.prod.yml down # 生产（含 proxy）
docker compose logs -f api --tail=100                # API 与 SSE 异常
docker compose exec postgres psql -U olist -d olist -c '\dt'   # 表是否齐全
```

常见问题：

- 沙箱报 `password authentication failed`：重建数据卷后忘了同步 `olist_ro` 密码与 `SQLMATE_DSN`。
- 429 频繁：确认 `WEB_TRUST_PROXY=true` 且反代透传 `X-Forwarded-For`，否则所有请求共享反代 IP。
- 页面显示「演示裁剪」但你需要评测数字：说明 `SQLMATE_DSN` 指到了裁剪库，切回全量快照。
- 流式卡住：先 `curl -N` 直连 `api:8000` 排除后端，再逐层验证反代缓冲与超时。
- 根 compose 报 `container name "/sqlmate-pg" is already in use`：之前单独跑过 `db/` 的
  compose。先 `cd db && docker compose down`（保留 `db_pgdata` 卷），再回根目录
  `docker compose up -d`；根 compose 使用独立卷 `sqlmate_pgdata`，首次启动会按
  `db/init/` 重新导入全量数据。
