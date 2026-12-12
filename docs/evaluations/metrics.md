# EX 与评测指标

[返回评测协议](../evaluation.md)

## EX 定义

执行准确率（Execution Accuracy）：预测 SQL 与 gold SQL 在**同一沙箱**执行后，
结果集等价即算正确。

比较规则：

- 忽略列顺序、列别名、行顺序
- 浮点 / Decimal 四舍五入到 6 位后比较
- NULL 与 NULL 相等；NULL 与 0 不等
- 重复行按多重集比较（出现次数必须一致）
- 列数不同直接判错

实现：`sqlmate/evaluation/adjudication/compare.py`。

## 指标

| 指标 | 定义 |
|---|---|
| 执行通过率 | 预测 SQL 能成功执行的比例 |
| EX | 执行结果集与 gold 等价的比例 |
| 排除 LLM 错误的参考 EX | `ex / (样本总数 - llm_error 数)`；只作参考，主指标分母仍固定为样本总数 |
| 平均 / P95 延迟 | 单题端到端耗时（当前只计 LLM 调用） |
| 错误分布 | 按结构化错误码统计 |
| 语义失败数 | 执行成功但 EX=false 的样本数，不含执行错误、LLM 错误、gold 错误 |
| 已归因语义失败 | 语义失败中带有具体语义标签（不含 `unknown_semantic`）的数量，与语义失败数的差值即未归因 |
| `ambiguous_intent` 命中数 | 首轮预测命中 ambiguous 样本另一条合法候选的条数；只作观测，不改变 EX |
| 分层 EX（scope） | 按 `global` / `customer` 切片，对比身份注入的行为差异 |
| 预期错误命中率 | edge 样本中实际 `error_code` 等于 `expected_error` 的比例 |

