# 评测集填表手册（阶段 1.1）

> 面向人工补题。目标是**最少思考、直接照抄**：分工告诉你哪些字段不用管，
> 片段库给你可直接粘贴的 `semantics` 句子，槽位/错误码库帮你定 ambiguous 和 edge。
> 配额与覆盖矩阵见 [coverage.md](coverage.md)；字段契约与校验见 [evaluation.md](evaluation.md)。

## 0. 总量与分配（207 条）

| 子集 | 现有 | 目标 | 新增 | dev | test |
|---|---|---|---|---|---|
| Clear | 10 | 127 | +117 | 83 | 44 |
| Ambiguous | 10 | 50 | +40 | 35 | 15 |
| Edge | 10 | 30 | +20 | 22 | 8 |
| 合计 | 30 | 207 | +177 | 140 | 67 |

现有 30 条全部固定进 dev，不参与切分；新增 177 条由 seed=42 分层切分（`scripts/split_eval.py`），
dev 140 / test 67，test 封存后不得用于 few-shot 或调优。

## 1. 分工：哪些字段你要填，哪些不用管

| 字段 | 谁填 | 你要做的 |
|---|---|---|
| `id` | 脚本 | 不管，格式 `clear_011` 递增 |
| `split` | 脚本 | 补题时**留空**，最后切分脚本统一填 |
| `question` | **人** | 核心，照 §2 问题形式库写 |
| `gold_sql` | **人** | 照模板写，必须能跑通；Clear 要确认唯一解 |
| `tables` | 脚本抽 + 人确认 | 不用手填，脚本从 gold 抽；抽完扫一眼对不对 |
| `operators` | 脚本推断 + 人复核 | 不用手填；重点复核 `null_handling`、`join` 有没有漏/多 |
| `difficulty` | 规则初判 + 人定 | 照 §3 定级规则套 |
| `category` | 人定 | 按批次：clear / ambiguous / edge |
| `scope` | 人定 | 默认 `global`；答案必须限定在当前登录用户本人数据内时填 `customer`；用户口吻但查询全平台的推荐/热销类问题仍填 `global` |
| `customer_unique_id` | 脚本从池选 | `scope=customer` 时脚本从 `customer_pool.json` 选，你确认数据匹配 |
| `semantics` | **人填** | 照 §4 片段库挑句子，必含 `row_grain`，至少 1 条 |
| `ambiguity` | **人填** | ambiguous 必填，照 §5 槽位库 |
| `expected_error` | **人定** | edge 必填，照 §6 错误码库选 |
| `notes` | 人填（可选） | 易错点，不承担口径定义 |

> 脚本会回填 `id` / `split` / `tables` / `operators`，但**不会替你判断对错**——
> `semantics` 是否贴合本条 gold、ambiguous 候选是否真有分歧、edge 陷阱是否成立，必须人确认。

## 2. 问题形式库（照着改）

按能力组合给句式。`<X>` 是你替换的业务词，`→` 后面是 gold 的典型写法。

### Clear 单表
- 计数：「`<X>` 的数量是多少？」→ `count(*) FROM <表>`
- 时间过滤计数：「`YYYY 年 MM 月` 的 `<X>` 是多少？」→ `WHERE ts >= 'YYYY-MM-01' AND ts < '下月-01'`
- 去重计数：「有多少个不同的 `<X>`？」→ `count(DISTINCT <col>)`
- 求和：「`<X>` 的总额是多少？」→ `sum(<col>)`
- 平均：「平均每个 `<X>` 的 `<Y>` 是多少？」→ `avg(<col>)`（注意分母粒度，见 semantics row_grain）
- min/max：「最早/最晚的 `<X>` 是？」「最低/最高的 `<Y>` 是？」→ `min()` / `max()`
- NULL 统计：「尚未 `<X>` 的有多少？」→ `WHERE <col> IS NULL`

### Clear 分组 / TopN
- 分组：「各 `<X>` 的 `<Y>` 分别是多少？」→ `GROUP BY <col>`
- TopN：「`<Y>` 最多/最高的 N 个 `<X>` 是哪些？」→ `GROUP BY ... ORDER BY ... DESC LIMIT N`
- 分档：「`<X>` 按档位分布？」→ `CASE WHEN ... THEN ... END` 分组
- having：「`<Y>` 超过 N 的 `<X>` 有哪些？」→ `GROUP BY ... HAVING count(*) > N`

### Clear 多表 join（两表为主，少量三表）
- 州/城市维度：`orders JOIN customers ON customer_id`
- 品类/商品属性：`order_items JOIN products ON product_id`
- 英语品类名：`products JOIN product_category_translation ON product_category_name`
- 卖家：`order_items JOIN sellers ON seller_id` 或 `sellers` 单表
- 支付：`orders JOIN order_payments ON order_id`
- 评价：`orders JOIN order_reviews ON order_id`
- 地理聚合：`customers/sellers JOIN geolocation ON zip_code_prefix`（注意多对多，需聚合）

### Clear 嵌套 / 子查询
- 先按订单聚合再求平均：「平均每笔订单的 `<X>`」→ 子查询 `GROUP BY order_id` 外层 `avg()`
- 时间粒度趋势：「`YYYY` 年每个月的 `<X>`」→ `date_trunc('month', ts)` + `GROUP BY 1`

> 先看 [coverage.md](coverage.md) §5 算子矩阵，`min` / `having` 目前为 0，必须补；
> `case_when` / `max` 各 1 条，也要补。

## 3. difficulty 定级规则（规则初判，人复核）

| 级别 | 判定 | 例子 |
|---|---|---|
| `simple` | 单表 + 1–2 个算子，无嵌套 | `count`、`count+time_filter`、`distinct`、单表 `avg/min/max` |
| `medium` | 两表 join，或含 `group_by`，或一层子查询 | 分组 TopN、join 后聚合、`date_trunc` 趋势 |
| `hard` | 三表及以上 join，或嵌套聚合（先聚合再聚合），或多口径组合 | 三表 join + 子查询 + 多维度 semantics |

不按模型答对率定级，只看题目结构。

## 4. semantics 片段库（直接挑句子粘贴）

每条样本**至少 1 条**，且**必须包含 `row_grain`**。从下面挑贴合本条 gold 的，改下具体字段即可。
维度只能取这 6 个：`amount_basis` / `time_basis` / `customer_grain` / `order_status` / `row_grain` / `null_policy`。

### amount_basis（金额口径）
- `销售额取 order_items.price，不含 freight_value 运费`
- `支付金额取 order_payments.payment_value，多笔支付先按 order_id 求和`
- `每笔订单先 sum(payment_value)，再按 <维度> 求平均`
- `<阈值> 作用于单行 order_items.price，不是订单总金额`
- `比较的是商品金额 price，不是支付金额 payment_value`

### time_basis（时间口径）
- `按下单时间 order_purchase_timestamp，区间为 [YYYY-MM-DD, YYYY-MM-DD)`
- `按 order_purchase_timestamp 的自然月统计，区间 [YYYY-MM-DD, YYYY-MM-DD)`
- `以全表 max(order_purchase_timestamp) 为锚点向前滚动 N 天，不是自然月，也与当前日期无关`
- `配送天数 = order_delivered_customer_date - order_purchase_timestamp，按自然日折算`
- `比较 <时间字段A> 与 <时间字段B> 的先后`
- `按下单时间统计，不按签收时间`

### customer_grain（客户粒度）
- `州按订单的 customer_id 关联 customers.customer_state，不按 customer_unique_id 去重`
- `客户数按 customer_unique_id 去重，不按 customer_id`
- `按 customer_id 记录计，同一 customer_unique_id 的多笔订单不合并`

### order_status（订单状态）
- `未过滤订单状态，取消和不可用订单也计入`
- `未过滤订单状态，仅以 <字段> 非空作为过滤条件`
- `仅统计已签收（order_delivered_customer_date IS NOT NULL）的订单`（若 gold 真过滤了才写这条）

### row_grain（行粒度，必填）
- `每行订单计 1 单，count(*) 即订单数`
- `商品件数按 order_items 行项目 count(*)，不代表 quantity 字段（无此字段）`
- `按订单去重 count(DISTINCT order_id)，同一订单多笔 <支付/明细> 只计 1`
- `每条 order_reviews 记录计 1 条，不按订单去重`
- `分母是订单数，不是支付记录数`
- `每个 sellers 记录计 1 个卖家`
- `统计 order_items 明细条数，不是订单数`
- `先按订单聚合，再对订单求平均，分母是订单数`

### null_policy（空值策略）
- `<字段> 为 NULL 的记录不满足 >/< 条件，自动排除`
- `avg 忽略 <字段> 为 NULL 的记录`
- `排除 <字段> 为 NULL 的记录`
- `未对 <字段> 做空值处理，NULL 会单独成组`
- `IS NULL 的记录计入结果，不是排除`
- `<字段> 为 NULL 时 CASE 落入 ELSE，按非 <X> 处理`
- `用 INNER/LEFT JOIN 决定 NULL 品类是否计入（排除/归为 unknown）`

## 5. ambiguity 槽位库（ambiguous 必填）

结构固定：
```json
"ambiguity": {
  "slot": "<槽位名>",
  "user_intent": "<gold 选中的解释，一句话>",
  "candidate_sqls": ["<gold_sql>", "<另一条候选>", "..."]
}
```
硬约束：`gold_sql` 必须在 `candidate_sqls` 里；至少 2 条候选；候选必须都能执行，且**结果集不同**（校验器会查）。

从现有 10 条总结的槽位（新增优先补 coverage 里为 0 的 `order_status_scope`、`null_policy`）：

| slot | 含义 | 候选分歧点 | 已有例子 |
|---|---|---|---|
| `time_range` | 时间范围 | 滚动 N 天（max 锚点）vs 自然月/自然周 | ambiguous_001 |
| `time_granularity` | 时间粒度 | 月 vs 周 vs 日 | ambiguous_007 |
| `time_field` | 时间字段 | 下单时间 vs 签收时间 vs 批准时间 | ambiguous_009 |
| `sales_amount` | 销售额是否含运费 | `sum(price)` vs `sum(price+freight_value)` | ambiguous_002 |
| `amount_basis` | 金额来源 | 支付金额 `payment_value` vs 商品金额 `price` | ambiguous_006 |
| `sales_volume` | 销量定义 | 件数 `count(*)` vs 订单数 `count(distinct order_id)` vs 金额 `sum` | ambiguous_005 |
| `aggregation_grain` | 聚合粒度 | 按记录直接 avg vs 先按订单聚合再 avg（`avg(sum)` vs `avg(avg)`） | ambiguous_003（差异≈0，待替换）/ 010 |
| `customer_grain` | 客户粒度 | `customer_unique_id` vs `customer_id` | ambiguous_004 |
| `positive_review_definition` | 好评定义 | ≥4 分 vs =5 分 | ambiguous_008 |
| `order_status_scope` | 订单状态范围 | 全部订单 vs 仅 delivered/有效 | 待补（coverage 0 条） |
| `null_policy` | NULL 归属 | NULL 品类计入（归 unknown）vs 排除 | 待补（coverage 0 条） |

写候选的技巧：以 gold 为基准，**只改一个维度**得到另一条候选，这样分歧干净、归因清晰。
例如金额口径题：候选 A 用 `payment_value`，候选 B 用 `price + freight_value`，其余完全相同。

### `aggregation_grain` 选材约束

两种口径的差异来自**表的 1:N 重复率与单内方差**，不是写法本身有绝对优劣：

- 重复率过低时两种口径近似等价，模型口径错了结果也几乎一样，不能考出差异，**不要用来出题**。
- 实测参考（2026-12-08 沙箱）：`order_reviews` 仅 547 个订单有多条评价（约 0.55%，最多 3 条/单），逐条 4.08642 vs 按订单 4.08679，差异 0.0004，**不建议**；`order_payments` 约 3% 订单多行（最多 29 行），2.8533 vs 2.9809，可用；`order_items` 约 8.7% 订单多行，差异最大，优先用。
- 一单一行或可视为一单一行（如 `orders`）的表会构成**伪歧义**，应归 Clear 并在题干写死粒度。
- 写「先聚合再平均」时必须明确是 `avg(sum)` 还是 `avg(avg)`：payment 上分别为 2.9809 与 2.9147，后者一般不是用户想要的「平均每单」。

## 6. edge 错误码库（edge 必填）

Edge 只放**执行错误陷阱**，不放高阶语义陷阱（语义陷阱归 Clear/Ambiguous）。
`expected_error` 从下表选，且题目要能**自然诱发**模型犯这个错。

| expected_error | 含义 | 怎么设计陷阱 | 已有例子 |
|---|---|---|---|
| `column_not_found` | 列不存在 | 源数据有拼写怪字段，模型会臆造正确写法：`product_name_lenght`（非 length）、`customer_unique_id`（非 unique_customer_id）、`customer_state`（非 state）、`shipping_limit_date`（非 shipping_deadline）、`order_delivered_customer_date`（非 order_delivered_date） | edge_001/002/003/004/006/007/009/010 |
| `table_not_allowed` | 表不在白名单 | 表单复数拼写：`order_item`（应为 order_items），本地白名单先拦截；`table_not_found` 需白名单表在库中缺失，正常环境不可达 | 待补 |
| `syntax_error` | 语法错 | 模型写 MySQL 方言：`DATE_FORMAT(...)`、`YEAR(col)=2018` 写法；或非法日期 `'2018-02-30'` | edge_008 |
| `undefined_function` | 函数不存在 | MySQL 函数在 PG 没有：`IFNULL`、`NOW()`、`DATE_FORMAT`、`DATEDIFF` | 待补 |
| `grouping_error` | 分组错 | SELECT 出现非聚合列但不在 GROUP BY：`SELECT customer_id, count(*) FROM orders GROUP BY customer_state` | 待补 |
| `ambiguous_column` | 列歧义 | join 后引用同名列未加表别名：`SELECT customer_id FROM orders JOIN order_items ...` | 待补 |
| `cardinality_violation` | 子查询基数 | 子查询返回多行却用 `=`：`WHERE price = (SELECT price FROM order_items)` | edge_005 |
| `type_mismatch` | 类型不兼容 | 字符串与数字比较、UNION 列类型不同 | 待补 |

> 注意（来自诊断冒烟观测）：现有列名/语法低级陷阱对当前模型**全部失效**（0/10 命中）。
> 扩集时优先补 `table_not_allowed` / `undefined_function` / `grouping_error` / `ambiguous_column`
> 等未覆盖的码；`column_not_found` 已有 8 条，只需补到 10 条即可，不要再堆。

## 7. 填写流程（每批做完跑一次校验）

0. 先生成草稿骨架（预填 `id` / `category` / `difficulty` / `expected_error` /
   `ambiguity.slot`，人填字段留空）：
   ```bash
   uv run python scripts/gen_draft.py
   ```
   输出 `data/eval/draft.json`（170 条骨架 + 3 条 D 组补充 = 173 条，按 clear → ambiguous → edge 排序，
   难度 / 槽位 / 错误码已按 coverage 配额分配好）。`split` 留空，最后切分脚本统一填。
1. 打开 `data/eval/draft.json`，按批次顺序逐条填写（clear 前 110 条、
   ambiguous 中间 40 条、edge 后 20 条）。
2. 写 `question`（套 §2）+ `gold_sql`。
3. 按类别补必填：
   - Clear：人确认问法**唯一解**（无并列正确解释）。
   - Ambiguous：`slot` 已预填，补 `user_intent` 与 `candidate_sqls`（≥2 条候选且结果不同，套 §5）。
   - Edge：`expected_error` 已预填，确认该陷阱确实成立（套 §6）。
4. 填 `semantics`（从 §4 挑，必含 `row_grain`，至少 1 条）。
5. 填 `tables` / `operators`（目前手填；`id` / `difficulty` 已由草稿预填），人复核。
6. 跑校验，不合格当场修：
   ```bash
   uv run python -m sqlmate.evaluation.dataset.validate --file data/eval/gold.json
   ```
   校验项：gold 可执行、未截断、两次结果一致、ambiguous 候选有分歧。
7. 全部补完后，跑切分脚本（seed=42）填 `split`，封存 test。
