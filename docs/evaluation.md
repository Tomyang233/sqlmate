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
| 排除 LLM 错误的参考 EX | `ex / (样本总数 - llm_error 数)`；只作参考，主指标分母仍固定为样本总数 |
| 平均 / P95 延迟 | 单题端到端耗时（当前只计 LLM 调用） |
| 错误分布 | 按结构化错误码统计 |
| 语义失败数 | 执行成功但 EX=false 的样本数，不含执行错误、LLM 错误、gold 错误 |
| 已归因语义失败 | 语义失败中带有具体语义标签（不含 `unknown_semantic`）的数量，与语义失败数的差值即未归因 |
| `ambiguous_intent` 命中数 | 首轮预测命中 ambiguous 样本另一条合法候选的条数；只作观测，不改变 EX |
| 分层 EX（scope） | 按 `global` / `customer` 切片，对比身份注入的行为差异 |
| 预期错误命中率 | edge 样本中实际 `error_code` 等于 `expected_error` 的比例 |

## 语义错误归因

归因只解决一个问题：失败时，是**执行不通**，还是**执行通了但理解错了**。
前者沿用沙箱错误码，后者使用语义标签，两者不重叠。

### 失败分层

| 结果 | 判定 | 标签来源 | 是否计入语义分布 |
|---|---|---|---|
| 正确 | 执行成功且 EX=true | 无 | 否 |
| 执行错误 | 预测 SQL 执行失败 | 沙箱 `error_code`（见「标签字典 · 执行错误码」） | 否 |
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

## 标签字典

本节是标签的接口说明：每个标签的取值、触发条件与典型例子。
枚举的**唯一来源**仍是代码，文档只解释语义；两者冲突时以代码为准。

### 执行错误码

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

### 算子标签

算子标签描述的是 **gold SQL 用到了哪些能力**，用于 `summary.json` 的
`attribution_by_operator` 切片，回答「哪类算子最容易出错」。
标签写在样本的 `operators` / `tables` 字段，一条样本可打多个标签；
加载时由 `sqlmate/evaluation/label_check.py` 用 sqlglot AST 从 `gold_sql` 反推实际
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

## 运行协议

1. 评测前固定 `temperature=0.0`、`seed=42`、`enable_thinking=False`。
2. 所有 SQL（含 gold）必须走沙箱。
3. 每次运行记录：模型名、seed、逐题 SQL、EX、耗时、错误码。
4. `test` 集封存，只在最终版跑一次；few-shot 只从 dev 取。
5. 模型或 embedding 变更必须作为独立 experiment 记录。

## 阶段 2 · M0 基线协议

M0 是后续所有优化（M1 口径与检索、M2 澄清、M3 自修复）的参照组，只回答一个问题：
在零技巧配置下，模型能把 dev 跑成什么样。阶段 1 的 30 条诊断冒烟不算基线——
样本量小，且其错误分布已被用于决定阶段 3 优先级。

### 配置冻结

| 项 | 冻结值 | 记录位置 |
|---|---|---|
| 模型 | `.env` 的 `LLM_MODEL`（当前 `DeepSeek-V4-Flash-0731-W8A8`） | `run.json.model.name` |
| temperature / seed | `0.0` / `42` | `run.json.model` |
| thinking | 关闭（`enable_thinking=false`） | `run.json.model` |
| schema 输入 | 全量 9 表 `render_schema()`，不做检索或列裁剪 | `code.schema_hash` |
| prompt | 现有 `SYSTEM_PROMPT`，不改写 | `code.system_prompt_hash` |
| 生成轮次 | 单轮，`attempts=1` | `items.jsonl.attempts` |
| 身份注入 | 仅 `scope=customer` 注入当前用户 | 逐题 `sample` |
| 数据快照 | `data/manifest.md` 全量快照 | `database.manifest_sha256` |
| 数据集 | `data/eval/gold.json` 中 `split=dev` 的 140 条 | `dataset.sha256` / `dataset.split` |

冻结哈希（2026-12-08）：

- `system_prompt_hash`：`58f0a64e27f8a34b7ca70fa1b708c6e6c5d5195248651f1fc14f7962cb8bad72`
- `schema_hash`：`0550cea35adfb556546951f21eddd24d9a512fcda93b6f7c0e2598de6fef5172`
- `manifest_sha256`：`e12b8595e29b03c96abf39a9dbabbdee09444637a8368b27ecada696f3d2ee25`
- `gold.json` sha256：`6873fa835e7557c60e8d276d8ab89fc901f0c1e16fe07cbca0d637b01c0fbb4a`

任一哈希变化都说明基线配置漂移：必须另起一次运行并改阶段标签，不得覆盖已登记的
M0 产物。允许网关/SDK 传输层瞬时重试（`max_retries`），不允许基于错误的 SQL 修复重试。

### M0 明确不做的事

- 不做 schema 检索或列裁剪，9 表结构全量喂入；
- 不注入业务口径文档（`semantics` 只用于失败分析，不进 prompt）；
- 不接 few-shot；
- 不做澄清、不做多轮；
- 不做自修复，不基于 SQL 错误重试生成；
- 不对预测 SQL 做修复式改写（只做提取与去分号）；
- 不按 category 定制 prompt：Clear / Ambiguous / Edge 共用同一 prompt，Edge 不提示陷阱。

### 样本范围

dev 140 条：Clear 83 / Ambiguous 35 / Edge 22；按范围 global 113 / customer 27。
test 67 条不参与，few-shot 也不得引用。

### 计分口径

1. 主指标 EX = ex / 140，执行通过率 = 执行成功 / 140，分母固定为全部样本。
2. Ambiguous 严格按 `gold_sql` 判 EX：`gold_sql` 只是候选之一，模型选中另一条合法候选
   仍算错。若执行结果与另一候选等价，归因记 `ambiguous_intent`，`summary.json` 中由
   `ambiguous_intent_hits` 单列（不改变 EX）。任选候选 / 澄清后计分从 M2 开始。
3. Edge 的 `expected_error_hit` 只作观测量，不作通过标准；Edge 的 EX 与 Clear 同口径。
4. `llm_error` 计入失败（分母不变），另报 `ex_rate_excluding_llm_errors`
   （`ex / (140 - llm_error)`）作参考。网关连续失败按环境故障处理：
   停止运行、修环境后整轮重跑，不得记为模型失败。
5. `gold_error` 一出现即中止：先修样本再重跑，该次运行作废。
6. 失败分布取首轮 `attempts[0]`，与 `summary.json` 的 `failure_types` / `semantic_errors` /
   `attribution_by_category` / `attribution_by_operator` 保持同源。

### 运行与产物

```bash
uv run python -m sqlmate.evaluation.cli --file data/eval/gold.json --split dev --stage m0

# 中断后续跑：跳过 items.jsonl 已完成的样本，summary 仍按全量记录重算
uv run python -m sqlmate.evaluation.cli --file data/eval/gold.json --split dev --stage m0 \
  --run-dir artifacts/runs/<run_id> --resume
```

续跑必须与 `--run-dir` 同用、不能用 `--no-save`；数据集 sha256 或 stage 与 `run.json`
不一致时拒绝续跑，同一目录非 `--resume` 重跑也会报错，避免重复追加。

运行目录命名为 `{时间}_{stage}_{split}{条数}_{模型}_{数据集短哈希}`，例如
`20261208T193512_m0_dev140_deepseek-v4-flash-0731-w8a8_6873fa`，看目录名即可知道阶段、
样本范围与条数；`artifacts/runs/index.md` 会自动维护每轮 run 的 stage / split / 样本数 /
模型 / EX / 执行率 / 状态，人工核验先看索引再进目录。续跑或失败会覆盖本 run 在原索引中的行；
历史目录保留旧命名，不回溯改名。

`--split` 已在评测入口实现：`dev` 用于阶段基线，`test` 已封存、只在最终版显式传；
未指定 split 时，只要数据集含 test 样本就直接拒绝运行，避免误跑封存集。`--limit` 在
split 过滤后截断，取文件前 N 条、与 split 无关，不能代替 dev 全集；`data/eval/dev.json`
不存在，dev 子集只通过 `--split dev` 过滤。

每次运行的 `run.json` 必须能逐项对上配置冻结表；`summary.json` 至少包含 EX、
执行通过率、`ex_rate_excluding_llm_errors`、p50 / p95 / max 延迟、错误码分布、
失败类型、语义归因分布、`ambiguous_intent_hits`、`by_scope` 与 token 用量。
基线结论登记到 `docs/status.md`，产物保留不覆盖，作为 M1 的 base 组。
`report.md` 由 `scripts/report_run.py <run_dir>` 从上述产物生成（总体 / 分层 / 归因 /
延迟 / token / 失败样例），同一脚本可用于 M1 / M2 各阶段报告的横向对比。
统计口径调整（如新增切片字段）可基于已有 `items.jsonl` 重算，不需要重新调用模型；
涉及 prompt / schema / 数据的改动必须重跑并另标阶段。

### 裁决层测试与变异检查

裁决层指 EX 比较（`compare.py`）、语义归因（`attribution.py`）、汇总口径
（`runner.summarize`）与数据集加载闸门（`dataset.py` / `label_check.py`）。
这些代码决定"评测结果对不对"，测试必须能证明"实现错了会红"，不能只有正向断言。

1. 每个判定分支至少一条负向用例（应判不等 / 应被拒 / 应归到指定标签），断言落到
   `reason` / `error_code` / `label` 等可解释字段，避免恒真、恒假测试。
2. 改裁决层后跑一次变异检查，限定改动文件与对应单测以控制成本：
   ```bash
   uv run testteeth run sqlmate/evaluation/compare.py \
     --pytest-args "tests/unit/test_evaluation_compare.py" --workers 4
   ```
   存活变异体用 `uv run testteeth suggest` 生成补测简报；等价变异体（语义不变）在
   提交说明或 `docs/status.md` 登记，不强行写测试。
3. 真实失败样本固化为回归：M0 的 3 条代表样本在
   `tests/integration/test_eval_regressions.py`，比较器 / 归因行为漂移即报警。
4. 新发现的漏判（假阳性 / 假阴性）先固化为回归样例，再改实现。

## 阶段 3 · M1 实验协议

> 步骤编号以 `docs/plan.md` 阶段 3 为准：`3.0` 实验组与协议、`3.1` 失败分诊、
> `3.2` 业务口径规则、`3.3` 口径冻结、`3.4` 口径注入、`3.5` 运行与验收。

M1 的目标是在 M0 零技巧基线上提升基础 EX。协议于 2026-12-09 冻结：根据 M0 的
失败分布，主路径先做业务口径层；Schema 检索和 few-shot 不与首轮口径实验混合。
实施步骤与编号见 `docs/plan.md` 阶段 3；A0～A3 是实验组。

### 实验组与优先级

| 组别 | 配置 | 是否必需 | 归因比较 |
|---|---|---|---|
| A0 | M0 base：全量 schema，无口径、无检索、无 few-shot | 已完成 | 参照组 |
| A1 | A0 + 统一业务口径 | 必做 | A0 → A1，测口径增益 |
| A2 | A1 + Schema 检索 | 条件触发 | A1 → A2，测检索的增量收益 |
| A3 | 预先选定的 A1 或 A2 + few-shot | 可选 | 选定组 → A3，只测 few-shot 增益 |

- A0 直接复用 `20261208T193512_dev_deepseek-v4-flash-0731-w8a8_6873fa`，不重复运行。
- A1 是口径组主路径。A2 是检索组，默认暂缓；只有 A1 报告中仍有经人工复核、可由检索解决的
  选表 / 选列 / join 路径问题，或全量 schema 的 token / 延迟已成为明确瓶颈时才启动。
- A1.1 是 A1 的口径修订轮：只把“最近 / 最新”默认锚定数据最晚事件并包含锚点的约定写入
  v2，不引入检索、few-shot 或澄清；目的是在 M2 前固定项目默认，避免 M2 把该点当成澄清槽位。
- A2 只回答“检索在业务口径层之上的增量收益”，不据此声称检索相对 M0 的独立收益。
  如需独立收益，必须另开 `A0 + 检索` 决策与实验，不能从现有三组结果推算。
- A3 不是 G3 的必需项。若启用，只允许从 dev 选示例，逐题排除当前样本
  （leave-one-out），固定选择规则并记录每题示例 ID；不得使用 test 或直接注入当前题答案。
- 检索未触发、A3 未启用均不阻塞阶段 3 收尾；此时正式 ablation 只有 A0 / A1 两组，
  不得宣称已完成检索或 few-shot 实验。

### 冻结配置

除下表明确的差异外，模型调用、沙箱执行、身份注入和计分规则完整继承 M0：

| 项 | 冻结值 |
|---|---|
| 模型 | `DeepSeek-V4-Flash-0731-W8A8` |
| temperature / seed / thinking | `0.0` / `42` / 关闭 |
| 数据范围 | `data/eval/gold.json` 的 dev 140；sha256 固定为 `6873fa835e7557c60e8d276d8ab89fc901f0c1e16fe07cbca0d637b01c0fbb4a` |
| 数据快照 | 与 M0 相同，manifest sha256 固定为 `e12b8595e29b03c96abf39a9dbabbdee09444637a8368b27ecada696f3d2ee25` |
| 生成轮次 | 单轮；不澄清、不基于 SQL 错误修复重试 |
| 身份注入 | 仅 `scope=customer` 注入当前用户，规则与 M0 相同 |
| system prompt | 保持 M0 的 `SYSTEM_PROMPT`，不改写；hash 固定为 `58f0a64e27f8a34b7ca70fa1b708c6e6c5d5195248651f1fc14f7962cb8bad72` |
| A0 / A1 schema | 全量 9 表，不做检索或列裁剪；hash 固定为 `0550cea35adfb556546951f21eddd24d9a512fcda93b6f7c0e2598de6fef5172` |
| A1 唯一新增输入 | user prompt 中的统一业务口径段；关闭该段时必须逐字复现 M0 prompt |
| A0～A2 few-shot | 全部禁用 |

任一模型、数据集、manifest 或 M0 共有配置变化，都不得再与上述 A0 直接比较，必须重新冻结
参照组。业务口径内容变化会形成新的 A1 运行，不得覆盖旧产物；A1 / A2 对比时业务口径内容
及其 hash 必须一致。

### 业务口径内容边界

1. 口径素材只来自 dev 样本的 `semantics` 与 M0 失败分析，不读取 test 题目、gold SQL、
   候选 SQL 或备注来编写 prompt。
2. 只沉淀跨题目成立的通用规则，首批范围为订单状态、金额来源、时间字段与窗口、聚合粒度、
   NULL 策略及 1:N join 重复放大风险。
3. Clear / Ambiguous / Edge 共用同一份口径文本，不按 category、样本 ID、客户 ID 或具体
   问题分支注入；不得包含逐题 gold SQL、候选 SQL、用户意图或答案映射。
4. 可以规定跨题目一致的单轮默认口径，但不得把歧义检测、候选分歧或用户选择预先塞进 M1；
   这些能力仍属于 M2。
5. 实现时将口径段与 schema 分离，`run.json` 新增 `business_semantics_hash`；关闭口径注入的
   行为必须有单测保护，避免破坏 M0 可复现性。

### 业务口径 v1（历史冻结，2026-12-09，A1 首轮）

- 唯一来源：`sqlmate/agent/business_semantics.py` 的 `BUSINESS_SEMANTICS`，版本 `v1`。
- 冻结哈希：`business_semantics_hash = f21fcc26eb0fc5d3f9414076609e2202f7351056d84c9e97d03c779c934d5f61`
  （对正文逐字做 sha256，共 1041 字符）。
- 覆盖五组通用规则：订单状态与签收、分类维度与空值、输出列与数值表示、时间口径、
  聚合粒度与连接。相对时间窗口、时间粒度、金额来源与 NULL 归类歧义不写入口径，仍归 M2。
- 泄漏审查：正文不含样本 ID、32 位客户标识、逐题 gold / 候选 SQL、具体品类值或
  `data/eval` 路径；审查固化为 `tests/unit/test_business_semantics.py`，同时锁定哈希，
  正文任意改动都会使测试失败。
- 变更纪律：修改正文即产生新的 `business_semantics_hash`，必须作为新的 A1 运行落盘，
  不得覆盖旧产物；A1 与后续组的口径文本及哈希必须一致。
- 当前状态：已完成可开关注入。`generate.py` 的 `business_semantics` 参数控制 user prompt
  是否追加该段，CLI 对应 `--business-semantics`（默认关闭）；`run.json` 的
  `code.business_semantics_hash` 在开启时记录冻结哈希、关闭时为 `null`，续跑时开关不一致
  会被拒绝。关闭路径已由单测锁定为逐字复现 M0 prompt。
- 说明：v1 把相对时间窗口整体留给 M2；A1 的 `edge_023` 暴露出“绝对区间半开”规则会被
  外推到相对窗口，因此新增 A1.1 / v2 修订，见下节。

### 业务口径 v2（冻结，2026-12-09，A1.1）

- 唯一来源：`sqlmate/agent/business_semantics.py` 的 `BUSINESS_SEMANTICS`，版本 `v2`。
- 冻结哈希：`business_semantics_hash = 30879f8f42169d8ba17cbb82387749ece200efe1d39ed6eb46c969975d2b3d8f`
  （对正文逐字做 sha256，共 1323 字符）。
- 新增约定：相对时间（“最近 / 最新 / 最近一单 / 此前 N 天 / 以数据最晚时间为锚点”）
  且题目没有给出明确截止时点时，默认以数据中最晚的对应事件为锚点，并包含锚点事件；
  不要用 `CURRENT_DATE` 代替数据锚点，也不要自行补一个排除锚点的上界。
- 显式截止优先：题目明确给出截止时点（如“截至 X 零点”）时，以该时点为边界并按绝对区间
  规则处理，不要用数据最晚时间替换题目给定的截止时点。题目只给下界或使用相对窗口时，
  绝对区间的右端点规则不适用；只有题目明确要求排除锚点（如“不含 / 之前 / 早于”）时，
  才使用开区间上界。
- 不变部分：题目同时给出起止日期的绝对区间仍用 `>= start AND < end`；其余 v1 规则不变。
- 范围边界：v2 只固定“锚点来源 + 锚点包含”这一项目默认；窗口起点（自然月 vs 滚动 30 天）、
  时间粒度、金额来源与 NULL 归类等歧义仍归 M2，不得在 v2 中预先做候选分歧或用户选择。
- A1.1 判定：以 A1（v1）为主对照，A0 为参照；A1.1 的 dev EX 不得低于 A1，`edge_023`
  必须修复，且新增 `正确 → 失败` 必须逐条可解释；否则回退 v1，保留 A1.1 产物作为负结果。
- A1.1 结果（2026-12-09）：run `20261209T171704_m1_dev140_..._6873fa`，EX **119/140
  （85.00%）**，较 A1 净增 1（5 修复 / 4 退化），`edge_023` 已修复；4 条退化为
  别名 / 聚合 / join 构造错误，非 v2 时间锚点规则导致。保留 v2，M2 以 A1.1 为基线。
- 变更纪律同 v1：修改正文即产生新 hash，必须作为新的 A1.1 运行落盘，不得覆盖 A1 / A0。
- `run.json` 同时记录 `code.business_semantics_version` 与 `business_semantics_hash`，
  用于区分配置相同的 v1 / v2 运行。

### 运行、计分与产物

1. 正式组必须跑满 dev 140，使用 `--split dev --stage m1`；A1.1 也使用 `stage=m1`，
   通过 `business_semantics_version` / `business_semantics_hash` 与 A1 区分；`diag`、
   小规模冒烟和 `--limit` 结果只用于联通与调试，不进入正式 ablation 结论。
2. 主指标仍为 `EX / 140`；Ambiguous 严格按 `gold_sql` 计 EX，`ambiguous_intent_hits`
   只作观测；Edge 的 `expected_error_hit` 仍不作通过标准。
3. `gold_error` 出现即中止并作废该轮；环境故障与 `llm_error` 的处理沿用 M0，不能通过
   改分母美化主指标。
4. 每个正式组独立落盘并进入 `artifacts/runs/index.md`，不得续写到 A0 或覆盖其他实验组。
   A2 还需记录 embedding 模型 / 维度、top-k、索引版本、逐题召回表列与最终 schema hash。
5. 每组生成标准 `report.md`。横向比较必须包含逐题配对的 `失败 → 正确`、`正确 → 失败`、
   净增数、目标归因标签变化，以及 category / scope / difficulty / table_count 切片、
   延迟和 token 变化；不能只列两个总 EX。
6. 配对置信区间按样本 ID 成对 bootstrap，seed=42、重采样 2000 次，报告 EX 差值的
   95% 置信区间。该区间用于表达不确定性，不设“必须排除 0”的额外硬门槛。
7. 配对报告用
   `uv run python scripts/compare_runs.py <基线 run 目录> <候选 run 目录>` 生成，
   默认写入候选目录；脚本会校验数据集、system prompt、schema、manifest 与模型配置
   一致，再输出逐题转移、归因变化、分层切片、成本延迟与置信区间。

### G3 验收口径

- 主路径 A1（以及已启动的后续正式组）跑满 dev 140，选定最终组的总体 EX 必须高于
  M0 的 `107/140（76.43%）`。
- 至少一类本轮针对的口径失败减少，增益能映射到通用规则及具体 `失败 → 正确` 样本；
  所有 `正确 → 失败` 均逐条登记，存在无法解释的系统性退化则不通过。
- 每个相邻实验组只改变一个变量，所有共有配置及新增 hash 可核验。
- 无 `gold_error`、无 test 运行或内容泄漏、无逐题答案注入。
- “提升”采用上述可归因的工程口径，不把置信区间未排除 0 单独判为失败；最终 test 的
  置信区间与样本量报告仍按 M6 协议执行。

## 样本字段

人工维护的 gold 集统一放在 `data/eval/gold.json`（切分前唯一源），字段规范：

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 全局唯一，格式 `{category}_{序号}` |
| `question` | 是 | 中文问题 |
| `gold_sql` | 是 | 标准答案 SQL，必须可执行 |
| `category` | 是 | `clear` / `ambiguous` / `edge` |
| `difficulty` | 否 | `simple` / `medium` / `hard` |
| `tables` | 是 | gold SQL 实际引用的表（排除 CTE 别名），必须在白名单内，且与 `gold_sql` 精确一致 |
| `operators` | 是 | 算子标签，见「标签字典 · 算子标签」；加载时与 `gold_sql` 反推集合精确一致 |
| `split` | 否 | `dev` / `test`，切分前留空 |
| `scope` | 否 | `global` / `customer`，默认 `global`；`customer` 表示绑定当前登录用户 |
| `customer_unique_id` | `scope=customer` 必填 | 绑定的真实客户标识；gold 与全部候选 SQL 都必须包含该身份谓词 |
| `ambiguity` | ambiguous 必填 | `{slot, user_intent, candidate_sqls}`，候选 SQL ≥ 2 且 `gold_sql` 必须是其中之一 |
| `expected_error` | edge 必填 | 必须是沙箱可返回的错误码 |
| `semantics` | 是 | gold SQL 的隐含口径，见下节；每条样本至少 1 条 |
| `notes` | 否 | 易错点等人工备注，不承担口径定义 |

### 本人数据样本契约（`scope=customer`）

`scope=customer` 的样本用于测试“登录后查看自己的订单/支付/评价”类问题，约定：

1. `customer_unique_id` 必须非空，gold SQL 必须包含该身份谓词；
2. ambiguous 样本的每条候选 SQL 也必须包含该身份谓词，否则不构成合法候选；
3. 身份由系统注入，不允许模型自行选择或猜测用户；
4. `scope=global` 的样本不得设置 `customer_unique_id`。

用户口吻但查询全平台数据的问题（如“我想买 X，哪个卖家卖得最好？”）仍用
`scope=global`，不注入身份；`scope` 描述数据范围，不描述提问者身份。

样本契约与 prompt 级身份注入已接入评测链路：`scope=customer` 时 `runner` 会把
`customer_unique_id` 注入模型 prompt，并约束只查询该用户自己的数据。登录页、会话身份与
demo 账号仍在后续阶段实现；生产环境不能只依赖 prompt，需在 SQL 执行层强制租户过滤（如 RLS）。

demo 客户池已筛选完成，落在 `data/eval/demo_customers.json`，共 10 个账号：

- 筛选条件：订单数 ≥ 2、至少 1 个 delivered、至少 1 个带评价、至少 1 个分期订单；
- 按州、订单数、评分、未签收/取消单分布挑选，覆盖 SP / RJ / PE / MG / PB / SC / PR；
- 字段 `account` 仅作 demo 展示用别名，绑定与评测一律使用 `customer_unique_id`。

扩充后的评测绑定池在 `data/eval/customer_pool.json`，共 50 个账号（含上述 10 个 demo）：

- 候选总体为满足相同条件的 1,919 个客户；
- 10 个 demo 强制保留；其余 40 个按州分层、州内按平均评分分层随机抽取（seed=42），
  并对 canceled / unavailable / open_order / repeat_product / comment 做保底；
- 新增 40 个客户中 2 单 36 个、3 单 2 个、5 单以上 2 个（为补重复购买/不可用场景），
  与合格总体接近；demo 的多单/异常场景不计入分布匹配；
- 每账号带 `tags`，用于把问题绑定到有对应数据的客户（如取消单、未签收、重复购买）。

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
- 定位：保留为快速回归集，不并入正式 207 条

## 阶段 1 样例集（已切分）

- 位置：`data/eval/gold.json`
- 当前规模：207 条（Clear 127 / Ambiguous 50 / Edge 30）
- 校验结果：207/207 通过（可执行、稳定、未截断、歧义候选有分歧）
- 切分：`scripts/split_eval.py`，seed=42 分层切分，dev 140 / test 67；test 已封存

## 命令

```bash
uv run python -m sqlmate.evaluation.cli
uv run python -m sqlmate.evaluation.cli --limit 3
uv run python -m sqlmate.evaluation.cli --file data/eval/dev.json
```

## 后续评测集规划

| 子集 | 总数 | dev | test | 内容 |
|---|---|---|---|---|
| Clear | 127 | 83 | 44 | 无歧义、唯一解 |
| Ambiguous | 50 | 35 | 15 | 歧义槽位 + 多候选 |
| Edge | 30 | 22 | 8 | 预期错误类型 |
| 合计 | 207 | 140 | 67 | |
