# 语义错误归因

[返回评测协议](../evaluation.md)

归因只解决一个问题：失败时，是**执行不通**，还是**执行通了但理解错了**。
前者沿用沙箱错误码，后者使用语义标签，两者不重叠。

## 失败分层

| 结果 | 判定 | 标签来源 | 是否计入语义分布 |
|---|---|---|---|
| 正确 | 执行成功且 EX=true | 无 | 否 |
| 执行错误 | 预测 SQL 执行失败 | 沙箱 `error_code`（见「标签字典 · 执行错误码」） | 否 |
| 生成错误 | LLM 调用或 SQL 提取失败 | `llm_error:*` | 否 |
| gold 错误 | gold SQL 执行失败 | `gold_error:*` | 否 |
| 语义错误 | 执行成功但 EX=false | 规则归因 | 是 |

gold 错误说明评测样本本身有问题，必须先修样本，不能算作模型失败。

## 语义标签

| 标签 | 中文 | 判定信号 |
|---|---|---|
| `wrong_table` | 选表错 | 预测缺少 gold 必需的表，或替换表且无更具体的聚合参数/投影差异；多表（pred 超集）或换表取列时降级到更具体标签 |
| `wrong_column` | 选列错 | 表相同，但投影、聚合或过滤使用的业务列不同 |
| `wrong_join_path` | join 路径错 | 表间连接关系、连接键或内外连接方式不同 |
| `wrong_aggregation_grain` | 聚合粒度错 | `GROUP BY`、`DISTINCT`、聚合嵌套层级或统计实体不同 |
| `wrong_time_basis` | 时间口径错 | 时间字段、月/周粒度或滚动窗口不同；区间谓词经语义归一化后比较（`EXTRACT(YEAR)=YYYY` 与半开区间等价不视为差异），`IS NULL`/`IS NOT NULL` 归 `wrong_filter` |
| `wrong_filter` | 过滤条件错 | 非时间条件不同，如订单状态、NULL、品类、支付类型 |
| `wrong_result_shape` | 结果形状错 | 输出列数、标量/列表形态、TopN/LIMIT、分组输出形态不同 |
| `ambiguous_intent` | 口径歧义 | 预测 SQL 实际采用了 ambiguous 样本中的另一种候选解释 |

`ambiguous_intent` 的判定优先比较候选解释：预测 SQL 规范化后等于某条非 gold 候选，
或执行后与该候选结果集等价（用 `compare_result_sets`），即认定为另一种解释。
由于 ambiguous 样本入库时已校验候选结果存在分歧，这一判断是可靠的。

## 主标签优先级

同一道题可能有多个结构差异，只记录一个主标签，按固定顺序取第一个命中项，
保证重复运行结果一致、分布可以求和：

```text
ambiguous_intent
→ wrong_table
→ wrong_join_path
→ wrong_time_basis
→ wrong_aggregation_grain
→ wrong_filter
→ wrong_column
→ wrong_result_shape
→ unknown_semantic
```

原则：

- 优先记录上游结构根因，例如缺表不再重复记为选列错；
- 时间列差异归时间口径，不重复归普通选列错；
- 连接键差异归 join 路径，不归过滤或选列错；
- 表差异被判定为非根因时（预测多表为 gold 超集，或换表且存在聚合参数/投影差异），跳过 `wrong_table` 与涉及换表的伴随 join，先判定更具体的差异（时间/聚合/过滤/列/形状）；
- 结果形状只在没有其他明确结构差异时使用；
- 规则无法可靠判断时记 `unknown_semantic`，不允许留空或强行猜测。

## 记录结构

逐题记录中的 `attribution` 统一为：

```json
{
  "label": "wrong_aggregation_grain",
  "failure_type": "semantic",
  "source": "rule",
  "detail": "gold 按订单聚合后求平均，预测直接按支付记录求平均",
  "evidence": {
    "gold_group_by": ["order_id"],
    "pred_group_by": [],
    "compare_reason": "结果集内容不一致"
  }
}
```

执行失败的记录结构相同，但 `failure_type="execution"`、`source="sandbox"`，
`label` 取沙箱错误码。

逐题记录同时保留 `attempts`、`first_attempt` 与 `final`：

- `attempts[0]` 是首轮尝试，`attempt` 字段按轮次递增；
- 顶层 `attribution` 与 `first_attempt` 固定取首轮，不随终态变化；
- `final` 只表示终态结果（SQL、EX、错误码、轮数、`expected_error_hit`）；
- `sample.expected_error` 记录 edge 样本的预期错误码，`final.expected_error_hit`
  表示实际错误码是否命中预期。

`summary.json` 中的 `failure_types` / `semantic_errors` / `attribution` /
`unknown_semantic` 固定按首轮统计，终态失败类型单独放在 `final_failure_types`。
这样接入自修复后，“首轮答错、终态答对”的样本仍会进入错误分布，
不会因后续优化被消解。

分层切片：

- `attribution_by_category`：按 clear / ambiguous / edge 分别统计首轮标签；
- `attribution_by_operator`：按算子标签分别统计首轮标签，一个样本可计入多个算子；
- `expected_error`：输出 edge 预期错误的总数、命中、未命中及按错误码拆分。

## 约束

1. 归因记录的是**首轮**结果，不依赖自修复后的终态，避免前序优化消解样本；
2. 只做确定性规则归因，不调用 LLM，保证可复现、可单测、无额外 token；
3. 标签枚举与优先级顺序以 `sqlmate/evaluation/adjudication/attribution.py` 为唯一来源，本文档只解释语义；
4. 归因结果只用于决定优化优先级，不得据此改写题目或 gold SQL。

> 实现：`sqlmate/evaluation/adjudication/attribution.py`。接入后逐题的 `attempts[0].attribution`
> 与顶层 `attribution` 同步记录首轮归因，`summary.json` 输出 `semantic_errors` 与
> `unknown_semantic` 计数。

