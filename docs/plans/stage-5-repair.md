# 阶段 5 · 自修复协议与运行入口

任务与验收门见 [阶段 5](../plan.md#stage-5)，本页仅冻结实现和运行规格。
`--repair` 开关、实验卡、run.json 冻结校验、触发判定、错误回灌、有界循环终止/选答与
`attempts` 修复轨迹落盘均已完成；`summary.repair` 汇总矩阵与失败回放留到阶段 5.1。
实验卡为 `artifacts/m3/experiment_card.json`，以下命令是矩阵接入后的正式入口。

## 实验边界（对应阶段 5.0）

- **唯一变量**：A1.1 的 `repair off → on`。对照 run 为
  `20261209T171704_m1_dev140_deepseek-v4-flash-0731-w8a8_6873fa`。
- **固定配置**：同模型、seed=42、temperature=0、thinking off、dev 140、业务口径 v2；
  不接 Schema 检索、few-shot 或澄清，不改题库与 gold。
- **基线事实**：首轮执行失败 5 条（4 条 `column_not_found`、1 条 `table_not_found`），
  均属于 Clear；Edge 22 条全部可执行，`expected_error_hit=0/22` 只作陷阱观测。
- **组合边界**：M2+M3 在 G5 后单独冒烟。组合运行不能用于宣称 M3 相对 A1.1 的独立收益。

正式运行前按 [实验协议](../experiment_protocol.md) 冻结五行实验卡。
`--repair` 默认关闭，`--max-repairs=2`；关闭时应复现 A1.1 单轮路径。

## 编排与轨迹（对应阶段 5.0）

### 触发与回灌

仅当首轮预测 SQL 经沙箱执行返回 `ok=false` 时触发。`llm_error`、`gold_error`、
执行成功但 EX=false 均不进入修复。

每轮修复只获得：原问题、原 schema / 身份 / 业务口径上下文、最新失败 SQL、
最新 `error_code` 与 `error_message`。不得输入 gold SQL、gold 结果、`expected_error`、
候选 SQL、语义归因或比较原因；EX 只在执行后判分，不参与生成、早停和选答。

### 有界循环

1. 根据错误回灌重新生成 SQL，并仍经 `execute_sql` 执行。
2. 执行成功：采用该轮并停止。
3. 提取后的 SQL 与上一失败轮相同：记 `repeated_sql`，回退首轮。
4. 达到 2 次修复仍失败：记 `max_repairs`，回退首轮。
5. 修复生成异常：记录该次 `llm_error`，记 `generation_error`，回退首轮，不做外层隐式重试。

`attempts[0]` 始终保留原始失败；修复轮按生成顺序追加，`final_turn` 指向实际采用轮。
每题记录 `repair={triggered, repair_count, stop_reason, initial_error_code, recovered,
ex_repaired}`；修复动作固定为 `regenerate_with_error`，SQL 与错误转移直接读 attempts，
不引入 LLM 动作分类。

`run.json.repair` 记录循环版本、prompt hash 与 `max_repairs`，续跑逐项校验。
首轮和修复轮分别汇总 token / 延迟，同时保留总成本。

## 计分与矩阵（对应阶段 5.1）

| 指标 | 固定口径 |
|---|---|
| 修复触发数 | 首轮 `failure_type=execution` 的样本数；不是类别总量 |
| 执行恢复率 | 触发样本中终态 `execution_ok=true` 的比例 |
| EX 修复率 | 触发样本中终态 `EX=true` 的比例 |
| 修复退化 | 全量样本中首轮 `EX=true`、终态 `EX=false`；目标为 0 |
| 错误矩阵 | 按首轮 `error_code` 分行，列示触发、恢复、EX 修复及各停止原因 |

`summary.repair` 至少包含 `triggered / recovered / ex_repaired / regressed /
stop_reasons / by_error / tokens / latency_s`，既有 `EX@first`、`EX@final` 与双向转移继续保留。
Edge 单独切片；分母为 0 时比率输出 `null`，不得写成 0%。任一切片 `n<10` 均标记
「样本不足」，不判统计信号。执行成功但 EX=false 只能计执行恢复，不能计 EX 修复。

## 验证与运行顺序

1. **fake model 单测 + 真实沙箱集成测试**：覆盖不触发、成功、重复 SQL、上限、
   生成异常、回退、续跑一致、M2 组合隔离及禁止读取 gold 的静态检查。
2. **失败回放**：从 A1.1 `items.jsonl` 抽取既有 5 条首轮失败 SQL 与错误，直接回放修复链。
   产物放 `artifacts/m3/`，不写正式运行索引，不把回放结果当 dev 140 EX。
3. **fast 集成回归**：验证开关、落盘和成本；触发数不足时只看功能，不据此判修复效果。
4. **dev 140 正式运行**：与 A1.1 配对，登记逐题变化；只有轨迹中存在「首轮执行失败 →
   修复轮执行成功」的样本，才能把 EX 增益归因给 M3。
5. **组合冒烟**：G5 后验证 M2+M3 不互相覆盖终态，另起 run，不修改本轮结论。

实现后的正式命令：

```bash
uv run python -m sqlmate.evaluation.cli --split dev --stage m3 --business-semantics --repair --max-repairs 2
uv run python scripts/compare_runs.py <a1.1_run_dir> <m3_run_dir>
uv run python scripts/report_run.py <m3_run_dir>
```

改代码后运行 `uv run pytest` 与 Pyright；涉及 `summary.summarize` 等裁决层改动时，
按 [D14](../decisions/d14.md) 对改动文件做变异检查，并为新增停止分支、零分母和
小样本分支补负向用例。正式 run 沿用标准四文件与运行索引，结果和退化写入阶段历史。
