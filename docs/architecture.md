# 架构

> 更新于 2026-12-14。澄清与自修复运行内核已分别归入 `agent/clarify/`、
> `agent/repair/`；运行节点使用显式状态，gold/EX 与归因由评测层负责。
> 在线跨请求恢复归阶段 7 的服务层图编排（[D16](decisions/d16.md)），评测链路不经过 graph。
> 任务编号与验收门见 [plan.md](plan.md)，进度与实验结果见 [status.md](status.md)。

本页保留目录、模块入口与尚未实现的边界；子文档统一放在 `docs/architecture/`，直接维护：

| 阅读目的 | 文档 |
|---|---|
| 了解生成、澄清、回退与自修复的实际路径 | [Agent 流程图与调用链](architecture/agent-flow.md) |
| 查询状态、上下文隔离、数据契约、安全与续跑 | [架构契约与运行约束](architecture/contracts.md) |
| 查询 HTTP 端点、SSE 事件、错误码与会话状态机 | [在线 API 契约](architecture/api-contract.md) |

## 目录

```
data/raw/          原始 CSV（只读）
data/eval/         gold 集（smoke/dev/test）
db/                docker-compose 与初始化 SQL
docs/              计划、架构、数据、评测、选型、状态
sqlmate/execution/ 沙箱与 schema
sqlmate/agent/     SQL 生成、澄清、自修复运行内核
sqlmate/evaluation/ EX 比较、评测循环、CLI
sqlmate/web/       API、SSE 与图表转换（前端独立在 sqlmate_frontend/）
sqlmate/observability/ 请求上下文、结构化日志、Sentry 与运行指标
sqlmate/orchestration/ 在线会话图编排与 PG checkpointer（仅在线入口，D16）
tests/unit/        单元测试
tests/integration/ 需要真实数据库的测试
artifacts/runs/    每次评测产物（gitignore）
```

### 结构拆分与目录归类

1. 文件随明确职责拆分，优先放入现有包；职责边界尚不稳定时保持平铺，不按预想的
   未来结构提前建目录。
2. 出现至少两个同职责、同分层的模块且边界稳定后，及时按能力建目录并归类，不拖到
   阶段结束统一搬迁；只有单个文件时不新建目录。
3. 进行中的功能先完成最小闭环并形成测试全绿的检查点，再移动文件；归类作为独立的
   结构改动，只移动文件与更新导入，不同时修改行为，完成后重新跑测试。
4. 目录按稳定能力和所属分层命名，不按阶段号或 `M0–M6` 版本命名；同一阶段产生的
   文件不必然同目录，运行时与评测侧仍按各自分层归属。
5. 不边写逻辑边反复挪文件，也不为归类而归类；禁止 `utils/`、`common/` 等垃圾桶目录。

## 分层与入口

项目由运行时 Agent、SQL 执行层、离线评测层与会话入口组成。当前入口是评测 CLI
与独立前端（`../sqlmate_frontend`，React + TS + Vite）；后端只暴露 API（阶段 6.0），
部署级 API 尚未实现，自修复已接入。模型版本标签 M0–M6 与阶段编号分开使用。

```text
sqlmate/
├── settings.py                 配置与 sql / fast 模型角色
├── llm.py                      聊天模型与 embedding 客户端工厂
├── agent/
│   ├── generate.py             prompt 构造、模型调用、SQL 清洗
│   ├── business_semantics.py   可选业务口径正文、版本与 hash
│   ├── clarify/
│   │   ├── protocol.py         冻结的澄清槽位、选项、协议校验
│   │   ├── detect.py           盲检测与候选结果分歧判定
│   │   ├── context.py          当前歧义点与最新回答的白名单 prompt
│   │   └── loop.py             检测、作答回调、重生成与回退
│   ├── planning/
│   │   ├── loop.py             多步规划与候选选择
│   │   ├── tools.py            规划工具与调用契约
│   │   ├── retry.py            有界模型请求重试
│   │   ├── trace.py            规划轨迹
│   │   └── fallback.py         无候选时的基线生成与修复
│   ├── state.py                显式状态与合法转移
│   ├── turn.py                 单轮生成、执行与运行事实
│   └── repair/
│       ├── protocol.py         修复协议、提示词与生成
│       └── loop.py             不依赖 gold/EX 的有界修复循环
├── execution/
│   ├── schema.py              9 表结构与 schema 文本
│   ├── sandbox.py             唯一 SQL 执行出口
│   ├── pool.py                有界连接池：并发上限、建连 / 获取超时
│   └── snapshot.py            快照标识探测：区分全量库与演示裁剪库
└── evaluation/
    ├── cli.py                 命令行参数与汇总展示
    ├── runner.py              批量调度、样本选择与续跑
    ├── results.py             EvalItem 与首轮 / 终态字段读取
    ├── single_case.py         单题/修复评测适配、EX 裁决与归因
    ├── records.py             attempt 构造、记录转换与续跑还原
    ├── summary.py             EX、归因、切片、澄清与修复专项汇总
    ├── artifacts.py           RunRecorder、产物与续跑兼容检查
    ├── dataset/
    │   ├── dataset.py         样本契约、加载与校验闸门
    │   ├── label_check.py     从 SQL AST 校验表 / 算子标签
    │   ├── sampling.py        固定 seed 的分层小切片
    │   └── validate.py        gold 执行与稳定性校验
    ├── adjudication/
    │   ├── compare.py         结果集等价比较（EX）
    │   ├── attribution.py     语义错误归因
    │   └── noise.py           噪声带与信号判定
    └── clarify/
        ├── clarify_oracle.py  评测标注到选项 id 的映射
        ├── user_simulator.py  模拟用户作答与 outcome
        └── clarify_eval.py    澄清单题适配、运行 / 逐题元数据
```

会话入口独立成包，不反向依赖评测层：

```text
sqlmate/
└── web/
    ├── app.py                 API 路由、CORS、SSE 事件与澄清续跑
    ├── sessions/
    │   ├── session.py         进程内会话（TTL、容量、待答澄清；未配置图入口时的降级实现）
    │   └── session_graph.py   图入口：thread_id 映射、interrupt / resume、结构化错误与清理节流
    ├── demo/
    │   ├── demo_access.py     D22 Web 查询与偏好操作入口
    │   ├── demo_identity.py   合成账号签名与版本化客户绑定
    │   ├── session_authorization.py  会话归属和查询范围授权
    │   ├── demo_reports.py    固定查询模板、默认值解析与澄清选项排序
    │   ├── demo_session_store.py    PostgreSQL 演示会话与并发控制
    │   ├── memory_access.py   进程内授权链验证入口
    │   └── memory_preferences.py    偏好读写与确认规则
    ├── presentation/
    │   ├── charts.py          结果集 → 柱 / 折 / 饼 / 表（规则优先、LLM 兜底）
    │   └── explain.py         一句话结论与 SQL 表列溯源（确定性，不调模型）
    ├── evidence.py            能力证据页聚合：只读 artifacts/runs/，含配对比较
    ├── security.py            限流 / 每日 token 预算：InMemory + PG 计数、IP 取数
    ├── health.py              存活 / 就绪探针：业务库、状态存储、会话恢复库与证据目录
    ├── contract.py            SSE 事件名与错误码常量（在线契约的唯一技术来源）
    └── stream.py              SSE 帧与结果集序列化
```

可观测能力独立成包（跨 web / agent / execution 使用，评测 runner 不导入）：

```text
sqlmate/
└── observability/
    ├── context.py             请求上下文：request_id / session / 轮次 / token 用量
    ├── logging.py             JSON 日志、上下文注入与统一脱敏
    ├── middleware.py          request_id 透传与回写、请求日志、指标落盘
    ├── sentry.py              可选 Sentry：无 DSN 禁用，上报前清敏感字段
    ├── metrics.py             请求级指标写入 state 库（无库退化为不落盘）
    └── summary.py             看板聚合：请求 / P95 / 拦截 / token 成本与预算对账
```

在线会话图编排（阶段 7.3，仅在线入口；`evaluation/` 与 `agent/` 不得导入）：

```text
sqlmate/
└── orchestration/
    ├── state.py               GraphState 与首轮 / 结果的可序列化编解码（含 execution）
    ├── graph.py               会话图：run_first_turn → interrupt → continue_after_choice
    └── checkpointer.py        PG checkpointer 工厂、迁移版本校验、就绪探针与过期清理
```

部署与镜像：

```text
Dockerfile                 api 镜像（uv 锁版本安装，2 worker）
docker-compose.yml         一键启动：postgres（include db/）+ api + web
db/docker-compose.yml      数据库单服务（本地只调库时用，与根 compose 二选一）
sqlmate_frontend/Dockerfile 前端镜像（Node 20 构建 + nginx 静态站与 /api 反代）
deploy/docker-compose.prod.yml + deploy/nginx/sqlmate.conf.template
                           生产：HTTPS 反代，SSE 关闭代理缓冲、读写超时 300s
.github/workflows/ci.yml   pytest + pyright（前端仓另有自己的 workflow）
.github/workflows/deploy.yml  手动触发发布 GHCR 镜像并 SSH 部署，保留上一版 tag
```

前端独立为同级目录 `sqlmate_frontend/`（React + TS + Vite + ECharts），
开发期通过 Vite 代理访问 `/api`，构建后由 `VITE_API_BASE_URL` 指向后端；
后端不再内置静态页，跨域来源由 `WEB_CORS_ORIGINS` 控制。
前端用 hash 在 `#/chat` 与 `#/evidence` 之间切换，不引入路由库；证据页通过
`/api/evidence/runs` 选 run、`/api/evidence` 取只读聚合，吸顶 Banner 与只读交互
的取舍见 [D17](decisions/d17.md)。

评测子包按稳定职责归类；调度、命令行与产物管理仍保持平铺。
生成与运行子流程入口位于 `agent/`，批量执行及澄清后修复的组合调度位于
`evaluation/runner.py`。`web/app.py` 是在线会话控制器：只消费运行内核与
`ClarifyResult` 序列化契约，不接入 runner，也不恢复已废弃的 pipeline 入口；
`web/evidence.py` 是只读证据聚合，只认 `artifacts/runs/` 的落盘产物，不调模型、
不重跑沙箱；在线跨请求恢复归阶段 7 的服务层图编排（[D16](decisions/d16.md)）。
`web/app.py` 外层挂 `observability/middleware.py`：统一生成 / 回写 `request_id`，
请求结束写一条结构化日志并把指标交给 `observability/metrics.py` 落 state 库；
`/api/metrics/summary` 只读聚合，不调用模型。两个能力目录的
`__init__.py` 仅标识包，调用方直接导入具体职责模块。

数据库访问统一经 `execution/pool.py` 的有界连接池（在线与评测共用），池大小与获取超时
来自配置；`execution/sandbox.py` 仍是唯一 SQL 出口，逐次设置 `statement_timeout` 后执行，
因此池内连接复用不会残留上一轮的语句超时。`execution/snapshot.py` 只做一次只读元数据探测，
用于区分全量快照与演示裁剪库，`demo_snapshot` 不在沙箱表白名单内，模型 SQL 访问不到它。
部署形态与反代参数见 [部署手册](deployment.md)。

| CLI 开关 | 单题调用路径 |
|---|---|
| 均关闭 | `single_case.evaluate_one` → `agent.turn.run_turn` |
| 仅 `--repair` | 单轮执行失败后，经评测适配调用 `agent.repair.loop.run_repair` |
| 仅 `--clarify` | `clarify_eval.evaluate_one_clarified` → `agent.clarify.loop.run_clarification` |
| `--clarify --repair` | 完成澄清选答后，runner 调用 `single_case.repair_after_clarify`，必要时追加修复 |

澄清和修复开关默认均关闭。

## 在线主链路与运行边界

用户侧主链路包含可选的 v2.1 知识检索：

```mermaid
flowchart LR
    UI["前端 #/chat"] -->|"POST /api/ask"| API["web/app.py<br/>限流 / 预算 / SSE"]
    API --> Gate{"配置 SESSION_DSN？"}
    Gate -->|是| Graph["web/sessions/session_graph.py<br/>clarify 图 + PG checkpointer"]
    Gate -->|否| Mem["web/sessions/session.py<br/>进程内 SessionStore"]
    Graph --> Detect["detect_ambiguity<br/>候选生成 → 沙箱 → 结果分歧"]
    Mem --> Detect
    Detect --> Retrieve["可选 RAG 检索<br/>命中注入知识，未命中或故障沿用 v1"]
    Retrieve --> Gen["基线或确认口径后的生成<br/>校验引用并移除尾注"]
    Gen --> Sandbox[("execution/sandbox.py<br/>唯一 SQL 出口 · olist_ro 只读")]
    Sandbox --> Result{"最终轮结果集"}
    Result -->|"命中歧义"| Ask["clarification 事件<br/>固定选项及可用来源"]
    Ask -->|"POST /api/answer"| Resume["校验作答并续跑<br/>使用确认口径"]
    Resume --> Retrieve
    Result -->|"终态"| Chart["charts.py 选图<br/>explain.py 结论 + 溯源"]
    Chart --> SSE["SSE: turn / result / explain / chart / done"]
    SSE --> UI
```

图中的「图表 / 解释」是在线独占的展示层；评测层不生成图表，只落盘 SQL、结果摘要与 EX。
**自修复只在评测链路**（`--repair`，`agent/repair/loop.py`），在线入口未接修复节点，
会话页不展示修复过程；修复能力通过 dev 运行产物与能力证据页的 `repair` 区块呈现。

评测与在线两条链路的边界：

| 维度 | 评测链路 | 在线链路 |
|---|---|---|
| 入口 | `evaluation/cli.py` → `runner.evaluate_file` | `web/app.py` 的 `/api/ask`、`/api/answer` |
| 编排 | 自研轻量调度，直调 `run_turn` / `run_clarification` / `run_repair` | 澄清内核同一套；跨请求恢复由 `orchestration/` 的图 + checkpointer 承接 |
| 是否经过 graph | 否（`tests/unit/test_orchestration_boundaries.py` 守住） | 配置 `SESSION_DSN` 时是，否则用内存会话 |
| 作答来源 | 脚本化 oracle 用户模拟器 | 真实用户点选固定选项 |
| 产物 | `artifacts/runs/<run_id>/`（run.json、items.jsonl、summary.json、failures.md） | 不落盘业务产物，只写指标与结构化日志 |
| EX | 由 `compare_result_sets` 计算 | 不计算 EX（`final_ex` 为 `null`） |

数据库账号按权限分离，互不复用：

| 账号 | 用途 | 权限 | 配置 |
|---|---|---|---|
| `olist_ro` | 沙箱执行所有 SQL（含 gold） | 仅 `public` 业务表 SELECT，只读事务 + `statement_timeout` | `SQLMATE_DSN` |
| `olist_state` | 限流计数、每日预算、请求指标 | 仅 `rate_counters`、`web_request_metrics`、`web_llm_usage` | `WEB_STATE_DSN` |
| `olist_session` | LangGraph checkpointer、D22 演示会话与跨会话偏好 | `session_state` 下四张 checkpointer 表、`demo_sessions` 和偏好表 | `SESSION_DSN`（LangGraph 须带 `search_path=session_state`） |

数据快照：

- 全量快照是唯一评测数据源：`data/raw/` 的 9 个 CSV（约 155 万行），行数与 sha256 见
  [data/manifest.md](../data/manifest.md)，表结构、质量问题与派生城市列见 [数据说明](data.md)。
- 快照标识由 `execution/snapshot.py` 只读探测一次；全量库无 `demo_snapshot` 表。
- 演示裁剪库（geolocation 去重 + 订单时间窗）只服务公网 Demo，带 `demo_snapshot` 元信息，
  `/api/meta` 与页面横幅明示「演示裁剪」；**裁剪库不用于任何 dev / test EX 结论**，
  评测入口探测到该表会直接拒绝运行，其行数与比率不得写进报告。

## 调用链

详见 [Agent 运行流程](architecture/agent-flow.md#agent-运行流程)。

## 显式状态与上下文隔离

详见 [显式状态与上下文隔离](architecture/contracts.md#显式状态与上下文隔离)。

## 模块边界与数据契约

详见 [模块边界与数据契约](architecture/contracts.md#模块边界与数据契约)。

## 执行安全与数据集闸门

详见 [执行安全与数据集闸门](architecture/contracts.md#执行安全与数据集闸门)。

## 产物、续跑与实验对照

详见 [产物、续跑与实验对照](architecture/contracts.md#产物续跑与实验对照)。

## 尚未实现的边界

| 计划位置 | 待实现能力 |
|---|---|
| 阶段 3 的条件实验 | schema 检索、向量索引、外键补全与可选 few-shot；满足触发条件后再实现 |
| 阶段 7（M5） | 登录与权限隔离、固定域名与长期在线服务（[D19](decisions/d19.md)） |

澄清失败回退和 SQL 自修复均已实现：前者选择已有基线轮，后者基于执行错误生成新 SQL。
在线会话控制器有两个实现，由 `SESSION_DSN` 切换：配置时 `web/sessions/session_graph.py` 走
`orchestration/` 的图与 PG checkpointer（`session_id` 映射 `thread_id`，
`interrupt` / `Command(resume=option_id)` 承接作答，恢复不重跑检测与首轮生成）；
未配置时 `web/sessions/session.py` 的进程内 `SessionStore` 承担同一套 SSE 契约，刷新 / 重启 /
多 worker 后不可恢复。两条路径的对照实验见 `scripts/orchestration_ab.py`（只跑 dev、
脚本化作答、不算 EX）。图编排不进入评测链路（[D16](decisions/d16.md)）。
检测比较器的包归属仍是已知依赖边界；上述目录归并没有改变其位置。
