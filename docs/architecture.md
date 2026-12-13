# 架构

> 更新于 2026-12-12。阶段 4 主路径、专项汇总与 G4 验收已完成；
> runner 已按结果契约、单题执行、记录转换和统计汇总拆分。
> 任务编号与验收门见 [plan.md](plan.md)，进度与实验结果见 [status.md](status.md)。

## 目录

```
data/raw/          原始 CSV（只读）
data/eval/         gold 集（smoke/dev/test）
db/                docker-compose 与初始化 SQL
docs/              计划、架构、数据、评测、选型、状态
sqlmate/execution/ 沙箱与 schema
sqlmate/agent/     SQL 生成（后续澄清、自修复）
sqlmate/evaluation/ EX 比较、评测循环、CLI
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

项目由运行时 Agent、SQL 执行层与离线评测层组成。当前入口是评测 CLI；
交互式 API、会话 UI 与自修复尚未实现。模型版本标签 M0–M6 与阶段编号分开使用。

```text
sqlmate/
├── settings.py                 配置与 sql / fast 模型角色
├── llm.py                      聊天模型与 embedding 客户端工厂
├── agent/
│   ├── generate.py             prompt 构造、模型调用、SQL 清洗
│   ├── business_semantics.py   可选业务口径正文、版本与 hash
│   ├── clarify.py              冻结的澄清槽位、选项、协议校验
│   ├── detect.py               盲检测与候选结果分歧判定
│   └── clarify_loop.py         检测、作答回调、重生成与回退
├── execution/
│   ├── schema.py              9 表结构与 schema 文本
│   └── sandbox.py             唯一 SQL 执行出口
└── evaluation/
    ├── cli.py                 命令行参数与汇总展示
    ├── runner.py              批量调度、样本选择与续跑
    ├── results.py             EvalItem 与首轮 / 终态字段读取
    ├── single_case.py         单轮单题生成、沙箱执行与裁决
    ├── records.py             attempt 构造、记录转换与续跑还原
    ├── summary.py             EX、归因、切片与澄清成本汇总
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

评测子包按稳定职责归类；调度、命令行与产物管理仍保持平铺。
生成与编排入口位于 `agent/`，不恢复已废弃的 pipeline 入口。

## 调用链

### 单轮生成与评测

```text
evaluation.cli
  → runner.evaluate_file
      → dataset.load_samples（字段、身份绑定、表 / 算子标签闸门）
      → split 过滤 → 可选 fast 分层抽样 → limit 截取
      → RunRecorder.create（新建或校验续跑）
      → single_case.evaluate_one（逐题）
          → agent.generate.generate_sql
              → schema + 可选身份 + 可选业务口径 + 用户问题
              → llm.create_chat_model / 模型调用 → Generation
          → sandbox.execute_sql（预测 SQL、gold SQL、归因所需候选）
          → compare_result_sets → 失败归因 → EvalItem
      → records._to_record → 逐题写 items.jsonl → summary.summarize → 汇总产物
```

`generate_sql` 只负责生成，返回 SQL、原始响应、耗时与 token 用量。
`runner` 只负责批量调度；`single_case` 调用生成器、沙箱和裁决模块，不自行拼接 prompt。
gold 执行结果在单次批量运行内按 SQL 缓存。

`--business-semantics` 默认关闭；开启时从独立的
`business_semantics.py` 注入统一口径。schema、业务口径和单题澄清解释
分别构造，便于独立实验。当前使用完整 9 表 schema，没有 schema 检索或 few-shot。

### 澄清链路（M2）

`--clarify` 默认关闭。开启后，`evaluate_file` 创建 fast 角色模型，并调用
`clarify_eval.evaluate_one_clarified`：

```text
评测适配层
  → 沙箱执行 / 缓存 gold
  → UserSimulator(sample) 提供 answer_callback
  → agent.clarify_loop.run_clarification
      1. detect_ambiguity
         fast 模型选一个槽位或 abstain
         → 明确口径 / 槽位线索规则过滤
         → 每个固定选项生成候选 SQL
         → 沙箱执行 → compare_result_sets 判定是否有结果分歧
      2. 始终生成并执行无澄清基线（turn 1）
      3. 有分歧且未达轮次上限：构造固定问题 → 作答回调
      4. 按有效选项解释重新生成并执行（turn 2）
         → 执行成功采用 turn 2；生成 / 执行失败回退 turn 1
  → ClarifyResult 转 EvalItem
  → attempts 与 clarify 元数据落盘
```

协议当前支持 6 个槽位：`time_range`、`sales_amount`、`amount_basis`、
`aggregation_grain`、`null_policy`、`sales_volume`；每题 2–3 个固定选项。
检测候选只用于判断分歧，不计入生成轨迹轮次。候选生成失败、执行失败、
分类器弃权或结果一致时不追问。

默认 `max_turns=2` 表示一次基线生成加最多一次澄清后重生成；
当前实现不会因传入更大值而连续追问。`max_turns=1` 仍执行检测和基线，
但不调用作答回调。回调异常、弃权或无效选项会保留基线，协议默认项不会自动代答；
评测侧模拟器在问错槽位（`wrong_slot`）时同样弃权，避免错误槽位的默认解释注入
重生成覆盖首轮终态。

最终轮次按执行状态选择，不按 gold EX 选择。第二轮可执行但语义错误时仍会采用，
因此回退机制不能保证 EX 不下降；是否提升由离线评测验收。

## 模块边界与数据契约

| 边界 | 输入与输出 | 约束 |
|---|---|---|
| 配置与模型 | `settings.py` 提供配置；`llm.py` 创建 sql / fast 聊天模型与 embedding 客户端 | 模型工厂不拼 prompt；embedding 客户端存在不代表检索已接入 |
| SQL 生成 | 问题、schema、可选身份 / 口径 / 澄清解释 → `Generation` | 不读取评测歧义标注或 gold SQL |
| SQL 执行 | SQL → `SandboxResult`（列、行、行数、截断标志、耗时、错误码） | 所有预测、gold、检测与归因候选均经同一沙箱 |
| 结果裁决 | 两个结果集 → `CompareResult` | 比较器不连数据库、不调用 LLM |
| 语义归因 | SQL 特征、比较结果及必要的候选执行结果 → `Attribution` | 使用 AST 与固定优先级规则；候选执行通过调用方传入的沙箱回调 |
| 澄清运行时 | 问题与 `answer_callback` → `ClarifyResult` | 不导入 oracle / 模拟器；可选 `gold_result` 只用于判分，不参与分支选择 |
| 澄清评测适配 | 样本、gold、编排结果 → `EvalItem` 与元数据 | oracle / 模拟器读取标注，生成路径只获得选项解释 |
| 批量与产物 | `EvalItem` → 逐题记录、汇总、失败报告 | `runner` 调度，`records` 转换，`summary` 汇总；`artifacts` 管理文件和运行兼容性 |

运行时检测和编排复用 `evaluation.adjudication.compare` 的纯结果集比较函数，
因此当前并非完全单向的包依赖；隔离重点是评测标注不进入生成路径。
`clarify_eval` 直接依赖 `results.EvalItem` 与 `records.build_attempt`，不再反向导入
`runner`；调度器正常导入适配模块，只有启用澄清才创建 fast 模型并调用适配器。
`summary` 只读取结果契约，不依赖调度、记录转换或单题执行；`records` 不调用模型或 SQL。
原有 `runner.EvalItem/evaluate_one/build_attempt/item_from_record/summarize` 导入暂保留为
兼容重导出，项目内部调用方使用职责模块；依赖方向由边界测试约束。

### 首轮、轨迹与终态

- 内存中的 `ClarifyResult.turns` 与落盘的 `attempts` 一一对应；turn 1 对应
  `attempts[0]`。检测候选单独保存在 `clarify.detection`，不是 attempts。
- `final_turn` 为从 1 开始的实际采用轮次。顶层 SQL、EX、执行状态和结果摘要
  取自该轮，回退时不能取最后一次 attempt。
- `first_attempt`、顶层 `attribution` 和失败归因分布固定取首轮，
  用于保留基线错误；顶层 `failure_type` 描述终态，不能与首轮归因混用。
- 澄清评测适配会通过沙箱再次执行轨迹 SQL，补齐结果摘要与归因所需信息；
  该适配过程使用独立的预测 SQL 缓存。
- `summary.clarify` 分别汇总检测、首轮和澄清轮的耗时 / token，并计算总成本；
  检测 / outcome 元数据会在续跑时还原，首轮与终态 EX 及四格转移同时保留。

## 执行安全与数据集闸门

1. **唯一 SQL 出口**：`sandbox.execute_sql` 用 sqlglot 校验单条 SELECT、
   表白名单并包裹结果上限；多取一行判断截断，设置语句超时并返回结构化错误。
   数据库使用只读账号 `olist_ro` 兜底。
2. **统一 EX**：所有结果等价判定使用 `compare_result_sets`，支持忽略列别名、
   列序与行序、浮点容差、NULL 和重复行；业务语义正确性通过 gold 结果定义。
3. **身份范围**：`scope=customer` 样本必须绑定身份，gold 与全部候选 SQL
   必须包含绑定身份；生成时向 prompt 注入该身份。目前尚无登录系统或数据库层
   强制行级过滤，prompt 身份约束不是完整的权限隔离。
4. **数据与标注**：`data/raw/` 为只读快照；加载闸门校验样本字段和 SQL AST
   推导的表 / 算子标签。独立 gold 校验器检查可执行、未截断、两次结果一致、
   歧义候选有分歧。
5. **封存集**：含 test 的数据集必须显式指定 split，日常实验使用 dev；
   test 仅最终版执行一次是项目流程约束，CLI 不负责记录或强制一次性使用。

## 产物、续跑与实验对照

`RunRecorder` 在 `artifacts/runs/{run_id}/` 保存：

| 文件 | 内容 |
|---|---|
| `run.json` | 数据集 hash / 切片、模型名 / seed / 温度、schema / prompt / 业务口径 hash、运行状态及澄清配置 |
| `items.jsonl` | 样本信息、逐轮 attempts、首轮与终态、检测结果、oracle outcome、终止原因 |
| `summary.json` | EX、执行率、失败类型、归因与各维度切片、噪声带 |
| `failures.md` | 失败题的 SQL、错误与归因证据 |

澄清开启时，`run.json.clarify` 锁定轮次、循环 / 适配 / 模拟器版本，
以及协议和意图映射的版本与 hash；关闭时保留禁用配置块。
`run.json.repair` 同样冻结开关、修复上限、循环版本和 prompt hash；当前仅完成配置冻结，
修复循环尚未接入，旧 run 无此块时按关闭状态兼容续跑。
单轮逐题记录仍包含 `clarify.final_turn=1`。

续跑要求保存产物并指定 `--run-dir --resume`。配置兼容检查通过后，
跳过已有样本；落盘汇总合并历史与新增记录。还原时按 `clarify.final_turn`
选择终态，旧单轮记录缺省为 1。当前 CLI 展示由本次返回项重新汇总；
续跑的全量结果应以落盘 `summary.json` 为准。

`--fast [N]` 在 split 过滤后、limit 前选择固定 seed 的分层切片，缺省 N=40；
切片配置写入运行元数据并参与续跑校验。切片噪声带由 `adjudication/noise.py`
提供，实验判读协议见 [experiment_protocol.md](experiment_protocol.md)。
`scripts/compare_runs.py` 做运行对照，`scripts/report_run.py` 生成报告，
`scripts/calibrate_detection.py` 用于检测校准。

## 尚未实现的边界

| 计划位置 | 待实现能力 |
|---|---|
| 阶段 3 的条件实验 | schema 检索、向量索引、外键补全与可选 few-shot；满足触发条件后再实现 |
| 阶段 5（M3） | 结构化错误回灌、自修复与有界重试 |
| 阶段 6（M4） | 会话 UI、SQL / 表格 / 图表与解释展示 |
| 阶段 7（M5） | API / SSE、登录与权限隔离、限流、部署与可观测性 |

阶段 4 的澄清失败回退已实现，但不等同于阶段 5 的 SQL 自修复。
