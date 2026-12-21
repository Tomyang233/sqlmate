# Agent 运行流程

[架构总览](../architecture.md) · [状态、数据契约与运行约束](contracts.md)

## 当前 Agent 流程图

评测入口是 `evaluation.runner.evaluate_file`。`--clarify`、`--repair` 默认关闭，
`--stage v2-rag` 启用 RAG。在线跨请求恢复由阶段 7 的服务层图编排承担（[D16](../decisions/d16.md)）。

```mermaid
flowchart TD
    Input["问题、身份与业务口径配置"] --> Mode{"开启 clarify？"}
    Mode -->|否| Single["单轮：按需检索 → run_turn<br/>生成 SQL → 沙箱执行"]
    Mode -->|是| Detect["detect_ambiguity：槽位分类与规则过滤<br/>候选生成 → 沙箱执行 → 结果分歧比较"]
    Detect --> Base["无澄清基线 turn 1<br/>按需检索 → run_turn → 沙箱执行"]
    Base --> Ask{"需要澄清且未达轮次上限？"}
    Ask -->|否| Keep["保留 turn 1"]
    Ask -->|是| Answer["固定选项及可用来源 → answer_callback<br/>当前评测由 UserSimulator 作答"]
    Answer --> Valid{"返回合法选项 id？"}
    Valid -->|否：异常、弃权或无效| Keep
    Valid -->|是| Context["ClarificationContext<br/>当前歧义点 + 最新合法回答"]
    Context --> Regenerate["用确认口径按需再检索<br/>重生成 turn 2 → 沙箱执行"]
    Regenerate --> OK{"turn 2 执行成功？"}
    OK -->|是| Choose["采用 turn 2"]
    OK -->|否：生成或执行失败| Keep
    Single --> Selected["取得当前采用的结果"]
    Keep --> Selected
    Choose --> Selected
    Selected --> RepairGate{"开启 repair 且有 SQL<br/>且该 SQL 执行失败？"}
    RepairGate -->|否| Final["保留所选结果与 final_turn"]
    RepairGate -->|是| Repair["run_repair：有界修复循环<br/>详见下图"]
    Repair --> Recovered{"有执行成功的修复轮？"}
    Recovered -->|是| Replace["采用修复轮，更新 final_turn"]
    Recovered -->|否| Final
    Replace --> Output["评测层汇集逐轮结果、EX 与归因"]
    Final --> Output
    Output --> Save["items.jsonl：逐题 EX 与知识来源<br/>run.json：快照、索引与检索配置"]
```

图中的生成步骤若抛异常，不会继续执行 SQL。检测异常、弃权、候选失败或无分歧时不追问；
`max_turns=1` 仍做检测和基线。当前最多追加一次澄清生成，更大的上限不会带来连续追问。
槽位缺失的防御分支同样保留基线。

gold 由评测适配层通过沙箱执行并缓存；澄清适配可在组合修复前完成该段 EX 标注，
修复适配在修复内核返回后裁决新增轮次。图末表示汇集这些结果，不代表所有 EX 都只在最后计算。
运行节点不读取 gold/EX；检测中的比较是候选之间的结果分歧比较，不是与 gold 比较。

### 知识检索与引用

```mermaid
flowchart LR
    Question["原问题与已确认口径"] --> Gate{"启用 RAG？"}
    Gate -->|是| Search["活动索引版本校验<br/>余弦检索并应用阈值 0.55 与注入预算"]
    Search -->|命中| Context["将选中条目和 schema 注入生成"]
    Search -->|未命中或故障回退| Base["沿用 v1 生成上下文"]
    Gate -->|否| Base
    Context --> Cite["校验引用属于本轮注入条目<br/>移除引用尾注"]
    Cite --> Sandbox["沙箱执行 SQL"]
    Base --> Sandbox
```

首轮所有澄清选项都有注入条目支撑时，选项会附上来源。确认后重新检索，生成的引用只从该轮注入项校验。
检测阶段的候选 SQL 继续用于分歧判定。RAG 修复轮可以复用检索结果，仍在沙箱执行。
知识快照及验收见 [RAG 知识库](../rag-knowledge.md)。

### 有界修复子流程

```mermaid
flowchart TD
    Start["失败 SQL、错误码和错误信息<br/>原问题、身份、业务口径"] --> Budget{"还有修复次数？<br/>默认额外 2 次"}
    Budget -->|否| Exhausted["停止：max_repairs"]
    Budget -->|是| Generate["FIXING：repair_sql<br/>仅回灌最新失败 SQL 与错误"]
    Generate -->|生成异常| GenError["停止：generation_error"]
    Generate -->|生成成功| Same{"与上一失败 SQL 完全相同？"}
    Same -->|是| Repeated["停止：repeated_sql，不再次执行"]
    Same -->|否| Execute["EXECUTING：sandbox.execute_sql<br/>执行回调可包装缓存"]
    Execute --> Success{"执行成功？"}
    Success -->|是| Recovered["停止：recovered，选中本轮"]
    Success -->|否| Feedback["更新失败 SQL 与错误，消耗一次额度"]
    Feedback --> Budget
    Exhausted --> End["FINISHED：返回尝试、所选轮次与状态历史"]
    GenError --> End
    Repeated --> End
    Recovered --> End
```

执行成功但语义错误不会触发或延长修复；未恢复时保留修复前采用的结果。
澄清与修复各自创建状态实例；澄清内部的单轮调用共享澄清状态。`FINISHED` 仅表示该子流程结束，
不表示执行成功或 EX 正确。合法状态边与上下文约束见
[显式状态与上下文隔离](contracts.md#显式状态与上下文隔离)。

实现入口：[runner](../../sqlmate/evaluation/runner.py)、[单轮](../../sqlmate/agent/turn.py)、
[澄清循环](../../sqlmate/agent/clarify/loop.py)、[修复循环](../../sqlmate/agent/repair/loop.py)、
[评测修复适配](../../sqlmate/evaluation/single_case.py)。

## 调用链

### 单轮生成与评测

```text
evaluation.cli
  → runner.evaluate_file
      → dataset.load_samples（字段、身份绑定、表 / 算子标签闸门）
      → split 过滤 → 可选 fast 分层抽样 → limit 截取
      → RunRecorder.create（新建或校验续跑）
      → single_case.evaluate_one（逐题）
          → sandbox.execute_sql / 缓存 gold（只供评测）
          → agent.turn.run_turn
              → agent.generate.generate_sql
                  → schema + 可选身份 + 可选业务口径 + 用户问题
                  → 模型调用 → Generation
              → sandbox.execute_sql（预测 SQL）→ RuntimeTurn
          → 可选自修复运行与评测适配
          → compare_result_sets → 失败归因 → EvalItem
      → records.to_record → 逐题写 items.jsonl → summary.summarize → 汇总产物
```

`generate_sql` 只负责生成，返回 SQL、原始响应、耗时与 token 用量。
`runner` 负责批量与模式组合调度；`single_case` 通过 `agent.turn.run_turn` /
`agent.repair.loop.run_repair` 调用运行内核，
在运行完成后计算 EX 与归因，不自行拼接 prompt。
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
  → agent.clarify.loop.run_clarification
      1. detect_ambiguity
         fast 模型选一个槽位或 abstain
         → 明确口径 / 槽位线索规则过滤
         → 每个固定选项生成候选 SQL
         → 沙箱执行 → compare_result_sets 判定是否有结果分歧
      2. 经 agent.turn.run_turn 生成并执行无澄清基线（turn 1）
      3. 有分歧且未达轮次上限：构造固定问题 → 作答回调
      4. 按有效选项解释重新生成并执行（turn 2）
         → 执行成功采用 turn 2；生成 / 执行失败回退 turn 1
  → ClarifyResult（含真实执行结果）→ 评测适配计算 EX / 归因 → EvalItem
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

### 自修复链路（M3）

`single_case.evaluate_one` 在首轮沙箱执行失败且启用 `--repair` 时，调用
`_run_repair_loop`。该函数现为评测适配器，实际循环位于 `agent.repair.loop`：

```text
评测适配层：问题 / 身份 / 业务口径 + 失败 SQL / 错误码 / 错误信息
  → agent.repair.loop.run_repair（不接收样本对象、gold 或 EX）
      → repair.protocol.repair_sql
          → 构造失败回灌段 → generate_sql → Generation
      → 与上一失败 SQL 完全相同：停止，不再次执行
      → sandbox.execute_sql（生产环境的执行回调可包装缓存）
      → 执行成功：选中该修复轮并停止
      → 执行失败且仍有预算：用最新 SQL 与错误继续修复
  → RepairResult（尝试记录、所选轮次、停止原因、状态历史）
  → 评测适配：build_attempt + EX 比较 / 归因 → EvalItem.repair
```

默认 `max_repairs=2`，指额外修复次数，不含原始生成轮。终止原因包括
`recovered`、`repeated_sql`、`generation_error`、`max_repairs`；未触发时由评测侧
记为 `not_triggered`。生成异常、gold 失败本身、可执行但语义错误均不触发修复。
执行恢复后立即停止，不以 EX 为条件继续尝试；未恢复时保留修复前采用的结果。

修复 prompt 重用原问题、身份、schema 与业务口径，只追加最新失败 SQL 和结构化错误；
不注入 gold、EX、语义归因或完整历史。协议、prompt 和生成封装在 `repair/protocol.py`，
次数控制、执行反馈和选答在 `repair/loop.py`。

### 澄清后修复（M2 + M3）

组合路径由 runner 串接两个子流程。先完成澄清及其回退选择，再由
`single_case.repair_after_clarify` 检查实际采用的 SQL：无 SQL 或执行成功时不修复；
执行失败时追加有界修复。该检查通过传入的预测缓存 / 沙箱执行回调完成，不直接读取 EX。

修复尝试从 `len(item.attempts) + 1` 开始编号，接在全部澄清轨迹之后；成功时
`final_turn` 改为所选修复轮，失败时保留原 `final_turn`。澄清检测、作答与终止元数据保留。
组合运行中的总 EX 转移包含澄清与修复两部分，不能把全部收益或退化归因于修复。

