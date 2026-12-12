# 标签字典

[返回评测协议](../evaluation.md)

本节是标签的接口说明：每个标签的取值、触发条件与典型例子。
枚举的**唯一来源**仍是代码，文档只解释语义；两者冲突时以代码为准。

## 执行错误码

错误码来自 `sqlmate/execution/sandbox.py` 的 `KNOWN_ERROR_CODES`，
分两层产生：**本地校验**（解析与白名单，不连库）和**数据库执行**（SQLSTATE 映射）。
逐题产物里 `error_code` 只会取下列值。

| 错误码 | 产生层 | 触发条件 | 典型例子 |
|---|---|---|---|
| `empty_sql` | 本地校验 | SQL 为空，或只有空白 / 注释 | `""`、`-- TODO` |
| `multiple_statements` | 本地校验 | 一次提交多条语句 | `SELECT 1; SELECT 2;` |
| `not_select` | 本地校验 | 顶层语句不是 `SELECT` / `UNION` / `INTERSECT` / `EXCEPT` | `DELETE FROM orders`、`CREATE TABLE t (id int)` |
| `table_not_allowed` | 本地校验 | 引用了 9 张白名单之外的表 | `SELECT * FROM pg_user` |
| `syntax_error` | 本地校验 / 数据库 | SQL 无法解析，或数据库返回 `42601` | `SELECT * FORM orders`、`SELECT FROM` |
| `table_not_found` | 数据库 `42P01` | 白名单内的表在库中不存在（正常初始化后不会出现） | 仅在库未初始化完整时可达；表名拼写错（如 `order_item`）会先被白名单拦截为 `table_not_allowed` |
| `column_not_found` | 数据库 `42703` | 列不存在或不在该表上 | `orders.customer_state`（实际在 `customers`）、`lenght` |
| `ambiguous_column` | 数据库 `42702` | 多表 join 后引用同名列且未加表别名 | `SELECT customer_id FROM orders JOIN order_items ON ...` |
| `type_mismatch` | 数据库 `42804` | 表达式或列类型不兼容 | `SELECT order_id UNION SELECT order_purchase_timestamp FROM orders` |
| `undefined_function` | 数据库 `42883` | 使用 PostgreSQL 不存在的函数 | MySQL 风格 `DATE_FORMAT(order_purchase_timestamp, '%Y-%m')` |
| `grouping_error` | 数据库 `42803` | 非聚合列出现在 SELECT 但不在 `GROUP BY` | `SELECT customer_id, COUNT(*) FROM orders GROUP BY customer_state` |
| `permission_denied` | 数据库 `42501` | 只读账号权限不足 | `SELECT pg_read_file('/etc/passwd')` |
| `read_only_violation` | 数据库 `25006` | 只读事务内出现写操作 | 多为兜底；常规写语句会先被 `not_select` 拦截 |
| `timeout` | 数据库 `57014` | 执行超过 `statement_timeout`（默认 5s） | 对大表做无条件笛卡尔 join |
| `invalid_input` | 数据库 `22P02` | 文本无法转换为目标类型 | `WHERE order_id = 'abc'` |
| `invalid_datetime` | 数据库 `22007` / `22008` | 日期时间格式非法或越界 | `WHERE order_purchase_timestamp > '2018-02-30'` |
| `cardinality_violation` | 数据库 `21000` | 单值上下文的子查询返回多行 | `WHERE price = (SELECT price FROM order_items)` |
| `execution_error` | 兜底 | 数据库报错但 SQLSTATE 未映射 | 未预期的 SQLSTATE |
| `connection_error` | 兜底 | 连接失败、DSN 错误或连库超时 | 数据库容器未启动 |

补充约定：

- `truncated` 不是错误码。结果超过行数上限时 `ok=true`、`truncated=true`，
  只截断不报错；gold 校验会把截断判为不通过。
- `table_not_allowed` 与 `table_not_found` 的边界是「是否在白名单内」：
  白名单外的表先被本地拦截，白名单内但库中不存在的表才会走到数据库报错。
- edge 样本的 `expected_error` 只能取覆盖矩阵内的执行错误码（`column_not_found` /
  `table_not_allowed` / `syntax_error` / `undefined_function` / `grouping_error` /
  `ambiguous_column` / `cardinality_violation` / `type_mismatch`），不得取
  `permission_denied` / `timeout` / `empty_sql` 等环境或策略类码；配额见 `coverage.md` §8。

## 算子标签

算子标签描述的是 **gold SQL 用到了哪些能力**，用于 `summary.json` 的
`attribution_by_operator` 切片，回答「哪类算子最容易出错」。
标签写在样本的 `operators` / `tables` 字段，一条样本可打多个标签；
加载时由 `sqlmate/evaluation/dataset/label_check.py` 用 sqlglot AST 从 `gold_sql` 反推实际
表与算子集合，并与标注做**精确集合比较**（不多标、不漏标），不一致即拒绝加载。
`date_trunc` 对 `DATE_TRUNC` / `EXTRACT(<时间单位>)` / `TO_CHAR` 一视同仁（"算"
的口径）；`order_limit` 须 `ORDER BY` 与 `LIMIT` 同时出现；`null_handling` 不含
`NULLS LAST`。

| 标签 | 含义 | 标注依据 | 例子 |
|---|---|---|---|
| `count` | 计数聚合 | 含 `COUNT(...)` | `COUNT(*)`、`COUNT(DISTINCT customer_id)` |
| `sum` | 求和聚合 | 含 `SUM(...)` | `SUM(price)` |
| `avg` | 求平均 | 含 `AVG(...)` | `AVG(payment_value)` |
| `min` | 最小值 | 含 `MIN(...)` | `MIN(order_purchase_timestamp)` |
| `max` | 最大值 | 含 `MAX(...)` | `MAX(order_approved_at)` |
| `group_by` | 分组聚合 | 含 `GROUP BY` | `GROUP BY customer_state` |
| `having` | 分组后过滤 | 含 `HAVING` | `HAVING COUNT(*) > 10` |
| `join` | 多表连接 | 出现两张及以上表并有连接条件 | `orders JOIN order_items USING (order_id)` |
| `time_filter` | 时间条件过滤 | `WHERE` 中对时间列做比较 / 区间 / `EXTRACT` | `WHERE order_purchase_timestamp >= '2017-01-01'` |
| `date_trunc` | 时间粒度化 | 用 `date_trunc`、`EXTRACT` 或 `to_char` 按年月周聚合 | `date_trunc('month', order_purchase_timestamp)` |
| `order_limit` | 排序后取 TopN | 同时出现 `ORDER BY` 与 `LIMIT` | `ORDER BY total DESC LIMIT 10` |
| `distinct` | 去重 | 含 `SELECT DISTINCT` 或 `COUNT(DISTINCT ...)` | `SELECT DISTINCT seller_id` |
| `null_handling` | 显式处理 NULL | 含 `IS NULL` / `COALESCE` / `NULLIF`，或用内外连接决定 NULL 归属 | `COALESCE(product_category_name, 'unknown')` |
| `subquery` | 子查询或 CTE | 出现嵌套 `SELECT` 或 `WITH` | `WHERE order_id IN (SELECT order_id FROM ...)` |
| `case_when` | 条件分支 | 含 `CASE WHEN ... THEN ... END` | `CASE WHEN price > 100 THEN 'high' ELSE 'low' END` |

补充约定：

- 标签描述 gold SQL，不描述预测 SQL；不能用预测 SQL 补标或调整标签。
- `date_trunc` 与 `time_filter` 可以同时出现：前者是粒度化，后者是范围过滤。
- 分层统计只用于定位优化优先级，不得据此改写题目或 gold SQL。

