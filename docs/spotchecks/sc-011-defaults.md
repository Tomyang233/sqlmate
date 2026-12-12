# 3.2.1 默认包含 / 排除规则（草案，2026-12-09）

所属记录：[SC-011 · 分诊与规则目录](sc-011.md) · [返回抽查索引](../spotchecks.md)

**范围**：只处理订单状态的默认取舍、签收语义的字段映射和缺失分类值的去留；金额来源、
真实时间窗口与聚合粒度留给 3.2.3 / 3.2.4 / M2。本批只使用 dev 140 的 `semantics`、首轮失败
与 gold 反查，不读取 test，不改评测集、不写 prompt 代码。

**全量反查**（防止规则制造 `正确 → 失败`）：

- dev 中 gold 使用 `order_status` 的样本共 4 条：`edge_012` 题干明确“状态为 delivered”
  且 gold 过滤状态；其余 3 条只按状态分组或列举状态，没有任何一条在题干未提及时隐式过滤。
- dev 中 gold 使用 `order_delivered_customer_date` 的 10 条样本全部按“签收时间是否为空 /
  时间比较”实现，其中多条题干明确写明“不额外限制订单状态”。
- dev 中按品类分组的样本里，排名类 gold 排除 NULL，完整列举类 gold 保留 NULL 独立分组；
  只有题干明确要求归入 unknown 时才使用 `COALESCE`。

## 规则卡 3.2.1.1 订单状态默认中性

| 项 | 内容 |
|---|---|
| 规则 | 题干未明确要求按订单状态筛选时，不得添加 `order_status` 条件；取消、不可用、处理中等状态只要满足题干其他条件，均计入统计。 |
| 适用范围 | 涉及 `orders` 的销售额、销量、订单数、配送、评价等统计与排名；`scope=customer` 同样适用。 |
| 禁止行为 | 不得以“只统计有效交易”“数据清洗”“排除异常单”为由自行添加 `order_status = 'delivered'` 或 `NOT IN ('canceled','unavailable')`；只有题干点名状态（如“已取消订单”“状态为 delivered”）时才允许过滤。 |
| dev 依据 | 主样本 `clear_009`、`ambiguous_002`、`ambiguous_034`、`edge_007`、`edge_008`、`edge_019`；`ambiguous_006` 为次要重叠。反证 `edge_012` 说明“显式提及才过滤”。全量反查见上。 |
| 预期改善标签 | `wrong_filter`；部分 `wrong_aggregation_grain` 的差异实际由额外状态条件造成。 |

## 规则卡 3.2.1.2 签收语义按时间事实判断

| 项 | 内容 |
|---|---|
| 规则 | “已签收 / 未签收 / 已送达”按 `order_delivered_customer_date` 判断：已签收为 `IS NOT NULL`，未签收为 `IS NULL`；计算配送时长时同时要求签收时间非空。不得把“已签收”映射为 `order_status = 'delivered'`。 |
| 适用范围 | 配送天数、提前 / 逾期、签收率、未签收订单数等以签收为口径的问题。 |
| 禁止行为 | 不得用订单状态代替签收时间；不得在“未签收”上再叠加 `order_status = 'delivered'` 形成矛盾条件；题干未要求时不得顺手补充 `order_purchase_timestamp IS NOT NULL` 等无关过滤。 |
| dev 依据 | `clear_009`（gold 仅要求签收时间非空）、`edge_007`（gold 仅 `IS NULL`；预测叠加 delivered 后条件矛盾）。正例参照 `clear_002`、`clear_050`、`clear_056`、`clear_061`、`clear_084`、`clear_093`、`clear_104`、`clear_106`，均按签收时间字段判定。 |
| 预期改善标签 | `wrong_filter`。 |

## 规则卡 3.2.1.3 缺失分类值：排名排除，完整列举保留

| 项 | 内容 |
|---|---|
| 规则 | 按品类等可空分类维度做“最高 / 前 N”排名时，缺失分类（NULL）不参与排名；按“各品类分别是多少”完整列举时，缺失分类单独成组返回。不得未经题干要求就把 NULL 归入 `unknown`。 |
| 适用范围 | `product_category_name` 及类似可空分类维度；不扩展到金额、时间字段的 NULL 策略。 |
| 禁止行为 | 不得一律 `IS NOT NULL` 排除（会漏掉完整列举中的未知组），也不得一律 `COALESCE(..., 'unknown')` 或无条件下使用 LEFT JOIN 引入未售商品。 |
| dev 依据 | 排名类 `ambiguous_002`、`ambiguous_035` 的 gold 排除 NULL；完整列举类 `edge_015` 的 gold 保留 NULL 独立分组；`clear_030` 仅在题干明确要求时归入 unknown。`ambiguous_048`、`ambiguous_050` 属 M2 的 NULL 口径歧义，本规则不承诺把它们转为 EX。 |
| 预期改善标签 | `wrong_filter`；`wrong_join_path` 中由 LEFT JOIN 引入未知组或未售商品的差异。 |

## 3.2.1 覆盖与预期

| 样本 | 3.2.1 作用 | 预期 | 残余根因 |
|---|---|---|---|
| clear_009 | 3.2.1.1 去掉 delivered，3.2.1.2 保留签收时间非空 | 可转 EX | 无 |
| ambiguous_002 | 3.2.1.1 去掉 delivered，3.2.1.3 排名排除 NULL | 可转 EX | 无 |
| ambiguous_034 | 3.2.1.1 去掉 canceled / unavailable | 可转 EX | 无 |
| edge_007 | 3.2.1.2 去掉 delivered，消除矛盾条件 | 可转 EX | `expected_error_hit` 仍按 Edge 规则单独统计 |
| edge_008 | 3.2.1.1 去掉 canceled | 可转 EX | 无 |
| edge_019 | 3.2.1.1 去掉 delivered | 大概率转 EX | 并列排序需 `seller_id` 兜底，可能残留 |
| ambiguous_006 | 3.2.1.1 只去掉 canceled | 不转 EX | 客户粒度与金额来源仍属 3.2.3 / M2 |

上述“可转 EX”是规则层面的预期，不是已测结果；最终以 A1 实跑与逐题配对为准。

## 候选口径段（草稿，阶段 3.3 再合并）

以下文字拟注入 user prompt 的业务口径段，只含通用规则，不出现样本 ID、表名清单或
逐题答案：

> 1. 未明确要求按订单状态筛选时，不要添加订单状态条件；取消、不可用等状态的订单同样计入。
> 2. “已签收 / 未签收”按签收时间是否为空判断，不要用订单状态代替；计算配送时长时要求签收时间非空。
> 3. 按品类等分类维度排名时，缺失分类不参与排名；要求完整列举各分类时，缺失分类单独成组，不要擅自归为 unknown。
> 4. 只添加问题明确要求的过滤条件，不要以数据清洗为由增加额外条件。

阶段 3.3 冻结时还需：确认第 3 条不与 M2 的 NULL 歧义样本承诺冲突、计算
`business_semantics_hash`、补“关闭口径段逐字复现 M0 prompt”的单测。

**3.2.1 结论**：R1 的 7 条主样本中有 6 条可由 3.2.1 的状态与签收规则覆盖，`ambiguous_006`
只能获得部分修复；签收语义必须独立成卡，否则“未签收 + delivered”会被误当成同义条件。
NULL 策略不存在全局默认值，只能按“排名 / 完整列举”分场景约束，剩余 NULL 口径歧义仍归 M2。

