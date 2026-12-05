# 评测协议

## EX 定义

执行准确率（Execution Accuracy）：预测 SQL 与 gold SQL 在**同一沙箱**执行后，
结果集等价即算正确。

比较规则：

- 忽略列顺序、列别名、行顺序
- 浮点 / Decimal 四舍五入到 6 位后比较
- NULL 与 NULL 相等；NULL 与 0 不等
- 重复行按多重集比较（出现次数必须一致）
- 列数不同直接判错

实现：`sqlmate/evaluation/compare.py`。

## 指标

| 指标 | 定义 |
|---|---|
| 执行通过率 | 预测 SQL 能成功执行的比例 |
| EX | 执行结果集与 gold 等价的比例 |
| 平均 / P95 延迟 | 单题端到端耗时（当前只计 LLM 调用） |
| 错误分布 | 按结构化错误码统计 |
| 语义失败数 | 执行成功但 EX=false 的样本数，不含执行错误、LLM 错误、gold 错误 |
| 已归因语义失败 | 语义失败中带有具体语义标签（不含 `unknown_semantic`）的数量，与语义失败数的差值即未归因 |
| 预期错误命中率 | edge 样本中实际 `error_code` 等于 `expected_error` 的比例 |

## 语义错误归因

归因只解决一个问题：失败时，是**执行不通**，还是**执行通了但理解错了**。
前者沿用沙箱错误码，后者使用语义标签，两者不重叠。

### 失败分层

| 结果 | 判定 | 标签来源 | 是否计入语义分布 |
|---|---|---|---|
| 正确 | 执行成功且 EX=true | 无 | 否 |
| 执行错误 | 预测 SQL 执行失败 | 沙箱 `error_code` | 否 |
| 生成错误 | LLM 调用或 SQL 提取失败 | `llm_error:*` | 否 |
| gold 错误 | gold SQL 执行失败 | `gold_error:*` | 否 |
| 语义错误 | 执行成功但 EX=false | 规则归因 | 是 |

gold 错误说明评测样本本身有问题，必须先修样本，不能算作模型失败。

### 语义标签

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

### 主标签优先级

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

### 记录结构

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

### 约束

1. 归因记录的是**首轮**结果，不依赖自修复后的终态，避免前序优化消解样本；
2. 只做确定性规则归因，不调用 LLM，保证可复现、可单测、无额外 token；
3. 标签枚举与优先级顺序以 `sqlmate/evaluation/attribution.py` 为唯一来源，本文档只解释语义；
4. 归因结果只用于决定优化优先级，不得据此改写题目或 gold SQL。

> 实现：`sqlmate/evaluation/attribution.py`。接入后逐题的 `attempts[0].attribution`
> 与顶层 `attribution` 同步记录首轮归因，`summary.json` 输出 `semantic_errors` 与
> `unknown_semantic` 计数。

## 运行协议

1. 评测前固定 `temperature=0.0`、`seed=42`、`enable_thinking=False`。
2. 所有 SQL（含 gold）必须走沙箱。
3. 每次运行记录：模型名、seed、逐题 SQL、EX、耗时、错误码。
4. `test` 集封存，只在最终版跑一次；few-shot 只从 dev 取。
5. 模型或 embedding 变更必须作为独立 experiment 记录。

## 样本字段

人工维护的 gold 集统一放在 `data/eval/gold.json`（切分前唯一源），字段规范：

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 全局唯一，格式 `{category}_{序号}` |
| `question` | 是 | 中文问题 |
| `gold_sql` | 是 | 标准答案 SQL，必须可执行 |
| `category` | 是 | `clear` / `ambiguous` / `edge` |
| `difficulty` | 否 | `simple` / `medium` / `hard` |
| `tables` | 否 | gold SQL 涉及的表，必须在沙箱白名单内 |
| `operators` | 否 | 算子标签，见 `dataset.py` 中的枚举 |
| `split` | 否 | `dev` / `test`，切分前留空 |
| `ambiguity` | ambiguous 必填 | `{slot, user_intent, candidate_sqls}`，候选 SQL ≥ 2 且 `gold_sql` 必须是其中之一 |
| `expected_error` | edge 必填 | 必须是沙箱可返回的错误码 |
| `semantics` | 是 | gold SQL 的隐含口径，见下节；每条样本至少 1 条 |
| `notes` | 否 | 易错点等人工备注，不承担口径定义 |

### gold 口径备注

`semantics` 是结构化数组，每条记录 `dimension` 与 `assumption`：

```json
[
  {"dimension": "amount_basis", "assumption": "销售额取 order_items.price，不含运费"},
  {"dimension": "time_basis", "assumption": "按下单时间统计自然月"}
]
```

固定维度：

| dimension | 记录内容 |
|---|---|
| `amount_basis` | 金额字段、是否含运费、多支付行是否累加 |
| `time_basis` | 时间字段、自然月/滚动窗口、区间边界 |
| `customer_grain` | `customer_id` 与 `customer_unique_id`、按人还是按单 |
| `order_status` | 有效订单定义、是否排除取消/不可用 |
| `row_grain` | 订单、订单行、支付行、评价行及去重口径 |
| `null_policy` | NULL 是计入、排除还是单独成组 |

约束：

1. `data/eval/gold.json` 的每条样本都必须有 `semantics`，由单测强制；
2. 口径描述必须能落到 gold SQL 的具体写法，不能只写“注意字段拼写”；
3. ambiguous 样本只写 gold 选中解释的口径，其他候选由 `ambiguity` 记录；
4. edge 样本的 `notes` 保留易错点，`semantics` 写正确口径；
5. `semantics` 会写入 `items.jsonl` 的 `sample` 块，并在 `failures.md` 中展示，
   校准失败样本时不需要回查 `gold.json`。

## gold 校验

每条 gold 入库前必须通过：

```bash
uv run python -m sqlmate.evaluation.validate
uv run python -m sqlmate.evaluation.validate --file data/eval/gold.json
```

校验项：

1. gold SQL 在沙箱执行成功；
2. 结果未被行数上限截断；
3. 连续两次执行结果集等价；
4. ambiguous 样本的候选 SQL 均可执行，且至少两条结果不同（否则不构成歧义）。

## 当前 smoke 集

- 位置：`data/eval/smoke.json`，10 条自拟问题
- 覆盖：计数、分组、时间过滤、聚合、join
- 最近结果：EX 10/10，执行通过率 100%
- 局限：题目偏简单，不能作为 baseline；延迟存在网关侧尖峰
  （单题曾出现 28s / 116s，错误码仍为 ok）
- 定位：保留为快速回归集，不并入正式 230 条

## 阶段 1 样例集（进行中）

- 位置：`data/eval/gold.json`
- 当前规模：30 条（Clear / Ambiguous / Edge 各 10）
- 校验结果：30/30 通过（可执行、稳定、未截断、歧义候选有分歧）
- 后续：按 Clear → Ambiguous → Edge 扩到 150 / 50 / 30，最后切分 dev 155 / test 75

## 命令

```bash
uv run python -m sqlmate.evaluation.cli
uv run python -m sqlmate.evaluation.cli --limit 3
uv run python -m sqlmate.evaluation.cli --file data/eval/dev.json
```

## 后续评测集规划

| 子集 | 总数 | dev | test | 内容 |
|---|---|---|---|---|
| Clear | 150 | 100 | 50 | 无歧义、唯一解 |
| Ambiguous | 50 | 35 | 15 | 歧义槽位 + 多候选 |
| Edge | 30 | 20 | 10 | 预期错误类型 |
| 合计 | 230 | 155 | 75 | |
