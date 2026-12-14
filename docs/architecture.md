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
│   ├── state.py                显式状态与合法转移
│   ├── turn.py                 单轮生成、执行与运行事实
│   └── repair/
│       ├── protocol.py         修复协议、提示词与生成
│       └── loop.py             不依赖 gold/EX 的有界修复循环
├── execution/
│   ├── schema.py              9 表结构与 schema 文本
│   └── sandbox.py             唯一 SQL 执行出口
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
    ├── session.py             进程内会话（TTL、容量、待答澄清）
    ├── charts.py              结果集 → 柱 / 折 / 饼 / 表（规则优先、LLM 兜底）
    ├── explain.py             一句话结论与 SQL 表列溯源（确定性，不调模型）
    ├── evidence.py            能力证据页聚合：只读 artifacts/runs/，含配对比较
    └── stream.py              SSE 帧与结果集序列化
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
不重跑沙箱；在线跨请求恢复归阶段 7 的服务层图编排（[D16](decisions/d16.md)）。两个能力目录的
`__init__.py` 仅标识包，调用方直接导入具体职责模块。

| CLI 开关 | 单题调用路径 |
|---|---|
| 均关闭 | `single_case.evaluate_one` → `agent.turn.run_turn` |
| 仅 `--repair` | 单轮执行失败后，经评测适配调用 `agent.repair.loop.run_repair` |
| 仅 `--clarify` | `clarify_eval.evaluate_one_clarified` → `agent.clarify.loop.run_clarification` |
| `--clarify --repair` | 完成澄清选答后，runner 调用 `single_case.repair_after_clarify`，必要时追加修复 |

澄清和修复开关默认均关闭。

## 调用链

详见 [迁移后的章节](architecture/agent-flow.md#%E8%B0%83%E7%94%A8%E9%93%BE)。

## 显式状态与上下文隔离

详见 [迁移后的章节](architecture/contracts.md#%E6%98%BE%E5%BC%8F%E7%8A%B6%E6%80%81%E4%B8%8E%E4%B8%8A%E4%B8%8B%E6%96%87%E9%9A%94%E7%A6%BB)。

## 模块边界与数据契约

详见 [迁移后的章节](architecture/contracts.md#%E6%A8%A1%E5%9D%97%E8%BE%B9%E7%95%8C%E4%B8%8E%E6%95%B0%E6%8D%AE%E5%A5%91%E7%BA%A6)。

## 执行安全与数据集闸门

详见 [迁移后的章节](architecture/contracts.md#%E6%89%A7%E8%A1%8C%E5%AE%89%E5%85%A8%E4%B8%8E%E6%95%B0%E6%8D%AE%E9%9B%86%E9%97%B8%E9%97%A8)。

## 产物、续跑与实验对照

详见 [迁移后的章节](architecture/contracts.md#%E4%BA%A7%E7%89%A9%E7%BB%AD%E8%B7%91%E4%B8%8E%E5%AE%9E%E9%AA%8C%E5%AF%B9%E7%85%A7)。

## 尚未实现的边界

| 计划位置 | 待实现能力 |
|---|---|
| 阶段 3 的条件实验 | schema 检索、向量索引、外键补全与可选 few-shot；满足触发条件后再实现 |
| 阶段 7（M5） | API / SSE、登录与权限隔离、限流、部署与可观测性；跨请求会话恢复（LangGraph checkpointer，[D16](decisions/d16.md)） |

澄清失败回退和 SQL 自修复均已实现：前者选择已有基线轮，后者基于执行错误生成新 SQL。
会话控制器已在 `web/app.py` 提供进程内版本：澄清追问通过 `/api/ask` 与
`/api/answer` 两个请求续跑，但状态不落盘，刷新 / 重启 / 多 worker 后不可恢复。
持久化 checkpoint 与等待真实用户作答后的跨请求恢复统一归阶段 7
（[D16](decisions/d16.md)），不进入评测链路。
检测比较器的包归属仍是已知依赖边界；上述目录归并没有改变其位置。
