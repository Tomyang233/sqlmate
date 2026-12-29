# Text-to-SQL Agent 项目执行路径

> 目标岗位：全栈开发（含大模型应用）
> 项目定位：面向垂直电商库（OLIST）的中文 Text-to-SQL Agent
> 核心策略：**指标骨架（执行准确率 EX）+ 编排亮点（澄清 / 自修复）**

## 阅读入口

第 1–5 章是稳定契约，基本不动；第 6 章阶段 0–5 只保留目标、结论与链接，
验收门、易错点与勾选明细在 `docs/history/stage_N.md`；阶段 6–8 保留完整清单。按需读，不整读。

| 要做什么 | 只读这一处 |
|---|---|
| 执行某阶段任务 | 第 6 章对应小节：`rg -n '^### 阶段 N'` 定位后按行段读 |
| 判断下一步 | [当前状态](status.md)「当前事项 / 下一步」 |
| 改编号、总览或关键路径 | 第 1–5 章 |
| 查已完成阶段的验收门与陷阱 | `docs/history/stage_N.md` |
| 规划 v1 之后的能力补全 | [v2 补全计划](v2-plan.md) |

## 编号约定

本文件是任务编号的唯一来源：阶段写 `阶段 N`，阶段内编号写 `N.0`、`N.1`……；
引用任务步骤时写 `阶段 N.x`，不要只写裸字母编号。
`M0–M6` 只表示模型 / 基线版本与 run 的 `stage` 标签，不与阶段号互称；
对应关系见第 4 章阶段总览。ADR、抽查与样本编号分别见
[决策维护约定](decisions.md)、[抽查约定](spotchecks.md) 和
[数据集契约](evaluations/dataset-contract.md)。

## 1. 为什么是这个项目

EX 可量化；全栈链路可展示；OLIST 数据公开（CC BY-NC-SA，非商用）；
澄清、自修复与误差归因构成差异化。

## 2. 已锁定的设计决策

| 维度 | 决策摘要 |
|---|---|
| 数据 | OLIST 全量静态快照，约 155 万行 |
| 定位 | EX 指标骨架 + 澄清 / 自修复编排 |
| 评测 | 207 条，dev 140 / test 67；test 仅最终版一次 |
| 多轮 | 脚本化 oracle 用户模拟器，批量可复现 |
| SQL | 所有 SQL（含 gold）只经独立只读沙箱 |
| 状态机 | 评测链路自研轻量、无持久化；在线跨请求恢复归阶段 7 图编排（[D16](decisions/d16.md)），runner 不经 graph |
| 部署 | 前后端分离，FastAPI + PostgreSQL(pgvector) + 国内 LLM API |

选型理由以 [ADR](decisions.md) 为准，计分以 [评测协议](evaluation.md) 为准。

## 3. 主链路

```mermaid
flowchart LR
    A([用户问题]) --> B[澄清 + 选表]
    B --> C[SQL 生成]
    C --> D[沙箱执行校验]
    D -->|成功| E[图表 + 解释]
    D -->|失败| F[自修复重试]
    F -->|未超 N 次| C
    F -->|超限| G[降级说明 / 转人工]
```

> 沙箱是整条链路上**所有 SQL 的唯一出口**；评测时的 gold SQL 也走它，保证预测与标准结果在相同环境比较。

## 4. 阶段总览（带验收门）

| 阶段 | 核心产出 | 验收门（不过不进入下一阶段） | 依赖 |
|---|---|---|---|
| 0 数据与脚手架 | OLIST 快照 + SQL 沙箱 + EX 评测器 | 沙箱能执行并返回结构化错误；EX 比较器单测通过 | — |
| 1 评测集 | 207 条分层 gold + dev/test 切分 + 诊断骨架（落盘/归因） | 每条 gold 可执行、结果稳定；失败可落盘并归因；test 封存 | 0 |
| 2 M0 基线 | 端到端最小链路 + baseline 数字 | dev 全量跑通，有 EX / 通过率 / 延迟 | 1 |
| 3 M1 口径+检索 | 业务口径层 + schema 检索 | dev EX 提升且可归因；few-shot 全来自 dev | 2 |
| 4 M2 澄清 | 歧义检测 + 追问 + 用户模拟器 | dev Ambiguous 提升、dev Clear 误追问=0、可复现 | 3 |
| 5 M3 自修复 | 错误回灌 + 有界重试 + 修复矩阵 | dev 执行失败可恢复、首轮正确不退化、轮次有界、矩阵可解释 | 3（可与 4 并行） |
| 6 M4 可视化 | 对话页 + 图表 + 解释 + 能力证据页 | 浏览器完成「问→流式→SQL→表→图」；证据页首屏有边界声明、指标可追 run 与样本量 | 2~5 任一稳定版 |
| 7 M5 工程化 | 公网证据页 + 仓库 + CI + 会话恢复 | 证据页公网 HTTPS 可点开、README 一键启动、有限流、会话可恢复 | 6 |
| 8 M6 收口 | 评测报告 + 简历 + 录屏 | test 只跑一次、带样本量/置信区间、可复现 | 7 |

> 阶段 2–8 依次对应 M0–M6；阶段号是任务顺序，M 标签是模型 / 基线版本。

## 5. 关键路径与并行

```mermaid
flowchart LR
    P0[0 数据与脚手架] --> P1[1 评测集] --> P2[2 M0 基线] --> P3[3 M1 口径+检索]
    P3 --> P4[4 M2 澄清]
    P3 --> P5[5 M3 自修复]
    P4 --> P6[6 M4 可视化]
    P5 --> P6
    P6 --> P7[7 M5 工程化 / 部署]
    P7 --> P8[8 M6 收口]
```

- **关键路径**：`0 → 1 → 2 → 3 → 4/5 → 6 → 7 → 8`
- **可并行**：前端（阶段 6）可与阶段 4/5 并行；部署脚手架可提前搭。
- **不可颠倒**：评测集（阶段 1）必须早于基线（阶段 2），否则调模型没有标尺。
- **阶段 1 内部顺序**：诊断骨架 → 30 条冒烟 → 扩集 → 切分封存；错误分布决定优化优先级。

## 6. 分阶段执行清单

按阶段定位：[0](#stage-0) · [1](#stage-1) · [2](#stage-2) · [3](#stage-3) · [4](#stage-4) · [5](#stage-5) · [6](#stage-6) · [7](#stage-7) · [8](#stage-8)

<a id="stage-0"></a>

### 阶段 0 · 数据与脚手架

**目标**：可复现的数据快照 + 安全执行环境 + 评测器。**G0 已通过**。

- 0.0 数据与数据库：Compose 起 PostgreSQL（pgvector）、9 表 DDL（先建表，导入后加外键与索引）、`COPY` 全量约 155 万行并记快照 hash
- 0.1 SQL 沙箱与评测器：只读账号 + `statement_timeout` + 强制 `LIMIT` + 表白名单 + 结构化错误码；EX 等价比较器（列序 / 浮点 / NULL）+ pytest 脚手架

验收门、易错点与原清单：[阶段 0 历史](history/stage_0.md)。

<a id="stage-1"></a>

### 阶段 1 · 评测集（最大瓶颈，先小后大）

**目标**：诊断骨架 + 207 条分层 gold set + dev/test 切分。**G1 已通过**。

- 1.0 诊断骨架：实验落盘、执行 / 语义归因体系、首轮错误独立记录、gold 隐含口径、30 条诊断冒烟
- 1.1 扩集与切分：Clear 127 / Ambiguous 50 / Edge 30；seed=42 分层切 dev 140 / test 67；test 封存并记 hash；（可选）外部 held-out 50 未启用

失败分布只用于决定优化优先级，不用于筛选或改写已有题目，避免指标失去可比性。
验收门、易错点与原清单：[阶段 1 历史](history/stage_1.md)。

<a id="stage-2"></a>

### 阶段 2 · M0 基线

**目标**：端到端最小链路 + 可信的 baseline 数字。**G2 已通过**，M0 = 107/140（76.43%）。

- 2.0 配置与协议冻结（[M0 协议](evaluations/m0-baseline.md)）
- 2.1 dev 全量基线运行：全量 schema → 生成 SQL → 沙箱执行 → 记录，不做检索
- 2.2 基线报告：EX、执行通过率、P95 延迟、失败分布

验收门、易错点与原清单：[阶段 2 历史](history/stage_2.md)。

<a id="stage-3"></a>

### 阶段 3 · M1 业务口径层（Schema 检索条件触发）

**目标**：在 M0 零技巧基线上提升 dev EX，并让增益可归因到单一变量。
**G3 已通过**，A1.1 = 119/140（85.00%）；A2 未触发，A3 未启用。

- 3.0 冻结 M1 协议与 A0～A3 实验组，沿用 M0 模型、seed、温度与计分规则
- 3.1 失败分诊：核对 M0 的 33 条 dev 首轮失败，确认检索优先级
- 3.2 业务口径规则：3.2.1 默认包含 / 排除、3.2.2 结果形状、3.2.3 订单粒度与半连接、3.2.4 时间口径
- 3.3 口径 v1 冻结并锁 hash，完成泄漏审查与保护单测
- 3.4 口径注入可开关、hash 落盘；关闭时逐字复现 M0 prompt
- 3.5 A1 dev 全量运行，输出双向转移、归因变化、分层切片与成对 bootstrap 区间；A2 条件未触发
- 3.6 A1.1（v2）相对时间锚点修订：修复 `edge_023`、无系统性退化，M2 以 A1.1 为基线

依据：[M1 冻结与运行协议](evaluations/m1-experiments.md)；验收门、易错点与原清单：[阶段 3 历史](history/stage_3.md)。

<a id="stage-4"></a>

### 阶段 4 · M2 澄清编排

**目标**：让 Agent 在歧义处先问再答，且不把清晰问题复杂化。
**G4 已通过**（2026-12-12）；检测 v2 冻结，dev140 128/140、Ambiguous 30/35、Clear 83 误追问 0。

- 4.0 槽位与协议冻结：v1 六槽位、固定选项；运行时不得读 gold 的 `ambiguity` 与 `candidate_sqls`
- 4.1 盲检测：候选 SQL 分歧法（确定性生成 + 结果集等价比较），解析失败降级为不追问
- 4.2 追问与重生成：`max_turns=2`，异常保守降级，无静默重试
- 4.3 用户模拟器与多轮评测：4.3.1 严格脚本化作答（matched / wrong_slot / unmapped_intent）、4.3.2 单题适配按 `final_turn` 取终态、4.3.3 批量落盘与续跑、4.3.4 汇总兼容旧运行
- 4.4 计分与验收：EX@first / EX@final、双向转移、平均追问轮数与 Clear 误追问率，22 条目标集链式计分

协议细节：[澄清协议与运行入口](plans/stage-4-clarification.md)；验收门、易错点与原清单：[阶段 4 历史](history/stage_4.md)。

<a id="stage-5"></a>

### 阶段 5 · M3 自修复编排

**目标**：只对沙箱执行失败做有界修复，提升执行恢复率与 EX；gold / EX 不驱动生成或选答。
**G5 已通过**：dev140 与 A1.1 配对 85.00% → 87.86%，触发 4 / 恢复 4 / EX 修复 3 / 退化 0。

**决策依据**：沿用 `P3 → P5` 单变量路径，以 A1.1 为对照；A1.1 的 dev Edge 无首轮执行失败，
故 G5 不以 Edge-30 或 `expected_error_hit` 为门槛，小样本只报告案例与方向。

- 5.0 错误回灌与重试：`--repair` 开关、`max_repairs=2`，仅首轮执行失败触发，成功 / SQL 重复 / 达到上限 / 生成异常即停，成功采用否则回退首轮
- 5.1 误差分析矩阵：`summary.repair` 汇总触发 / 恢复 / EX 修复 / 停止原因与成本；回放与 fast=40 回归已登记

执行细节：[自修复协议与运行入口](plans/stage-5-repair.md)；验收门、易错点与原清单：[阶段 5 历史](history/stage_5.md)。

<a id="stage-6"></a>

### 阶段 6 · M4 可视化 + 解释（lite）

**目标**：对用户可看可交互，对评估者可核对；会话页完成「问 → 流式 → SQL → 表 → 图」，
能力证据页以只读方式呈现澄清、自修复与实验对比的可追溯证据。
**G6 已通过**：浏览器闭环可用，结论限 1~2 句且图型正确；证据页首屏有边界声明，
指标可追 run_id 与样本量，内部 trace 默认折叠，演示只使用 dev 样本。

**决策依据**：两类读者的信息密度需求相反——用户只要结论，评估者要判定过程。
证据页因此按「吸顶 slim Banner + 默认 3 块 + 4 个折叠组」分层，完整边界声明固定在页底；
数据只读 `artifacts/runs/` 落盘产物，避免实时重算造成漂移、变慢与不可复现。

- 6.0 图表与会话 UI：固定柱 / 折 / 饼 / 表 4 类图，ECharts + React / TS + SSE；后端仅暴露 `/api/*`，`session_id` 贯穿前端、事件与后端调用，会话状态暂存进程内存，图编排归阶段 7
- 6.1 解释与溯源：结论只读结果集并按固定模板生成，不调用模型；解析实际执行 SQL 并对齐 schema，展示所用表 / 列且标出异常引用
- 6.2 能力证据页：默认展示问题理解、澄清确认与答案，检测 / 生成 / 修复 / 判定细节归入 4 个折叠组；指标附 run_id、样本量与判定口径，配对比较校验配置并固定 bootstrap、`llm_error` 与小样本规则；页面不调模型、不重跑沙箱，不展示 test 或 `candidate_sqls`

设计与交互细节：[D17](decisions/d17.md)；验收结论与已知边界：[当前状态](status.md)。

<a id="stage-7"></a>

### 阶段 7 · M5 工程化 / 部署

**目标**：把阶段 6 的本地 Demo 变成可公开验证、可恢复、可运维的交付物：公网 HTTPS 只读证据页可直接点开，交互链路在本地一键启动
与面试窗口的临时隧道上各跑通一次，刷新或重启后会话仍可继续；固定域名与长期在线服务不在交付范围（[D19](decisions/d19.md)）。
**G7 已通过**：公网只读证据页可点开，本地一键启动与临时隧道各跑通一次交互链路并已录制演示视频；
限流 / 预算 / 脱敏 / 健康检查实测生效，跨刷新、重启与 2 worker 的会话恢复通过；test 未运行。
执行记录见 [阶段 7 历史](history/stage_7.md)。

**决策依据**：进程内会话无法跨刷新、多 worker 与重启恢复，LangGraph 只进在线服务层、由进程外 checkpointer 承接状态，评测
`runner` 保持自研轻量（[D16](decisions/d16.md)）；公网 Demo 优先保证凭据安全、成本上限与故障可追踪，裁剪数据只服务演示。
域名要花钱、校园网封入站、学校机器长期对外服务需另评估，故公网交付按「静态证据页 + 本地一键启动 + 录屏」执行，交互
Demo 只在面试窗口开隧道（[D19](decisions/d19.md)）。本阶段不调整模型、prompt、口径、检测 / 修复策略与 EX 口径，test 继续封存。

#### 7.0 接口与安全

- [x] API Key、数据库密码等凭据只由后端环境变量注入（前端产物、日志、实验产物与公开仓库均不得出现，示例只放占位符）；CORS 按部署域名精确白名单，统一请求大小与超时，API / SSE 返回结构化错误、不回传堆栈或敏感配置
- [x] 按 IP + `session_id` 限流并设置每日 token 预算；超限返回 429 或明确的预算耗尽事件，不静默重试；多 worker 下计数仍一致，不能只靠各进程内存
- [x] 所有 SQL 继续只经 `execute_sql`；沙箱使用独立只读库与 `olist_ro`，保留 `statement_timeout`、行数上限和表白名单，数据库端口不暴露公网
- [x] 证据页保持只读已有运行产物，公网入口不得触发模型重算、沙箱重跑或 test 样本展示

#### 7.1 数据库与部署

- [x] PG 使用有界连接池（Supabase pooler / pgbouncer），配置连接与获取超时；业务只读账号和会话可写账号分离
- [x] 云端 DB 可裁剪（geolocation 去重 / 限制时间范围），页面与 README 明示「演示裁剪、评测全量」并记录快照标识；裁剪库不得用于 dev / test EX 结论
- [x] 公开仓库补齐 README、环境变量示例、Docker Compose 与初始化脚本；从干净环境一键启动前端、后端和数据库，并提供健康检查、初始化顺序与停止命令
- [x] GitHub Actions CI 覆盖 `pytest`、Pyright、前端类型检查与构建；CD 仅在 CI 通过后发布，保留上一可用版本以便回滚（已实跑：CI `50052191325` 两 job 全绿；CD `50052505184` API / Web 镜像推 GHCR 成功，SSH 未配置按预期跳过；`55889a5` 修复 GHCR 小写路径）
- [x] Nginx 反代与 SSE 关缓冲在本机 1.18 实链路验证（`deploy/nginx/sqlmate.conf.template`：80 跳 HTTPS、TLS 1.2/1.3、HSTS、16k 请求上限、`proxy_buffering off`、读写超时 300s）；同一份配置供隧道反代复用
- [x] 公网只读证据页：把指定 run 导出为静态快照并托管到 Cloudflare Pages / GitHub Pages 子域（自带 HTTPS、不占自有设备）；使用 `scripts/export_evidence.py` 与前端静态 JSON 回退，导出物标注 run_id 与生成时间，不含 test 样本与 `candidate_sqls`（已发布 `https://sqlmate-evidence.pages.dev`）
- [x] 交互 Demo 用 `cloudflared` 出站隧道（`*.trycloudflare.com`，免费 HTTPS、无需公网 IP、不改路由器）临时开放，只在面试窗口开启；固定域名（DuckDNS 免费二级域 + 免费证书等）属可选，不作验收前提（已实测：HTTP/2 隧道，SSE 首事件 <1s，澄清 → 恢复 → 结果 24 行 / 图表；地址每次重启变化，录屏归 G7）

#### 7.2 可观测性

- [x] 结构化日志以 `request_id` 关联 `session_id`、路由、状态码、延迟、错误码、澄清 / 修复轮次，默认不记录凭据、问题全文与结果行；Sentry 区分 environment / release 并关联 `request_id`，上报前清敏感字段，前后端可分别追踪（`sqlmate/observability/`：context / logging / middleware；`SENTRY_DSN` 留空禁用，前端 `VITE_SENTRY_DSN`）
- [x] 成本与运行看板至少覆盖请求量、P95 延迟、限流 / 预算拦截、`llm_error`、分模型 token 与估算成本；每日消耗可与预算计数核对（`06_web_metrics.sql` + `/api/metrics/summary` + `scripts/metrics_report.py`，按天与 `rate_counters` 对账）
- [x] 存活 / 就绪检查覆盖 API、业务库与会话存储，健康检查本身不调用 LLM、不产生模型费用（`/api/health/live`、`/api/health/ready`；容器健康检查已切到 live）

#### 7.3 编排层会话恢复

- [x] `langgraph` 写入 `pyproject.toml` 直接依赖并锁版本（此前由 `langchain` 传递安装，现为直接依赖）；`session_id` 映射 `thread_id`，澄清追问用 `interrupt()` / `Command(resume=option_id)` 承接，在线入口替换同步 `answer_callback`；未知、过期会话或非法选项返回结构化错误，不静默新建会话（`langgraph==1.2.25` + `tests/unit/test_dependencies.py` 守版本；`sqlmate/web/sessions/session_graph.py`：`session_not_found` / `no_pending_clarification` / `slot_mismatch` / `invalid_option`；`/api/ask`、`/api/answer` 按 `SESSION_DSN` 分流）
- [x] checkpointer 落 PostgreSQL：建表脚本入 `db/init/`，会话状态使用仅授权会话表的独立可写账号，不复用只读 `olist_ro`；注明空数据卷初始化要求，并定义会话过期与清理策略（`db/init/07_session_state.sql` + `olist_session`，`search_path=session_state`；运行时不调 `setup()`，只校验迁移版本 9；`SESSION_TTL_S` 默认 7200，启动清理 + 请求侧 600s 节流，过期先 `delete_thread` 再报错）
- [x] graph 节点 1:1 包装现有 `run_turn` / `detect_ambiguity` / `run_repair`；先在测试全绿的检查点完成包装，再独立替换在线回调；增加测试守住 `runner` 不导入图编排（`sqlmate/orchestration/graph.py`；边界由 `tests/unit/test_orchestration_boundaries.py` AST 扫描守住，`test_orchestration_graph.py` / `test_web_session_graph.py` 覆盖中断→恢复不重跑）
- [x] 刷新、服务重启与至少 2 个 worker 下，同一 `session_id` 均能恢复待澄清槽位、固定选项与当前轮次并继续作答；恢复时不得重跑首轮生成 / 检测或重复计费（`uvicorn --workers 2` + 真实 PG 实测：`/api/ask` 挂起 `time_range` → 停服重启 → `/api/answer` 成功，`final_turn=2` / `terminated_reason=clarified`；单测断言中断后恢复 `detections==1`、`generations==2`）
- [x] 双实现 A/B 只使用 dev 样本与脚本化作答，记录依赖版本、样本量、会话恢复正确率、行为等价性、P95 延迟和 token；退化需可解释，graph 结果不作为 EX 依据（`scripts/orchestration_ab.py` 仅收 `--split dev`；产物 `artifacts/ab/20261218T184813_ab_dev3.json`、`20261218T185020_ab_ambiguous3.json`：等价性 / 恢复正确率 / 首轮复用率 100%，token 两侧相同 6883 / 13909）

**验收门 G7**
- 公网 HTTPS 只读证据页可直接点开（边界声明、指标卡 run_id / 样本量、配对比较、dev 演示样本，不调模型、不重跑沙箱、不含 test）；「提问 → 流式 → 澄清 → 恢复 → SQL → 结果表 → 图表」在本地一键启动与面试窗口的临时隧道地址上各跑通一次（录屏 2026-12-17 已完成，文件不入库）
- 干净环境按 README 一键启动、CI 全部通过、仓库与前端产物无凭据；跨域拒绝、限流与每日预算拦截实测生效，数据库无公网端口，所有 SQL 仍经沙箱且超时不产生无界重试
- 同一待澄清会话在刷新、服务重启和至少 2 个 worker 下均可恢复，续答不重复首轮模型调用；非法恢复有明确错误
- 日志、Sentry 与成本看板能通过 `request_id` 定位同一次请求，且不泄露凭据、问题全文或结果行
- `runner` 不经过 graph；沿用阶段 5 的模型、seed、温度与全量数据快照复跑 dev140，EX 保持 123/140（87.86%），`llm_error` 按既有协议处理；test 未运行

**易错点**
- 把 graph 接入 `runner` 或用在线 graph 结果替代 EX → 工程迁移污染模型对照，在线与评测入口必须分离
- checkpointer、限流或预算仍存进程内存，或 `resume` 后重跑首轮生成 / 检测 → 重启即丢、多 worker 限额被放大、token 增加且可能改变结果；恢复必须从持久化的中断点继续
- 会话表复用 `olist_ro` → 既无法写入又破坏账号边界；会话可写账号只能访问会话表
- 只验证本地 SSE → Nginx 默认缓冲或超时会令隧道 / 公网流式响应卡住，必须走 HTTPS 反代实测
- 用云端裁剪库跑评测，或用 test 做 A/B → 指标不可比且破坏封存；演示数据与评测数据必须分开
- 把固定域名 / 长期在线服务当成 G7 前提 → 域名要花钱、校园网封入站、学校机器对外服务需另评估；交互 Demo 只做面试窗口的时间盒隧道
- 用录屏替代公网证据页，或只给地址不给可跑的交互 → 面试官的动作是「点开看一眼」和「自己跑一遍」，前者靠证据页、后者靠一键启动与本地实跑

**纪律**：只工程化已冻结能力，不顺手优化模型、提示词、口径、检测 / 修复或图表；阶段 8 才进行最终 test 评测与交付收口。

<a id="stage-8"></a>

### 阶段 8 · M6 收口

**目标**：把阶段 0–7 的工程与实验成果固化为可复现、可核对的交付物：test 集只跑最终版一次并封存，
dev / test、ablation 与误差分析的数字全部由脚本从 `artifacts/runs/` 生成，对外材料与简历条目
都能在 README 用同一条命令复现。

**决策依据**：模型与编排对照已在 dev 140 上完成（A0 / A1、M2 v2、M3、M2+M3），test 一旦参与调参
就失去一次性估计的意义，因此收口顺序固定为「先冻结代码与配置 → 再跑 test → 后写材料」，顺序不可颠倒；
报告复用既有 `scripts/report_run.py`（单 run）与 `scripts/compare_runs.py`（跨 run 配对、噪声带、
bootstrap），避免手抄数字与二次口径。test 规模 67 条，单点比率的不确定性必须显式给出，不能只报百分比。

#### 8.0 最终评测

- [x] 冻结待测版本：记录 tag / commit、模型名、`seed=42`、`temperature=0`、thinking 关闭、
  system prompt 与 `business_semantics` 的 hash、数据集 sha256、数据库快照 manifest 与代码 hash；
  冻结后不再改 prompt、口径、检测 / 修复阈值与计分代码，改动任一即视为新实验，不得用 test 验证
  （2026-12-18：tag `v1.0-final` / commit `3579167`（历史重写前 `36550ca`），相对 `a79ea99`
  （重写前 `4d5a17f`）仅文档改动；冻结项写入 tag 注释
  与 `run.json`，`pytest` 全绿、`preflight.py` 0 fail）
- [x] **test 只跑最终版一次**：显式传 `--split test`，`run.json` 落盘上述冻结项，`items.jsonl` 逐题写入；
  跑完即封存，不再用 test 做任何选择或调参；仅基础设施类 `llm_error` 允许同一 run_id `--resume` 补齐，
  且记录 incident，不改生成参数
  （run `20261218T212241_m6_test67_deepseek-v4-flash-0731-w8a8_6873fa`：67/67 落盘，EX 57/67，
  `llm_error` 0、`gold_error` 0，未续跑、未重跑）
- [x] 置信区间与噪声带：test 67 条与各切片报 95% 百分位 bootstrap（1000 次 / `seed=42`），小切片同时给
  `3/n` 噪声带；零分母比率写 `null` / `—`，样本量 < 10 标 `insufficient_sample`，不臆造百分比
  （单 run 用逐题 EX 的百分位 bootstrap 1000 次 / `seed=42`，跨 run 差值用 `compare_runs.py`
  配对 2000 次；`report_run.py --ci` 生成）
- [x] 评测报告：dev 140 / test 67 的总体与分层（clear / ambiguous / edge、`scope`）EX、执行率、错误分布、
  延迟与 token；ablation 只列真实跑过的 A0 / A1 / M2 v2 / M3 / M2+M3，未启用的 A2 / A3 标注「未做」；
  误差分析矩阵按归因标签 × 分层出表，每格带样本数
- [x] 汇总报告落 `docs/evaluations/final-report.md`，每个结论链接 run_id 与生成脚本，不手抄产物数字

#### 8.1 交付材料

- [x] 架构图 + 数据快照说明：主链路（澄清 → 生成 → 沙箱 → 修复 → 图表 / 解释）、评测 `runner` 与在线
  graph 的边界、数据库账号划分（`olist_ro` / `olist_state` / `olist_session`）与全量快照 manifest；
  注明演示裁剪库不用于任何 EX 结论
  （[架构：在线主链路与运行边界](architecture.md#在线主链路与运行边界)；在线入口未接自修复，
  修复只在评测链路，已在文档中明示）
- [x] 接口契约文档 `docs/architecture/api-contract.md`：端点表（方法 / 路径 / 请求体 / 状态码 / 限流与鉴权）、
  SSE 事件表（`session` / `phase` / `clarification` / `turn` / `result` / `explain` / `chart` / `done` / `error`）、
  错误码表（`session_not_found` / `no_pending_clarification` / `slot_mismatch` / `invalid_option` /
  `budget_exhausted` / `rate_limited` / `payload_too_large` / `internal_error` 等）与会话状态机
  （`pending → answered / expired`）；事件名与错误码收敛为常量并由测试守住，同时声明 `/docs` 只覆盖
  请求体 schema、不代表完整契约
  （常量 `sqlmate/web/contract.py`，双向校验 `tests/unit/test_web_contract.py`；`app.py` 不再有事件名字面量）
- [x] 简历条目：每条数字带样本量与口径（EX、执行率、澄清收益、修复率分母为首轮失败样本数），
  不写无法复现的百分比（2026-12-18 已在对话交付，按目标 JD 自行微调，不入仓库）
- [x] 演示录屏：G7 已录制（提问 → 流式 → 澄清 → 恢复 → SQL → 表格 → 图表 + 证据页只读演示），
  README 已录入录屏 Release 资产和静态证据页地址，2026-12-20 复核两处可访问：
  录屏 200（5.59 MB）且画面无凭据与 test 样本；证据页索引只含 4 个 dev run（n=140），无 test 字样。
- [x] 复现入口：README 给出「一键启动 → smoke 10 条 → dev 140 → 复算留存报告」的命令顺序与前置条件
  （数据卷、账号口令同步、模型配置、`.env` 占位符），`scripts/preflight.py` 通过；材料够用即停
  （[README 复现顺序](../README.md#复现顺序交付核对)；test 标注已封存不重跑）

**验收门 G8（已验收，2026-12-20）**

gold 已拆为公开 `data/eval/dev.json`（140 条）与仓库外私有 test（67 条），全历史经 `filter-repo`
过滤后 test 条目 0 命中；公开仓库、前端产物、证据页快照与录屏均不含 test 与凭据。
dev 留存产物以 Release 资产 `artifacts-dev-v1` 对外分发，干净克隆可据此复算全部 dev 数字。
v2.2 Planning 的 v6 复验与资格 smoke 产物另以 Release 资产 `artifacts-dev-v2.2-v6`
（sha256 `cb54ab725337fc0e137f18cd639f8b7f11099bce4ce3fc1a2a387b9eae1606cc`，197 KB）分发，
解出 `artifacts/runs/v2-planning-retest-v6/` 与 `artifacts/runs/v2-planning-qualify-smoke-20261228-v9/`，
可核对 v6 冻结清单的配对 ID 与四项资格 smoke 哈希。

- test 只运行一次且产物留档：run_id、冻结项与逐题记录可查，跑后未再改 prompt / 口径 / 检测修复阈值 / 计分代码
- 所有对外数字（dev / test EX、执行率、澄清收益、修复率、延迟）都能按 README 命令从 `artifacts/runs/`
  复现，逐条标注样本量与 95% 区间或噪声带，小样本明确标注
- ablation 只含真实运行过的组，未做组标注「未做」；跨 run 比较经 `compare_runs.py` 校验配置一致
  （数据集 hash、fast 切片、模型配置、快照、schema 与 system prompt hash），不一致只报不可配对原因
- 契约文档与实际 SSE 事件、错误码、状态机一致并由测试守住；架构图与 `docs/architecture.md` 不矛盾
- 仓库、前端产物、证据页快照与录屏均无凭据，也不含 test 样本或逐题答案

**易错点**
- 用 test 调参、best-of-N 或多次重跑取最好 → 一次性估计失真；调参一律在 dev，test 只跑最终版一次
- few-shot 或示例池混入 test，报告里贴 test 逐题样例 → 破坏封存；示例只取 dev 且 leave-one-out
- 只报 EX 不报样本量与区间，或拿 dev 数字冒充 test → 数字经不起追问；报告与简历必须同口径同来源
- 手抄产物数字或跨口径拼接（graph 结果当 EX、`ambiguous_intent` 命中当 EX、M2+M3 与 M2 混比）→
  不可复现；一律由脚本生成并链接 run_id
- 把未启用的 A2 / A3 写成 0 或「无提升」→ 结论越界；未做就是未做
- 冻结项漏记 hash / 快照，或 test 跑完又顺手改 prompt → 无法证明一次性；先冻结再跑
- 只做录屏或只给证据页地址 → 面试官既要点开看，也要自己能跑，两者都要

**纪律**：本阶段只做评测、文档与展示，不优化模型、提示词、口径、检测 / 修复策略或图表；想改的地方
记入「后续可做」，不动已冻结能力。test 作为最终估计，跑完不再用于任何选择。

## 7. 评测协议入口

指标和数据切分统一在 [评测协议](evaluation.md) 维护；本文件只保留阶段验收契约。
具体见 [EX 与评测指标](evaluations/metrics.md)、[M2 多轮计分](evaluations/m2-acceptance.md)
及 [数据集契约与切分](evaluations/dataset-contract.md)。实验运行方法见
[实验执行协议](experiment_protocol.md)。

## 8. 后续版本

v1 已冻结验收，本文件的阶段编号不再扩展。v2 只补 Agent 能力面：RAG 业务知识库、Tool Use / Planning、
跨会话 Memory、推理侧 vLLM 实证；v2 不重跑 test，也不改 v1 的口径与报告。任务编号 `v2.N`
只在该文件内有效，验收门与顺序见 [v2 补全计划](v2-plan.md)。
