# 当前状态

> 更新于 2026-12-24。只保留当前结论、阻塞和下一步；执行经过见阶段历史。

## 当前事项

阶段 8.1 · v1 已归档，交付与最终评测见 [阶段 8 历史](history/stage_8.md)。
v2.2 · Planning 已收尾，保持默认关闭。dev 140 复验墙钟 P95 从 42.265 秒降至 32.718 秒（−22.59%），满足增幅 ≤ 25% 的门槛。Edge 执行成功率 22/22 → 22/22，对照已满分，满足复验不退门；edge EX 20/22 → 20/22。总体 EX 127/140 → 125/140（错转对 3、对转错 5），未通过零下降门。后续定向单题验证通过 4 题，clear_097 暂停追修，clear_089 的墙钟预算问题仍保留。详见 [v2.2 归档](history/v2_2.md)。

v2.1 · RAG 已收口（2026-12-21）。原始有效配对在 `artifacts/runs/v2-rag-pair-rerun/`，通过引用与 token 两项门，EX 净减 3 题。新配对在 `artifacts/runs/v2-rag-threshold/`，两臂各 140 题且 0 条 `llm_error`。已核对冻结探针、配对计划及逐题记录，只调整 `min_similarity`，top-k 仍为 4，prompt、模型与知识快照一致。

- **独立探针**：0.50 召回 5/5、拒收 4/5。**0.55** 是冻结网格中首个合格的更严格阈值，召回与拒收均为 5/5。六道退化题未参与阈值选择。
- **dev 140**：五项门全部通过。终态 EX 从 125/140（89.29%）升至 132/140（94.29%），错转对 7 题、对转错 0 题，配对 95% CI 为 +1.43 至 +8.57 pp。首轮口径类错误 18 → 13。68 条生成引用及 12 个带来源的澄清选项无引用或轨迹问题。总 token +4.02%（上限 20%），单题墙钟 P95 50.227s → 48.204s（−4.03%，上限 +25%）。命中 108、未命中 32、故障回退 0。
- **原始 RAG 转对题**：保留 1/3。新配对中 `ambiguous_006` 仍错转对，`ambiguous_014`、`clear_106` 两臂均错。
- **测试验证**：本机 `uv run pytest` 除 28 个条件跳过用例外均通过。 默认阈值固化后，本环境回归 773 项通过、28 项条件跳过、46 项 TestClient 用例因 socket 限制临时排除。真实 smoke 中业务库连接不可用且缺少模型凭据，未发起模型调用。

## 下一步

从 [v2.2 归档](history/v2_2.md#交接)与 [v2 计划](v2-plan.md)接续。暂缓 clear_097 与 dev 140 全量复跑，保留原验收结论。若重新评估 Planning，先确定当前版本的冻结验收口径；test 保持封存。

v2.3.1 已接入 [D22 Web 和 PostgreSQL 会话](architecture/memory-preferences.md#web-演示接入)，由 `WEB_D22_ENABLED` 启用。只开放「近一月热销商品」与「本人订单」，敏感查询默认拒绝。[宿主机隔离 PostgreSQL 验收](history/stage_8.md#v231-web-与会话接入)已通过，覆盖 `10` 重复迁移、会话恢复、并发作答、跨用户隔离、撤销、偏好归属和两条模板的实际返回行与列。

[Web 偏好删除专项](../db/migration-test/README.md#web-偏好删除专项)已由维护者确认通过。删除后键不可见，旧待确认项返回 `404`，重放后键仍不可见。

v2.3.2 已接入 [D22 本人订单的默认时间范围与澄清选项排序](architecture/memory-preferences.md#默认值与选项顺序)。`WEB_D22_MEMORY_ENABLED` 默认关闭。偏好读取设有 2 秒连接超时和 1 秒语句超时。48 项相关离线测试通过，覆盖跨会话采用、显式口径优先、必答澄清、关闭、缺失、失效及读取错误回退，以及删除后在新旧会话回退。

维护者已确认 [v2.3.2 Web 回退宿主机验收](history/stage_8.md#v232-web-回退验收)通过。完整 D22 Web 脚本在隔离 PostgreSQL 核对了 Memory 关闭、偏好缺失或不适用、偏好表锁超时、解锁后恢复，以及删除后新旧会话的澄清选项、默认项和实际订单返回行。

维护者回传 [D22 Web 补充验收](history/stage_8.md#v231-与-v232-web-补充验收)通过结果。v2.3.1 的跨会话偏好确认与拒绝、跨用户与匿名隔离、绑定冲突及撤销改绑验收门已勾选。v2.3.2 的默认值采纳、显式口径优先、必答澄清和查询范围隔离已通过。[常用客户隔离模板](architecture/memory-preferences.md#常用客户隔离验收)已实现，单测覆盖默认采纳、排序、显式选择、撤权、删除、读失败及全局跳过。扩展回归 925 项通过、28 项跳过，该轮排除了 CLI 和六个包含 TestClient 的模块。维护者已回传 [常用客户偏好宿主机隔离 PostgreSQL 验收](history/stage_8.md#v232-常用客户偏好隔离验收)通过结果，实际订单行和偏好表锁回退已核对，v2.3.2 常用客户偏好验收门已勾选。

v2.3.3 已完成 [Memory 轨迹与离线复核](architecture/memory-preferences.md#轨迹记录与离线复核)。开关两种状态各复核 10 条合成轨迹，验证直接采纳、作答覆盖、未命中、读失败回退及待澄清终态。116 项相关测试通过，包括依赖边界、旧产物续跑与现有 EX、澄清汇总。扩展回归 919 项通过、28 项跳过，该轮排除了 CLI 模块和六个包含 TestClient 的模块。全量测试在 TestClient 用例出现阻塞。常规 smoke 因业务库不可达且缺少模型凭据未完成。

v2.3.4 已完成 [dev 10 对跨会话 Memory 正式双臂验收](evaluations/memory-pair.md#正式-postgresql-结果)。维护者在宿主机隔离 PostgreSQL 完成评测，逐题产物离线复核通过。可复用组平均澄清轮次 1.0 → 0.0，全体 0.9 → 0.7，误追问 2/3 → 0/3，双臂终态 EX 均为 10/10。开启臂命中 3 题、采纳 2 题，作答覆盖 1 题。验收门已勾选，Memory 保持默认关闭。见 [阶段 8 配对记录](history/stage_8.md#v234-跨会话-memory-配对评测)。

v2.3.4 配对评测和隔离执行入口的 testteeth 增量变异检查检出 283/285 个变异体，两个存活变异在冻结配对契约下等价。配对回归 49 项通过。见 [增量变异复核](evaluations/memory-pair.md#增量变异复核)。

Web 模块已按 [演示与偏好、在线会话、结果呈现](architecture.md#分层与入口)归类。部署入口仍为 `sqlmate.web.app:app`。维护者回传搬迁后的完整 pytest 为 1000 项通过、28 项跳过、1 条告警，耗时 90.02 秒，包含此前沙箱未运行的 46 项 TestClient 用例。搬迁后的 D22 Web 隔离 PostgreSQL 复验也已通过。见 [Web 模块搬迁后复验](history/stage_8.md#web-模块搬迁后复验)。

阶段 7 的验收记录见历史。真实部署卷的两张指标表写入仍待验证。若启用公网指标看板或错误上报，
对应配置为 `WEB_METRICS_TOKEN`、后端 `SENTRY_DSN` 和前端 `VITE_SENTRY_DSN`。
面试前按 [部署说明](deployment.md) 5.1 启动 Compose 与临时隧道，现有数据卷可复用。

环境：本地数据卷口令已同步（`olist_ro`，2026-12-18），smoke 10/10 EX；
公网证据页的交付复核记录见 [阶段 8 历史](history/stage_8.md)；前端开发与构建需 Node 20+。

## 已知问题

- test 已按冻结版本跑过一次并封存：不再用 test 校验改动、调参或选 few-shot 示例；
  之后若改 prompt / 口径 / 检测修复阈值或计分代码，一律视为新实验，且没有第二次 test。
- 检测 v2 仍有两处边界：ambiguous_013 的两种时间解释在该客户数据上结果相等，
  按「无分歧不追问」保持不检测；ambiguous_025 被检测为 `amount_basis`，
  但数据集标注为 `sales_amount`，评测 oracle 会判 wrong_slot 并回退。
- 评测运行偶发网关限流：dev140 与组合 run 各有 9 / 5 条 `llm_error`，
  已按「剔除失败记录后 `--resume`」复跑；test 本次 `llm_error` 为 0，未触发续跑。
- v2.1.5 RAG 六个退化题已定位：6 题共注入 21 条知识，约 17 条与题目无关
  （阈值 0.5 偏松、`top_k=4` 固定配额，`clear_099`/`ambiguous_011`/`ambiguous_013` 四条约全无关）。
  `clear_030`/`ambiguous_008`/`edge_005` 把参考条目当成过滤、客户范围与行数约束
  （出现 `WHERE ... IS NULL`、`<用户ID>` 占位符、`LIMIT 100`）；`ambiguous_011`/`ambiguous_013`
  的时间窗口被噪声带偏（改用数据最大时间或自然月替代 30 天窗口），其中 `ambiguous_011`
  v1 首轮也错、靠澄清纠正，RAG 在澄清后再次回到错误口径；`clear_099` 是 `DATE_TRUNC`
  返回 timestamp、与 gold 的 date 判不等，语义等价但不给分。
- 成本守卫生效：`--max-total-tokens` 在记录当前题后中止并返回码 2，
  `scripts/calibrate_detection.py` 同名参数超限时保留已处理样本。
- 检测比较器归属仍待整理；低优先的归因负向用例和部分歧义标签精化按需处理。
- 6.1 结论按结果集模板生成（单行值 / 最高最低），不做自由改写；措辞偏机械是
  已知取舍，换来可复现与零幻觉。
- 评测产物不落盘结果行：证据页「答案」块只展示行数 / 是否截断 / 耗时与折叠 SQL，
  D 组只对比行数与结果哈希；列 / 行级差异不可还原。这是既有产物的取舍，不回改历史 run。
- 证据页配对比较允许 stage 不同（如 M2 → M2+M3，stage 即实验变量），但数据集 hash、
  fast 切片、模型配置、数据库快照、schema 与 system prompt hash 必须一致，否则只报不可配对原因。
- 执行错误样本较少，修复率只报方向；网关延迟尖峰对 P95 的影响仍需更多样本判断。
- 本地数据卷口令：`db/init` 用占位符建 `olist_ro` / `olist_state` / `olist_session`，
  若 `.env` 已配真实口令，`down -v` 重建卷后需用管理员 `ALTER ROLE ... PASSWORD` 同步，
  否则沙箱全部 `connection_error`、图入口 `SESSION_DSN` 认证失败。2026-12-18 已同步
  `olist_ro` 并为 `olist_session` 轮换本地口令（口令不入库、不写文档）。
- 会话 UI 的澄清续跑：内存实现（未配置 `SESSION_DSN`）仍复用检测结论但会重跑基线生成
  （多一次模型调用）；配置 `SESSION_DSN` 的图入口由 `interrupt()` / `Command(resume=...)`
  承接，恢复实测不重跑首轮、token 与单请求路径相同。
- 前端开发与构建需要 Node 20+，本机默认 Node 为 12，需先用 nvm 切换；
  启动命令见 [AGENTS.md](../AGENTS.md)。
- 指标表 `web_request_metrics` / `web_llm_usage` 只在空数据卷初始化时创建；
  已有卷需执行 `docker compose down -v` 重建（会丢数据）或手工补跑
  `db/init/06_web_metrics.sql`，否则看板接口返回 503、中间件只记日志。
- `/api/health/ready` 的业务库探针复用有界连接池的建连 / 获取超时（默认 5s 量级），
  数据库完全不可达时单次探针可能耗时数秒；容器自身健康检查用 `live`，不受影响。
- 前端打包体积因 `@sentry/react` 与 ECharts 超过 Vite 500KB 提示阈值，属已知取舍；
  无 DSN 时 Sentry 只初始化空操作，不上报。
- 限流多 worker 一致性依赖 `WEB_STATE_DSN` 指向的 PG 计数表（`rate_counters`）；
  未配置时降级为单进程内存计数，重启丢失且多 worker 限额被放大，仅可用于本地
  开发，不满足公网验收。对外长期开放前还需修改三个数据库账号初始密码并填精确 CORS 域名。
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

- v2.3 Memory 历史：[Web 回退验收](history/stage_8.md#v232-web-回退验收) · [Web 补充验收](history/stage_8.md#v231-与-v232-web-补充验收) · [Web 模块搬迁后复验](history/stage_8.md#web-模块搬迁后复验) · [常用客户偏好隔离验收](history/stage_8.md#v232-常用客户偏好隔离验收) · [跨会话配对评测](history/stage_8.md#v234-跨会话-memory-配对评测)

- v2 历史：[v2.1 RAG](history/v2_1.md) · [v2.2 Planning](history/v2_2.md) · [v2.3.1 偏好迁移验证](history/stage_8.md#v231-偏好迁移验证) · [v2.3.1 接入前授权链验证](history/stage_8.md#v231-接入前授权链验证) · [v2.3.1 Web 与会话接入](history/stage_8.md#v231-web-与会话接入)

- 历史：[阶段 0](history/stage_0.md) · [阶段 1](history/stage_1.md) ·
  [阶段 2](history/stage_2.md) · [阶段 3](history/stage_3.md) ·
  [阶段 4](history/stage_4.md) · [阶段 5](history/stage_5.md) ·
  [阶段 6](history/stage_6.md) · [阶段 7](history/stage_7.md) · [阶段 8](history/stage_8.md)
- 规则与命令：[评测协议](evaluation.md) · [数据与数据库](data.md)
- 架构：[总览](architecture.md) · [Agent 流程](architecture/agent-flow.md) ·
  [契约与运行约束](architecture/contracts.md)

架构子文档统一放在 `docs/architecture/`，由总览链接进入，直接维护，无需拆分清单。
