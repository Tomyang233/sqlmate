# 评测集覆盖矩阵与补题配额（阶段 1.1）

> 基于 2026-12-06 的 `data/eval/gold.json`（30 条）统计。
> 本文只定义**补题配额**，不改变评测协议；所有新增样本仍以 gold 校验与字段规范为准。
> 现有 30 条固定进 dev，不参与 test 切分。
> 填表操作见 `dataset_authoring_guide.md`。

## 样本规模演进

| 版本 | 规模 | 构成 | 说明 |
|---|---:|---|---|
| DEMO | 30 | Clear 10 / Ambiguous 10 / Edge 10 | 诊断冒烟集，固定进 dev |
| 正式库目标 | 200 | Clear 120 / Ambiguous 50 / Edge 30 | 补题配额；Ambiguous / Edge 不变，Clear 从 150 缩至 120 |
| 建库期追加 | 200 + 3 = 203 | Clear 123 / Ambiguous 50 / Edge 30 | 库未建完时提前补入 3 条 D 组反连接题（`clear_121`～`123`） |
| 当前 | 207 | Clear 127 / Ambiguous 50 / Edge 30 | 另有 4 条 id 冲突题改号并入（`clear_124`～`127`）；dev 140 / test 67，test 已封存 |

> 数量差异来自补充新情况与合并冲突，不是重复计数；后续样本 ID 只追加、不重排。

## 1. 总量与目标

| 子集 | DEMO | 目标 | 新增 |
|---|---|---|---|
| Clear | 10 | 120 | +110 |
| Ambiguous | 10 | 50 | +40 |
| Edge | 10 | 30 | +20 |
| 合计 | 30 | 200 | +170 |

## 2. 难度矩阵

| 子集 | 现有 simple/medium/hard | 目标 simple/medium/hard | 新增 simple/medium/hard |
|---|---|---|---|
| Clear | 4 / 6 / 0 | 46 / 54 / 20 | +42 / +48 / +20 |
| Ambiguous | 3 / 6 / 1 | 10 / 26 / 14 | +7 / +20 / +13 |
| Edge | 3 / 6 / 1 | 10 / 14 / 6 | +7 / +8 / +5 |
| 合计 | 10 / 18 / 2 | 66 / 94 / 40 | +56 / +76 / +38 |

目标占比：simple 33.0% / medium 47.0% / hard 20.0%。
实际 207 条：simple 62（30.0%）/ medium 102（49.3%）/ hard 43（20.8%）。
DEMO hard 仅 2 条（6.7%），扩集要明显补 hard，但不按模型答对率调难度。

## 3. 表覆盖矩阵

数字为**样本触达次数**（一条样本涉及多张表会重复计数），不是样本总数。

| 表 | 现有 | 目标 | 新增 | 说明 |
|---|---|---|---|---|
| orders | 13 | 90 | +77 | 核心事实表，计数/趋势/配送都依赖 |
| order_items | 9 | 70 | +61 | GMV、件数、品类、卖家分析 |
| customers | 5 | 50 | +45 | 州/城市/客户粒度 |
| order_payments | 5 | 45 | +40 | 支付方式、分期、金额口径 |
| products | 4 | 38 | +34 | 品类、商品属性 |
| order_reviews | 3 | 25 | +22 | 评分、好评率、评价时间 |
| sellers | 1 | 22 | +21 | 现有严重不足 |
| product_category_translation | 1 | 18 | +17 | 葡语/英语品类映射 |
| geolocation | 0 | 12 | +12 | 现有完全空白 |
| 合计触达 | 41 | 370 | +329 | 平均 1.6 表/题 |

注意：

- `geolocation` 约 100 万行，且与 `customers` / `sellers` 的 zip 前缀是多对多关系；
  只用于州/城市/经纬度聚合，禁止无条件全表 join。
- `sellers` 与 `product_category_translation` 现有覆盖过低，扩集前两批优先补。

## 4. 表数结构

| 结构 | 现有 | 目标 | 新增 |
|---|---|---|---|
| 单表 | 21 | 110 | +89 |
| 两表 | 7 | 100 | +93 |
| 三表 | 2 | 20 | +18 |
| 多表合计 | 9 | 120 | +111 |

现有单表占 70%，扩集后降到约 48%；新增题中多表应占约 55%，
以保证 join 路径与归因切片有足够样本。

## 5. 算子矩阵

数字为样本数（一条样本可打多个标签）。`min` / `having` 目前为 0，必须补。

| 算子 | 现有 | 目标 | 新增 |
|---|---|---|---|
| count | 18 | 100 | +82 |
| group_by | 15 | 80 | +65 |
| join | 9 | 120 | +111 |
| sum | 6 | 60 | +54 |
| avg | 8 | 50 | +42 |
| min | 0 | 15 | +15 |
| max | 1 | 20 | +19 |
| having | 0 | 15 | +15 |
| time_filter | 7 | 75 | +68 |
| date_trunc | 4 | 45 | +41 |
| order_limit | 7 | 50 | +43 |
| distinct | 4 | 30 | +26 |
| null_handling | 5 | 40 | +35 |
| subquery | 4 | 45 | +41 |
| case_when | 1 | 20 | +19 |

## 6. 语义维度矩阵

`row_grain` 要求每条样本都有；其余维度按业务场景覆盖。

| 维度 | 现有 | 目标 | 新增 |
|---|---|---|---|
| row_grain | 30 | 200 | +170 |
| time_basis | 10 | 75 | +65 |
| amount_basis | 7 | 60 | +53 |
| customer_grain | 5 | 40 | +35 |
| order_status | 17 | 65 | +48 |
| null_policy | 13 | 55 | +42 |

## 7. Ambiguous 槽位矩阵

现有 9 个槽位、10 条样本；目标 50 条，新增 40 条。

| 槽位 | 现有 | 目标 | 新增 | 典型歧义 |
|---|---|---|---|---|
| time_range | 1 | 5 | +4 | 滚动 30 天 vs 自然月 |
| time_granularity | 1 | 4 | +3 | 月 vs 周 vs 日 |
| time_field | 1 | 5 | +4 | 下单时间 vs 签收时间 |
| sales_amount | 1 | 6 | +5 | 是否含运费 |
| amount_basis | 1 | 6 | +5 | 支付金额 vs 商品金额 |
| sales_volume | 1 | 5 | +4 | 件数 vs 订单数 vs 金额 |
| aggregation_grain | 2 | 5 | +3 | 按记录 vs 先按订单聚合 |
| customer_grain | 1 | 4 | +3 | customer_id vs customer_unique_id |
| positive_review_definition | 1 | 3 | +2 | ≥4 分 vs =5 分 |
| order_status_scope | 0 | 4 | +4 | 全部订单 vs 仅已签收/有效 |
| null_policy | 0 | 3 | +3 | NULL 品类计入 vs 排除 |

每条 ambiguous 必须保证：`gold_sql` 在 `candidate_sqls` 内，且至少两条候选结果不同。

## 8. Edge 错误码矩阵

Edge 只放**执行错误陷阱**，不放高阶语义陷阱（语义陷阱归 Clear/Ambiguous）。
现有 10 条里 `column_not_found` 占 8 条，错误码过度集中。

| expected_error | 现有 | 目标 | 新增 | 典型触发 |
|---|---|---|---|---|
| column_not_found | 8 | 10 | +2 | 字段名拼写臆造 |
| table_not_allowed | 0 | 4 | +4 | 表名单复数拼写错误（如 `order_item`），本地白名单拦截 |
| syntax_error | 1 | 4 | +3 | MySQL 方言 / 非法语法 |
| undefined_function | 0 | 4 | +4 | MySQL 函数、PostgreSQL 不存在 |
| grouping_error | 0 | 3 | +3 | 非聚合列不在 GROUP BY |
| ambiguous_column | 0 | 2 | +2 | join 后同名列未加别名 |
| cardinality_violation | 1 | 2 | +1 | 子查询多行用于单值比较 |
| type_mismatch | 0 | 1 | +1 | 不兼容类型比较/UNION |

不纳入 Edge 的错误码：`empty_sql` / `multiple_statements` / `not_select` /
`table_not_found` / `permission_denied` / `read_only_violation` / `timeout` /
`connection_error`。这些不是自然语言提问会稳定诱发的模型错误，或依赖运行环境。
其中 `table_not_found` 要求白名单内的表在库中缺失，正常初始化后不可达；表名拼写错
会先被白名单拦截为 `table_not_allowed`，后者已纳入上表。

## 9. 分批补题计划

| 步骤 | 批次 | 数量 | 重点 |
|---|---|---|---|
| 阶段 1.1 Clear | a | 28 | simple 12 / medium 13 / hard 3；补 sellers、translation |
| 阶段 1.1 Clear | b | 28 | simple 12 / medium 12 / hard 4；补 geolocation、reviews |
| 阶段 1.1 Clear | c | 27 | simple 9 / medium 12 / hard 6；补 having、min/max、case_when |
| 阶段 1.1 Clear | d | 27 | simple 9 / medium 11 / hard 7；补多表、subquery、时间口径 |
| 阶段 1.1 Ambiguous | a | 20 | 覆盖 time_* 与 amount_* 槽位 |
| 阶段 1.1 Ambiguous | b | 20 | 覆盖 grain / status / null / review 槽位 |
| 阶段 1.1 Edge | a | 10 | column_not_found、table_not_allowed、syntax_error |
| 阶段 1.1 Edge | b | 10 | undefined_function、grouping_error、ambiguous_column、cardinality/type |

2026-12-08 追加 D 组补充 3 条反连接题（`clear_121` ~ `clear_123`），D 组实际 30 条；
Clear 新增样本 110 → 117，实际并入 207 条（Clear 127）。多出的 4 条来自
`gold.json` 与 `draft.json` 的 id 冲突题（内容不同），已改号 `clear_124`~`127`。
dev / test 已按 seed=42 切分为 140 / 67，test 封存。
同日 `aggregation_grain` 新增 3 条（`ambiguous_036` ~ `038`），按 1:N 重复率选材，
分别覆盖支付金额、商品运费、分期数；两条口径均已实测可执行且结果不同。
`null_policy` 新增 3 条（`ambiguous_048` ~ `050`），覆盖品类 NULL 归 unknown（销量计数、
商品平均重量）与评价文本 NULL 是否按 0 参与平均；Ambiguous 40 条全部填写完成。
2026-12-08 Edge 20 条（`edge_011` ~ `edge_030`）填写完成并全部通过 gold 校验，错误码分布：
`column_not_found` 2 / `table_not_allowed` 4 / `syntax_error` 3 / `undefined_function` 4 /
`grouping_error` 3 / `ambiguous_column` 2 / `cardinality_violation` 1 / `type_mismatch` 1；
Edge 30 条配额已满。

每批完成后立即跑 gold 校验，不合格的样本当场修，不进入下一批。

## 10. 现有缺口与注意事项

1. **地理维度空白**：`geolocation` 0 条，必须补，但注意多对多 join 的写法和结果规模。
2. **卖家与品类翻译覆盖过低**：各 1 条，前两批优先。
3. **算子空白**：`min` / `having` 为 0，`case_when` / `max` 各 1，扩集必须覆盖。
4. **难度偏简单**：hard 仅 6.7%，目标提到约 20%，但只按题目结构定级，不按模型答对率。
5. **错误码集中**：edge 的 `column_not_found` 占 80%，扩集按上表分散。
6. **防泄漏**：切分前不跑模型；现有 30 条固定 dev；test 封存后不得用于 few-shot 或调优。
