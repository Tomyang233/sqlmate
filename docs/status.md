# 当前状态

> 更新于 2026-12-20。只保留当前结论、阻塞和下一步；执行经过见阶段历史。

## 当前事项

阶段 8.1 · 交付验收（G8 已达成，2026-12-20）。冻结版本 tag `v1.0-final` / commit `3579167`
（历史重写前为 `36550ca`；相对 `a79ea99` 仅文档改动，`sqlmate/`、`scripts/`、`data/` 零变更）；test 67 条于 2026-12-18
只跑一次：EX 57/67 = 85.07%（95% bootstrap 76.12%–92.54%），执行率 98.51%，
`llm_error` 0、`gold_error` 0，未续跑、未重跑。分层：clear 40/44、ambiguous 13/15、edge 4/8；
首轮 EX 76.12% → 终态 85.07%（追问 6 条，修复触发 3 / 恢复 2 / 退化 0）。产物
`artifacts/runs/20261218T212241_m6_test67_deepseek-v4-flash-0731-w8a8_6873fa/`，
报告见 [最终评测报告](evaluations/final-report.md)（ablation 只列A0 基线与实际运行的四个对照组，A2 / A3 标「未做」）。

阶段 0–7 已收口，G1–G7 全部达成（演示录屏 2026-12-17 完成，文件不入仓库）；
阶段 7 的执行记录见 [阶段 7 历史](history/stage_7.md)。test 已按冻结版本跑过并封存，
不再用于任何选择或调参。dev 140 对照仍在：A0 76.43%、A1 85.00%、M2 v2 91.43%、
M3 87.86%、M2+M3 90.71%；报告统一用 `scripts/report_run.py`（单 run，`--ci` 给单 run 区间）与
`scripts/compare_runs.py`（逐题配对、噪声带、bootstrap `seed=42`）生成，不手抄数字。

## 下一步

2026-12-19 已用留存产物复算 6 个 run 与 4 组 dev 配对比较，test 未重跑。README
已有录屏 Release 地址。2026-12-20 已处理 G8 的两处硬伤、完成历史重写后的重新推送，
并按 G8 逐条复核交付物（结论：五条全部达成）：

1. **公网交付（已完成）**：录屏资产 200（5,589,935 字节），画面无凭据与 test 样本；
   证据页 `sqlmate-evidence.pages.dev` 可访问，`/evidence/index.json` 只有 4 个 dev run（n=140），
   无 `test` 字样。快照生成于 2026-12-18 20:47，早于 test 运行，dev 数字此后未重跑。
2. **仓库公开边界（已完成）**：`data/eval/gold.json` 已拆为公开 `data/eval/dev.json`（140 条）
   与仓库外私有 `test.json`（67 条，`/home/yyy/apps/sqlmate-private/`，含原始快照与历史 bundle 备份）；
   `.gitignore` 增加 `data/eval/test*.json` 兜底。已用 `git filter-repo` 从全部历史版本过滤 test 条目
   并统一改名为 `dev.json`（23 个提交、作者与日期均保留；全历史检索 test 题干 0/67 命中）。
   hash 映射：`36550ca→3579167`、`4d5a17f→a79ea99`、`005142d→96d4e81`、`55889a5→22dd2fd`。
   已推送到 `https://github.com/Tomyang233/sqlmate`（tag `v1.0-final` → `3579167`），
   旧仓库改名 `sqlmate-legacy` 并转私有（匿名访问 404）；推送后用镜像克隆复核：全历史无 test 条目，
   根目录只有 `.env.example`，`data/eval/` 仅 dev / smoke 与客户池文件。
3. **复算产物与区间（已完成）**：`report_run.py --ci` 现覆盖 EX、执行率与延迟（均值 / P50 / P95）
   的 95% bootstrap，并从 `items.jsonl` 与 `summary.json` 互校；`compare_runs.py` 新增
   `--dataset-content-sha256`，用于数据集重打包后的跨版本配对，报告头会写明迁移声明。
   对外入口已补齐：Release 资产 `artifacts-dev-v1`（386,008 字节，sha256 `77993c7d…b4eb`）含
   5 个 dev run 的完整记录，README 与
   [最终评测报告](evaluations/final-report.md#复算已有产物) 给出下载、解压与复算命令；
   解压后跑 `report_run.py --ci` 已实测复现 A0 的 EX 76.43%、执行率 97.86%、延迟 11.70s/62.12s。
   test 逐题记录仍只在授权环境，不随包分发。

阶段 7 的验收记录见历史。真实部署卷的两张指标表写入仍待验证。若启用公网指标看板或错误上报，
对应配置为 `WEB_METRICS_TOKEN`、后端 `SENTRY_DSN` 和前端 `VITE_SENTRY_DSN`。
面试前按 [部署说明](deployment.md) 5.1 启动 Compose 与临时隧道，现有数据卷可复用。

环境：本地数据卷口令已同步（`olist_ro`，2026-12-18），smoke 10/10 EX；
公网证据页已于阶段 7 实测可访问，本次待复验；前端开发与构建需 Node 20+。

## 已知问题

- test 已按冻结版本跑过一次并封存：不再用 test 校验改动、调参或选 few-shot 示例；
  之后若改 prompt / 口径 / 检测修复阈值或计分代码，一律视为新实验，且没有第二次 test。
- test 67 失败 10 条以语义为主（wrong_join_path 3、wrong_time_basis 2、
  wrong_aggregation_grain 2、wrong_filter 1、ambiguous_intent 1），执行错误 1 条
  （1 条 edge 样本期望 `syntax_error`、实得 `execution_error`）；检测触发 11 条分歧中
  6 条追问（oracle 判 matched）、5 条因槽位与 gold 标注不一致降级回退。
- 检测 v2 仍有两处边界：ambiguous_013 的两种时间解释在该客户数据上结果相等，
  按「无分歧不追问」保持不检测；ambiguous_025 被检测为 `amount_basis`，
  但数据集标注为 `sales_amount`，评测 oracle 会判 wrong_slot 并回退。
- 评测运行偶发网关限流：dev140 与组合 run 各有 9 / 5 条 `llm_error`，
  已按「剔除失败记录后 `--resume`」复跑；test 本次 `llm_error` 为 0，未触发续跑。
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

- 历史：[阶段 0](history/stage_0.md) · [阶段 1](history/stage_1.md) ·
  [阶段 2](history/stage_2.md) · [阶段 3](history/stage_3.md) ·
  [阶段 4](history/stage_4.md) · [阶段 5](history/stage_5.md) ·
  [阶段 6](history/stage_6.md) · [阶段 7](history/stage_7.md)
- 规则与命令：[评测协议](evaluation.md) · [数据与数据库](data.md)
- 架构：[总览](architecture.md) · [Agent 流程](architecture/agent-flow.md) ·
  [契约与运行约束](architecture/contracts.md)

架构子文档统一放在 `docs/architecture/`，由总览链接进入，直接维护，无需拆分清单。
