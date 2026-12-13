# 阶段 4 · 澄清协议与运行入口

任务与验收门见 [阶段 4](../plan.md#stage-4)，本页仅保留执行规格与操作入口。

## 协议冻结（对应阶段 4.0）

v1 六槽位：`time_range`、`sales_amount`、`amount_basis`、`aggregation_grain`、
`null_policy`、`sales_volume`。不含 `positive_review_definition`、`customer_grain`、
`time_granularity`、`time_field`、`order_status_scope`；锚点包含规则已由阶段 3.6 固定。

每题一问一槽，2～3 个固定枚举选项，输出：
`{slot, question, options[{id, label, interpretation}], default_option_id}`。
协议常量与校验以 [clarify/protocol.py](../../sqlmate/agent/clarify/protocol.py) 为准；
意图映射以 [clarify_oracle.py](../../sqlmate/evaluation/clarify/clarify_oracle.py) 为准。
协议与映射分别版本化并记录 hash；改协议升级版本、另起 run，不能续写旧配置。
映射仅供模拟器、评分和离线校准读取，运行时不得读 gold 标注。

## 运行时与模拟器（对应阶段 4.1–4.3）

检测、重生成、异常降级及终态选择以 [架构调用链](../architecture/agent-flow.md#澄清链路m2)
与 [轨迹契约](../architecture/contracts.md#首轮轨迹与终态) 为准。
模拟器当前为 v2（2026-12-12），作答规则以
[user_simulator.py](../../sqlmate/evaluation/clarify/user_simulator.py) 为准：
`wrong_slot` 弃权返回 `None`，不以协议默认项覆盖首轮答案。
v1 的默认项作答仅保留在 [历史记录](../history/stage_4.md)，不得用于新运行。

## 运行与计分（对应阶段 4.4）

先按 [实验协议](../experiment_protocol.md) 写实验卡；运行顺序为靶集冒烟、
固定 fast 切片、dev 全量。靶集调试不构成正式 run，不写正式运行索引。
正式运行使用：

```bash
uv run python -m sqlmate.evaluation.cli --split dev --stage m2 --business-semantics --clarify --max-turns 2
```

目标集冻结、评分命令与分母统一见 [M2 计分协议](../evaluations/m2-acceptance.md)。
与 A1.1 配对，登记全部退化；模型波动需登记逐题槽位、SQL 与 EX 差异。
首次失败与修复复评的 run ID、指标、测试和排障记录仅在 [阶段历史](../history/stage_4.md) 维护。
