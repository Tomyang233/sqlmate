# 架构契约与运行约束

[架构总览](../architecture.md) · [Agent 流程图与调用链](agent-flow.md)

## 显式状态与上下文隔离

`AgentPhase` 枚举定义 INIT、DETECTING、CLARIFYING、GENERATING、EXECUTING、
FIXING、FINISHED；`AgentState.transition` 校验合法边并记录不可变的历史快照。
状态在实际调用前切换，供回调、测试与运行结果观察；FINISHED 表示流程结束，
不代表 SQL 执行或 EX 成功。每次调用创建独立状态，不保存对话历史。

- 单轮：INIT → GENERATING → EXECUTING → FINISHED；生成异常直接结束。
- 澄清：INIT → DETECTING → 基线生成/执行 → CLARIFYING → 重生成/执行 → FINISHED；
  不追问、轮次耗尽、弃权、无效回答按既有规则提前结束；澄清失败仍回退基线。
- 修复：INIT → FIXING → EXECUTING；执行失败且仍有预算时回到 FIXING；
  首个可执行 SQL、重复上一 SQL、生成异常或额度耗尽结束。

澄清和修复为独立的运行子流程；组合调度仍在 runner，尚无跨节点持久化或暂停恢复。
在线跨请求恢复只在阶段 7 的服务层图编排实现（[D16](../decisions/d16.md)）；评测链路仍直调运行内核，
`final_turn`、选答与续跑语义不因接入 graph 而改变。
`RuntimeTurn`、`ClarifyResult`、`RepairResult` 暴露 `state_history`，当前不把该历史
新增为 items.jsonl 的持久化字段。

`ClarificationContext` 只接受当前槽位和最新合法选项 id，生成「当前歧义点、
用户最新回答、该选项对应口径」；不接收历史对话、旧回答、候选 SQL 或模型原文。
原问题、schema、登录身份、业务口径作为 SQL 生成的独立输入保留。协议仍只接收固定
选项 id，未新增自由文本解析。每次模型调用重新构造 system + human 两条消息。

澄清运行不再接收 gold；真实执行结果随轮次返回，评测适配层用
`compare_result_sets` 计算 EX，避免重复执行已完成的轮次。`ClarifyTurn.ex` 仅保留为
评测标注兼容字段：运行时恒为 None，评测后填充，节点路由不读取它。
修复运行只接收问题、身份、失败 SQL 和错误反馈，返回尝试记录及所选轮次；
选答完成后评测层才计算 EX/归因。检测模块仍复用裁决包中的比较器，比较器归属迁移
属于后续独立结构整理。

当前澄清循环/适配版本与修复循环版本为 v2，续跑时校验版本，避免新旧实现混用；
固定槽位协议本身仍为 v1。澄清协议、检测、上下文与循环通过搬迁脚本归入
`agent/clarify/`；自修复协议与循环同样归入 `agent/repair/`；
`state.py` / `turn.py` 为澄清与修复共用的运行基础，仍留在 `agent/`。评测适配、
汇总和回放脚本保留各自所属层，不并入运行内核目录。


## 模块边界与数据契约

| 边界 | 输入与输出 | 约束 |
|---|---|---|
| 配置与模型 | `settings.py` 提供配置；`llm.py` 创建 sql / fast 聊天模型与 embedding 客户端 | 模型工厂不拼 prompt；embedding 客户端存在不代表检索已接入 |
| SQL 生成 | 问题、schema、可选身份 / 口径 / 澄清解释 → `Generation` | 不读取评测歧义标注或 gold SQL |
| SQL 执行 | SQL → `SandboxResult`（列、行、行数、截断标志、耗时、错误码） | 所有预测、gold、检测与归因候选均经同一沙箱 |
| 结果裁决 | 两个结果集 → `CompareResult` | 比较器不连数据库、不调用 LLM |
| 语义归因 | SQL 特征、比较结果及必要的候选执行结果 → `Attribution` | 使用 AST 与固定优先级规则；候选执行通过调用方传入的沙箱回调 |
| 单轮运行 | 生成回调、执行回调 → `RuntimeTurn` | 返回生成/执行事实、错误与状态历史，不接收 gold 或计算 EX |
| 澄清运行时 | 问题与 `answer_callback` → `ClarifyResult` | 不接收 gold，不导入 oracle / 模拟器；按执行结果选答 |
| 修复运行时 | 问题、失败 SQL、执行错误与次数上限 → `RepairResult` | 不接收 `EvalSample`、gold 或 EX；执行成功即停止 |
| 修复评测适配 | `RepairResult`、样本与 gold → attempts / `EvalItem.repair` | 循环选答完成后再计算 EX 与归因 |
| 澄清评测适配 | 样本、gold、编排结果 → `EvalItem` 与元数据 | oracle / 模拟器读取标注，生成路径只获得选项解释 |
| 批量与产物 | `EvalItem` → 逐题记录、汇总、失败报告 | `runner` 调度，`records` 转换，`summary` 汇总；`artifacts` 管理文件和运行兼容性 |

当前只有 `agent/clarify/detect.py` 直接复用 `evaluation.adjudication.compare` 的纯
结果集比较函数，用于候选分歧检测；`clarify/loop.py`、`repair/loop.py` 和 `turn.py`
不直接导入评测模块。因此包依赖尚未完全单向，检测比较器归属仍待整理；运行接口已隔离
样本标注与 gold，选答不依赖 EX。
`clarify_eval` 直接依赖 `results.EvalItem` 与 `records.build_attempt`，不再反向导入
`runner`；调度器正常导入适配模块，只有启用澄清才创建 fast 模型并调用适配器。
`summary` 只读取结果契约，不依赖调度、记录转换或单题执行；`records` 不调用模型或 SQL。
原有 `runner.EvalItem/evaluate_one/build_attempt/item_from_record/summarize` 导入暂保留为
兼容重导出，项目内部调用方使用职责模块；依赖方向由边界测试约束。

### 首轮、轨迹与终态

- 仅澄清时，`ClarifyResult.turns` 与落盘 `attempts` 一一对应；组合修复时，
  澄清轮次对应 attempts 前缀，后面追加修复轮。检测候选保存在 `clarify.detection`，不计入 attempts。
- `final_turn` 为从 1 开始的实际采用轮次。顶层 SQL、EX、执行状态和结果摘要
  取自该轮，回退时不能取最后一次 attempt。
- `first_attempt`、落盘记录的顶层 `attribution` 和失败归因分布取首轮，用于保留
  基线错误；`records` / `summary` 优先读取 `attempts[0]`，不依赖可能随修复结果变化的
  `EvalItem.attribution`。顶层 `failure_type` 描述终态，不能与首轮归因混用。
- 澄清评测适配优先使用 `ClarifyTurn.execution`，不重复执行已有结果的轮次；
  只有轨迹缺少执行结果时才通过沙箱回调补执行。语义归因所需的额外候选也经该回调执行，
  适配层使用独立的预测 SQL 缓存。
- `summary.clarify` 分别汇总检测、首轮和澄清轮的耗时 / token，并计算总成本；
  检测 / outcome 元数据会在续跑时还原，首轮与终态 EX 及四格转移同时保留。
- `summary.repair` 汇总触发、执行恢复、EX 修复、停止原因、错误码转移及分层成本；
  组合路径将全部修复前成本计入 `first` 层，`repair` 层只包含追加修复的成本。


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
| `run.json` | 数据集 hash / 切片、模型名 / seed / 温度、schema / prompt / 业务口径 hash、运行状态及澄清 / 修复配置 |
| `items.jsonl` | 样本信息、逐轮 attempts、首轮与终态、检测结果、oracle outcome、澄清 / 修复终止原因及修复成本 |
| `summary.json` | EX、执行率、失败类型、归因与各维度切片、噪声带 |
| `failures.md` | 失败题的 SQL、错误与归因证据 |

澄清开启时，`run.json.clarify` 锁定轮次、循环 / 适配 / 模拟器版本，
以及协议和意图映射的版本与 hash；关闭时保留禁用配置块。
`run.json.repair` 同样冻结开关、修复上限、循环版本和 prompt hash；修复循环已接入，
旧 run 无此块时按关闭状态兼容续跑。
单轮逐题记录仍包含 `clarify.final_turn=1`。

续跑要求保存产物并指定 `--run-dir --resume`。配置兼容检查通过后，
跳过已完成并落盘的样本；落盘汇总合并历史与新增记录。此续跑是样本级续跑，
不是在单题的澄清或修复节点恢复。还原时按 `clarify.final_turn`
选择终态，旧单轮记录缺省为 1。当前 CLI 展示由本次返回项重新汇总；
续跑的全量结果应以落盘 `summary.json` 为准。

`--fast [N]` 在 split 过滤后、limit 前选择固定 seed 的分层切片，缺省 N=40；
切片配置写入运行元数据并参与续跑校验。切片噪声带由 `adjudication/noise.py`
提供，实验判读协议见 [experiment_protocol.md](../experiment_protocol.md)。
`scripts/compare_runs.py` 做运行对照，`scripts/report_run.py` 生成报告，
`scripts/calibrate_detection.py` 用于检测校准，`scripts/replay_m3_repair.py` 用于修复回放。
文件整理工具集中在 `scripts/file_organization/`，
用法见[文件整理脚本](../../scripts/file_organization/README.md)。
其中 `relocate_modules` 按 JSON 路径清单预览 / 执行模块搬迁；它不提取函数，
文档引用与测试中的动态路径仍需单独核对。
`read_doc_sections` 按标题读取文档，`split_document` 提供文档拆分的预览、计划校验、
应用、备份、验证与迁移记录。架构文档直接按目录维护，无需拆分清单或迁移记录。

