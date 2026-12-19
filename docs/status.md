# 当前状态

> 更新于 2026-12-18。只保留当前结论、阻塞和下一步；执行经过见阶段历史。

## 当前事项

阶段 8.1 · 交付材料（材料已生成，待补录屏链接）。冻结版本 tag `v1.0-final` / commit `36550ca`
（相对 `4d5a17f` 仅文档改动，`sqlmate/`、`scripts/`、`data/` 零变更）；test 67 条于 2026-12-18
只跑一次：EX 57/67 = 85.07%（95% bootstrap 76.12%–92.54%），执行率 98.51%，
`llm_error` 0、`gold_error` 0，未续跑、未重跑。分层：clear 40/44、ambiguous 13/15、edge 4/8；
首轮 EX 76.12% → 终态 85.07%（追问 6 条，修复触发 3 / 恢复 2 / 退化 0）。产物
`artifacts/runs/20261218T212241_m6_test67_deepseek-v4-flash-0731-w8a8_6873fa/`，
报告见 [最终评测报告](evaluations/final-report.md)（ablation 只列真实跑过的四组，A2 / A3 标「未做」）。

阶段 0–7 已收口，G1–G7 全部达成（演示录屏 2026-12-17 完成，文件不入仓库）；
阶段 7 的执行记录见 [阶段 7 历史](history/stage_7.md)。test 已按冻结版本跑过并封存，
不再用于任何选择或调参。dev 140 对照仍在：A0 76.43%、A1 85.00%、M2 v2 91.43%、
M3 87.86%、M2+M3 90.71%；报告统一用 `scripts/report_run.py`（单 run，`--ci` 给单 run 区间）与
`scripts/compare_runs.py`（逐题配对、噪声带、bootstrap `seed=42`）生成，不手抄数字。

## 下一步

8.1 材料已生成（2026-12-18），G8 还差「录屏链接写入 README」一项：

1. **交付材料**（8.1）：[架构：在线主链路与运行边界](architecture.md#在线主链路与运行边界)
   （主链路图、runner / graph 边界、三个账号、全量快照与「裁剪库不用于 EX」）、
   [在线 API 契约](architecture/api-contract.md)（端点 / SSE 事件 / 错误码 / 状态机；
   常量在 `sqlmate/web/contract.py`，由 `tests/unit/test_web_contract.py` 双向校验）、
   [README 复现顺序](../README.md#复现顺序交付核对)；简历条目已在对话交付，不入仓库。
2. **待本人完成**：把录屏真实链接替换 README 里的 `待填录屏链接` 占位，并核对画面无凭据、
   无 test 样本；否则 G8 的「材料可点开」一项不闭合。
3. 7.2 收尾：公网部署设置 `WEB_METRICS_TOKEN` 与前后端 `SENTRY_DSN`（留空即禁用），
   并在真实数据卷跑一次 `scripts/metrics_report.py` 确认两张指标表可写。
4. 面试前按 [deployment.md](deployment.md) 5.1 重开 `docker compose up -d` 与
   `cloudflared` 隧道（数据卷已保留、无需重新导数）；录屏已于 2026-12-17 完成，无需重录。

环境：本地数据卷口令已同步（`olist_ro`，2026-12-18），smoke 10/10 EX；
公网证据页 `https://sqlmate-evidence.pages.dev` 可点开；前端开发与构建需 Node 20+。

## 已知问题

- README 的演示录屏链接仍是 `待填录屏链接` 占位（录屏文件不入库），G8 闭合前需替换为真实地址。
- test 已按冻结版本跑过一次并封存：不再用 test 校验改动、调参或选 few-shot 示例；
  之后若改 prompt / 口径 / 检测修复阈值或计分代码，一律视为新实验，且没有第二次 test。
- test 67 失败 10 条以语义为主（wrong_join_path 3、wrong_time_basis 2、
  wrong_aggregation_grain 2、wrong_filter 1、ambiguous_intent 1），执行错误 1 条
  （edge_018 期望 `syntax_error`、实得 `execution_error`）；检测触发 11 条分歧中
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
  模型、seed、温度、数据库快照与代码 hash 必须一致，否则只报不可配对原因。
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
