# 当前状态

> 更新于 2026-12-29。当前结论、阻塞和下一步见本页，执行经过见阶段历史。

## 当前事项

v2.4 · 已收口。本地 Qwen 在三档并发的 TTFT 中位数与 P95 均低于学校网关 DeepSeek。并发 2 的网关端到端 P95 更低、成功 QPS 更高。保留网关一次超时。驱动修复后本地复跑补采的 GPU 1 峰值在三档均为 9536 MiB，网关显存不可用。结论限于本次两套端到端服务配置。[对照报告与复验命令](../experiments/v2_vllm/v2-vllm-report.md)

阶段 7.1 · CI/CD 修复已收口（2026-12-29）。[已验] 提交 `fe22c27` 的 CI 和手动 CD 均通过，API 镜像已发布到 GHCR。SSH 按默认设置跳过，Node.js 20 弃用和 SSH 配置不完整两条警告均已消除。见[远程验收记录](history/stage_7.md#发布工作流修复与远程验收)。

阶段 7.2 · [已验] 真实部署卷指标表补建与写入验证已完成。`193678c` 修复验证脚本的类型错误，[CI 52458591703](https://github.com/Tomyang233/sqlmate/actions/runs/52458591703) 通过。Pyright 0 错误，pytest 1156 通过、28 跳过、1 条弃用告警。见[验收记录](history/stage_7.md#指标表补建与远程验收)。

阶段 8.1 · v1 已归档，交付与最终评测见 [阶段 8 历史](history/stage_8.md)。
v2.2 · **Planning 默认关闭，不与 RAG 组合开启**。[v6 dev 140 双臂配对](../artifacts/runs/v2-planning-retest-v6/planning-pair-report.md)是当前最新有效结果，九项门通过六项；总体 EX 不退、总 token 和端到端墙钟 P95 三项未通过。工具、共享预算、回退、轨迹与离线回放仍按[工具契约](planning-tools.md)保留。已完成[残差与工具必要性复核](history/v2_2.md#v6-残差与工具必要性复核2026-12-28收口)：8 题对转错均为语义口径，模型主动工具调用为 0，故停止 v7 解耦迭代，方案标为[已评估·暂缓](evaluations/planning-pacing-decoupling-plan.md)。

- [已验] 总体 EX 130/140 → 126/140（−2.86 pp），错转对 4、对转错 8；edge EX 21/22 → 21/22。两臂总体执行均为 140/140，edge 执行均为 22/22。总 token +21.75%（上限 +20%），端到端墙钟 P95 +35.01%（上限 +25%）。运行无外部调用故障。[v6 归档](history/v2_2.md#planning-v6-dev-140-结果)
- [已验] v6 原始轨迹中，149 次 `try_sql` 均由 `submit` 隐式触发，25 次 `sample_values` 均为服务端必做探查；模型主动 `action=tool`、`schema`、`inspect_shape` 和 `probe_constraint_mismatch` 均为 0。本轮未展示模型自主工具调用收益，不能将定向诊断修复归因于新增约束。
- [已验] 当前有效计划与 v6 `retest-plan.json` 完全一致，配对 ID 为 `ddb1059265de407acb628c9667917ae38426a17f5dd2620fc4ed0196710c3d0a`。Planning 专项 168 项通过；报告可离线重建，退出码 2 对应上述验收门失败。
- [已验] v2.2 收口提交为 `68528618c0400dc6f9c9697e6e6663aafbd65dd7`，工作区干净，代码与运行配置树 SHA-256 为 `a7d48a9c817df9e5d771105ea9905fb3ff968e4e8ef48a9c399fa1ea4b535879`（235 个文件）。前端 HEAD 为 `ebd6aa977d5311231a1fc4f8badbd0699780dffc`，工作区干净。该提交是收口版本，不等同 v6 运行时刻的代码树；范围、算法和限制见[代码版本记录](history/v2_2.md#复核时代码版本2026-12-28)。
- [已验] 后续类型修复已提交为 `3e91d1b`。该修复对应的验证记录为 `uv run pyright` 从 266 个 strict 错误降到 `0 errors, 0 warnings`，`uv run pytest` 为 1153 通过、28 跳过、1 条依赖弃用告警。修复涉及类型注解、psycopg 行工厂用法和等价改写，并将 `_build_meta`、`_validate_comparable` 改为公开名 `build_meta`、`validate_comparable`。

v2.1 · RAG 已收口（2026-12-21）。原始有效配对在 `artifacts/runs/v2-rag-pair-rerun/`，通过引用与 token 两项门，EX 净减 3 题。新配对在 `artifacts/runs/v2-rag-threshold/`，两臂各 140 题且 0 条 `llm_error`。已核对冻结探针、配对计划及逐题记录，只调整 `min_similarity`，top-k 仍为 4，prompt、模型与知识快照一致。

- **独立探针**：0.50 召回 5/5、拒收 4/5。**0.55** 是冻结网格中首个合格的更严格阈值，召回与拒收均为 5/5。六道退化题未参与阈值选择。
- **dev 140**：五项门全部通过。终态 EX 从 125/140（89.29%）升至 132/140（94.29%），错转对 7 题、对转错 0 题，配对 95% CI 为 +1.43 至 +8.57 pp。首轮口径类错误 18 → 13。68 条生成引用及 12 个带来源的澄清选项无引用或轨迹问题。总 token +4.02%（上限 20%），单题墙钟 P95 50.227s → 48.204s（−4.03%，上限 +25%）。命中 108、未命中 32、故障回退 0。
- **原始 RAG 转对题**：保留 1/3。新配对中 `ambiguous_006` 仍错转对，`ambiguous_014`、`clear_106` 两臂均错。
- **测试验证**：本机 `uv run pytest` 除 28 个条件跳过用例外均通过。 默认阈值固化后，本环境回归 773 项通过、28 项条件跳过、46 项 TestClient 用例因 socket 限制临时排除。真实 smoke 中业务库连接不可用且缺少模型凭据，未发起模型调用。

## 下一步

v2.2 · [已验] 收口提交 `6852861` 的[宿主机全量 pytest](history/v2_2.md#宿主机回归验收) 为 1172 通过、9 跳过，集成测试 29 通过、0 跳过。Planning 保持默认关闭，test 保持封存。v7 解耦方案[已评估·暂缓](evaluations/planning-pacing-decoupling-plan.md)。若重启 Planning，须先给出可证伪的自主工具收益方案（v6 主动工具调用为 0）。

v2.3.1 已接入 [D22 Web 和 PostgreSQL 会话](architecture/memory-preferences.md#web-演示接入)，由 `WEB_D22_ENABLED` 启用。只开放「近一月热销商品」与「本人订单」，敏感查询默认拒绝。[宿主机隔离 PostgreSQL 验收](history/v2_3.md#v231-web-与会话接入)已通过，覆盖 `10` 重复迁移、会话恢复、并发作答、跨用户隔离、撤销、偏好归属和两条模板的实际返回行与列。

[Web 偏好删除专项](../db/migration-test/README.md#web-偏好删除专项)已由维护者确认通过。删除后键不可见，旧待确认项返回 `404`，重放后键仍不可见。

v2.3.2 已接入 [D22 本人订单的默认时间范围与澄清选项排序](architecture/memory-preferences.md#默认值与选项顺序)。`WEB_D22_MEMORY_ENABLED` 默认关闭。偏好读取设有 2 秒连接超时和 1 秒语句超时。48 项相关离线测试通过，覆盖跨会话采用、显式口径优先、必答澄清、关闭、缺失、失效及读取错误回退，以及删除后在新旧会话回退。

维护者已确认 [v2.3.2 Web 回退宿主机验收](history/v2_3.md#v232-web-回退验收)通过。完整 D22 Web 脚本在隔离 PostgreSQL 核对了 Memory 关闭、偏好缺失或不适用、偏好表锁超时、解锁后恢复，以及删除后新旧会话的澄清选项、默认项和实际订单返回行。

维护者回传 [D22 Web 补充验收](history/v2_3.md#v231-与-v232-web-补充验收)通过结果。v2.3.1 的跨会话偏好确认与拒绝、跨用户与匿名隔离、绑定冲突及撤销改绑验收门已勾选。v2.3.2 的默认值采纳、显式口径优先、必答澄清和查询范围隔离已通过。[常用客户隔离模板](architecture/memory-preferences.md#常用客户隔离验收)已实现，单测覆盖默认采纳、排序、显式选择、撤权、删除、读失败及全局跳过。扩展回归 925 项通过、28 项跳过，该轮排除了 CLI 和六个包含 TestClient 的模块。维护者已回传 [常用客户偏好宿主机隔离 PostgreSQL 验收](history/v2_3.md#v232-常用客户偏好隔离验收)通过结果，实际订单行和偏好表锁回退已核对，v2.3.2 常用客户偏好验收门已勾选。

v2.3.3 已完成 [Memory 轨迹与离线复核](architecture/memory-preferences.md#轨迹记录与离线复核)。开关两种状态各复核 10 条合成轨迹，验证直接采纳、作答覆盖、未命中、读失败回退及待澄清终态。116 项相关测试通过，包括依赖边界、旧产物续跑与现有 EX、澄清汇总。扩展回归 919 项通过、28 项跳过，该轮排除了 CLI 模块和六个包含 TestClient 的模块。全量测试在 TestClient 用例出现阻塞。常规 smoke 因业务库不可达且缺少模型凭据未完成。

v2.3.4 已完成 [dev 10 对跨会话 Memory 正式双臂验收](evaluations/memory-pair.md#正式-postgresql-结果)。维护者在宿主机隔离 PostgreSQL 完成评测，逐题产物离线复核通过。可复用组平均澄清轮次 1.0 → 0.0，全体 0.9 → 0.7，误追问 2/3 → 0/3，双臂终态 EX 均为 10/10。开启臂命中 3 题、采纳 2 题，作答覆盖 1 题。验收门已勾选，Memory 保持默认关闭。见 [v2.3 配对记录](history/v2_3.md#v234-跨会话-memory-配对评测)。

v2.3.4 配对评测和隔离执行入口的 testteeth 增量变异检查检出 283/285 个变异体，两个存活变异在冻结配对契约下等价。配对回归 49 项通过。见 [增量变异复核](evaluations/memory-pair.md#增量变异复核)。

Web 模块已按 [演示与偏好、在线会话、结果呈现](architecture.md#分层与入口)归类。部署入口仍为 `sqlmate.web.app:app`。维护者回传搬迁后的完整 pytest 为 1000 项通过、28 项跳过、1 条告警，耗时 90.02 秒，包含此前沙箱未运行的 46 项 TestClient 用例。搬迁后的 D22 Web 隔离 PostgreSQL 复验也已通过。见 [Web 模块搬迁后复验](history/v2_3.md#web-模块搬迁后复验)。

阶段 7.2 · [已验] [指标表验证脚本](../scripts/verify_web_metrics_tables.py) 已确认真实部署卷的两张指标表可写，测试行已清理，看板聚合通过。公网看板鉴权与可选错误上报见[部署说明](deployment.md)。

阶段 7.1 · [妥协] 为减少长期公网暴露风险，交互 Demo 仅在面试前后按需启动 Compose 和临时隧道，结束后关闭隧道。操作见[部署说明](deployment.md)第 5.1 节。前端开发与构建需 Node 20+。

## 已知问题

- 阶段 7.1 · [妥协] 暂不安排长期公网部署。生产服务器 SSH 部署、部署后健康检查与回滚恢复尚未实测，如决定上线再做实机验收。
- v2.2 复验第二轮（`artifacts/runs/v2-planning-retest-current/`）判为无效：12/140 条
  `planning_time_budget`/`tool_timeout`（单次调用卡满 45s、0 token），另有 16 道语义对转错，
  其中 13 道把月粒度 `date_trunc` 写成 `::date`。判定与修复见
  [Planning 退化归因](evaluations/planning-regressions.md#复验第二轮2026-12-22判定无效)；
  原 v2.2 结论不变，Planning 仍默认关闭。
- 历史配对的 `system_prompt_hash` 只覆盖 `generate.SYSTEM_PROMPT`。新版复验另有 Planning 提示词指纹，历史目录继续按原口径回放。
- 配置单测已隔离继承的 `SQLMATE_DSN`，默认值断言不再受本地数据库配置影响。以 `HEAD~1` 为基线的配置模块变异检查检出 8/9 个变异体，`knowledge_enabled` 默认值翻转仍能通过配置单测。
- test 已按冻结版本跑过一次并封存：不再用 test 校验改动、调参或选 few-shot 示例；
  之后若改 prompt / 口径 / 检测修复阈值或计分代码，一律视为新实验，且没有第二次 test。
- 检测比较器归属及低优先级归因负向用例、歧义标签精化按需处理。样本诊断见 [阶段 4](history/stage_4.md#后续记录的检测边界)。
- v2.1.5 RAG 六个退化题已定位：6 题共注入 21 条知识，约 17 条与题目无关
  （阈值 0.5 偏松、`top_k=4` 固定配额，`clear_099`/`ambiguous_011`/`ambiguous_013` 四条约全无关）。
  `clear_030`/`ambiguous_008`/`edge_005` 把参考条目当成过滤、客户范围与行数约束
  （出现 `WHERE ... IS NULL`、`<用户ID>` 占位符、`LIMIT 100`）；`ambiguous_011`/`ambiguous_013`
  的时间窗口被噪声带偏（改用数据最大时间或自然月替代 30 天窗口），其中 `ambiguous_011`
  v1 首轮也错、靠澄清纠正，RAG 在澄清后再次回到错误口径；`clear_099` 是 `DATE_TRUNC`
  返回 timestamp、与 gold 的 date 判不等，语义等价但不给分。
- 成本守卫超限时记录当前题后中止并返回码 2，校准脚本保留已处理样本。见 [评测协议](evaluation.md)。
- 结论模板、结果行不落盘及配对限制见 [阶段 6 归档](history/stage_6.md#归档时的问题与验证限制)。
- 数据库角色口令、会话持久化、已有卷迁移与指标表配置见 [部署说明](deployment.md)和 [数据说明](data.md)。
- `/api/health/ready` 的数据库探针在连接失败时可能等待数秒。
- 前端依赖导致构建体积超过 Vite 提示阈值，属已知取舍。
- 限流多 worker 一致性依赖 `WEB_STATE_DSN` 指向的 PG 计数表（`rate_counters`）；
  未配置时降级为单进程内存计数，重启丢失且多 worker 限额被放大，仅可用于本地
  开发，不满足公网验收。
- [妥协] [SC-010](spotchecks/sc-010.md) 的三道 Simple 题按管理员已知表列信息的场景保留，解读结果时须考虑题干提供的提示。
- [已验] [README](../README.md) 已列出演示录屏链接。静态证据页不会自动更新，如需展示新 run，按[阶段 7 记录](history/stage_7.md#归档时的问题与验证限制)重新导出、构建和发布。

## 历史与协议入口

- 阶段 7.1：[CI/CD 修复与远程验收](history/stage_7.md#发布工作流修复与远程验收) · [手动发布](deployment.md#手动发布) · [服务器更新与回滚](deployment.md#服务器更新与回滚)
- 阶段 7.2：[指标表补建与远程验收](history/stage_7.md#指标表补建与远程验收)
- v2.2：[收口版本宿主机回归验收](history/v2_2.md#宿主机回归验收)
- v2 历史：[v2.1 RAG](history/v2_1.md) · [v2.2 Planning](history/v2_2.md) · [v2.3 Memory](history/v2_3.md) · [v2.4 推理侧实证](history/v2_4.md)
- v2.4 实证：[双端冻结协议](../experiments/v2_vllm/v2-vllm-workload.md) · [服务侧对照报告](../experiments/v2_vllm/v2-vllm-report.md)
- v1 历史：[阶段 0](history/stage_0.md) · [阶段 1](history/stage_1.md) ·
  [阶段 2](history/stage_2.md) · [阶段 3](history/stage_3.md) ·
  [阶段 4](history/stage_4.md) · [阶段 5](history/stage_5.md) ·
  [阶段 6](history/stage_6.md) · [阶段 7](history/stage_7.md) · [阶段 8](history/stage_8.md)
- 规则与命令：[评测协议](evaluation.md) · [数据与数据库](data.md)
- 架构：[总览](architecture.md) · [Agent 流程](architecture/agent-flow.md) ·
  [契约与运行约束](architecture/contracts.md)

架构子文档统一放在 `docs/architecture/`，由总览链接进入，直接维护，无需拆分清单。
