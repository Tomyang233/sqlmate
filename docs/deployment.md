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
| `olist_state` | 限流 / 预算计数（`WEB_STATE_DSN`） | 仅 `rate_counters` 的 SELECT/INSERT/UPDATE |

部署前必须完成的三件事（否则不满足阶段 7.0 的安全基线）：

1. 修改 `db/init/04_roles.sql`、`db/init/05_rate_limit.sql` 里的占位密码（`CHANGE_ME_*`），
   重建数据卷后生效：`docker compose down -v && docker compose up -d`。
2. 在 `.env` 填真实 `SQLMATE_DSN`、`WEB_STATE_DSN`，并把 `WEB_RATE_LIMIT_BACKEND=postgres`；
   未配置 `WEB_STATE_DSN` 时降级为单进程内存计数，重启即丢、多 worker 限额被放大。
3. `WEB_CORS_ORIGINS` 只填自己的域名（`https://demo.example.com`），不要用 `*`；
   `WEB_TRUST_PROXY=true`，限流才能按真实客户端 IP 计。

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
5. `05_rate_limit.sql` 建 `rate_counters` 与可写账号。

改过 `db/init/` 的脚本必须重建数据卷才会生效（`down -v` 会删数据，谨慎）。
`data/derived/` 由 `uv run python scripts/normalize_olist.py` 生成，缺失时 `02_load.sql` 会直接失败。

## 4. 健康检查

| 检查 | 命令 | 期望 |
|---|---|---|
| 容器 | `docker compose ps` | 三个服务 `healthy` |
| API 存活 | `curl -fsS localhost:8080/api/health` | `{"ok":true,...}` |
| 数据口径 | `curl -fsS localhost:8080/api/meta` | `demo_trimmed` 为 `true/false/null` |
| 数据库 | `docker exec sqlmate-pg pg_isready -U olist -d olist` | `accepting connections` |
| 端口暴露 | `ss -ltnp \| grep 5432` | 只有 `127.0.0.1:5432`，没有 `0.0.0.0` |

健康检查只查进程与元信息，不调用模型、不重跑沙箱，不产生费用。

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

- `.github/workflows/ci.yml`：`uv sync --frozen` → `pytest` → `pyright`；前端 job 通过
  `vars.FRONTEND_REPOSITORY` checkout 前端仓，跑 `npm ci` + `tsc --noEmit` + `vite build`。
  前后端仓无论公开或私有，统一在后端仓 Secrets 配置 `FRONTEND_REPO_TOKEN`
  （fine-grained PAT，只给前端仓 `contents: read`，设置覆盖面试窗口的有效期）。
- `.github/workflows/deploy.yml`：仅在 CI 于 `main` 成功后触发，构建 `api` / `web` 镜像推 GHCR；
  SSH 配置齐全时才在服务器上 `docker compose pull && up -d`。
- 可选 SSH 部署配置（仓库 Settings → Secrets）：`SSH_HOST`、`SSH_USER`、`SSH_KEY`、`DEPLOY_PATH`，
  另需 `vars.PUBLIC_HOST` 做发布后健康自检。任一 SSH 配置缺失时只记录 warning 并跳过部署步骤，
  不影响 CI 与镜像发布。当前仓库尚未配置 remote，流水线未实跑；本轮只验收 CI 与镜像发布。

镜像标签与回滚：

- 每次发布打两个标签：`sha-<commit>` 与 `latest`；服务器 `.env` 里的 `IMAGE_TAG` 指向当前版本。
- 回滚 = 把 `IMAGE_TAG` 改回上一个 `sha-<commit>` 后 `docker compose -f deploy/docker-compose.prod.yml up -d`；
  部署脚本会把上一版 tag 写到服务器 `.last-good-tag` 便于对照。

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
