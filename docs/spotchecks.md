# 随机抽查记录

记录代码走查、随机抽查和临时验证中发现的问题。目标是把一次性发现沉淀成可复用的检查项，避免同类问题重复出现。

## 约定

- 每条记录一个编号：`SC-001`、`SC-002`……
- 状态取值：`待处理` / `已修复` / `不修`（不修需写明原因）
- 修复后补充“复查结论”，保留原始现象，不覆盖历史
- 只记录有代表性的问题，不记录纯风格偏好

## 索引

| 编号 | 日期 | 位置 | 问题 | 状态 |
|---|---|---|---|---|
| SC-001 | 2026-12-05 | `tests/unit/test_eval_artifacts.py:115` | usage 断言只检查 total_tokens，注释掉 output_tokens 仍通过 | 已修复 |
| SC-002 | 2026-12-05 | `sqlmate/evaluation/dataset.py:162,171,176` | 三类样本的互斥字段校验分支只有一条有测试 | 已修复 |
| SC-003 | 2026-12-05 | `sqlmate/evaluation/runner.py:263-271` | evaluate_file 编排层无测试，注释掉 split=split 仍通过 | 已修复 |
| SC-004 | 2026-12-05 | `sqlmate/evaluation/runner.py:93-98` | `_cached_execute` 只覆盖未命中分支，缓存复用无断言 | 已修复 |
| SC-005 | 2026-12-05 | `sqlmate/evaluation/runner.py:424-431` | `summarize` 的失败类型与归因聚合完全未测 | 已修复 |
| SC-006 | 2026-12-05 | `sqlmate/evaluation/attribution.py:240,328` | `NOT IN` 被归一成 `IN`；解析失败的 SQL 被误归为选表错 | 已修复 |
| SC-007 | 2026-12-05 | `sqlmate/evaluation/runner.py:174,345` | 轮次编号与 `attempt_count` 只在单轮 happy path 下验证，LLM 失败分支未测 | 已修复 |
| SC-008 | 2026-12-05 | `sqlmate/evaluation/attribution.py`（`_predicates` / `extract_features` 的 time 扫描 / `_attribute_features`） | `time_predicates` 文本比较把语义等价的时间谓词与无害 `IS NOT NULL` 当差异，`wrong_time_basis` 抢先命中掩盖 `wrong_filter` | 已修复 |
| SC-009 | 2026-12-05 | `sqlmate/evaluation/attribution.py`（`_table_diff_is_root_cause` / `_attribute_features`） | `wrong_table` 只看表集合是否相同且优先级最高，多 join 做过滤 / 多输出列 / 换金额口径被一概标为 `wrong_table`，掩盖真实根因 | 已修复 |
| SC-010 | 2026-12-07 | `data/eval/gold.json` 的 `question` 字段 | 普通用户题干直接出现表名、列名和输出别名，把物理存储结构当作用户已知信息，泄露 schema 并削弱业务语义考察 | 待处理 |
| SC-011 | 2026-12-09 | M0 run 的 33 条 dev 失败 | 自动归因标签不能直接等同于优化阶段，需要逐题业务分诊 | 待处理 |

## SC-001 usage 断言覆盖不足

**位置**：`tests/unit/test_eval_artifacts.py:115`

**现象**

注释掉 `sqlmate/evaluation/artifacts.py` 中 `finish()` 的 `"output_tokens": ...` 行后，`uv run pytest` 仍然通过。

**原因**

测试只断言：

```python
assert meta["usage"]["total_tokens"] == 12
```

`input_tokens` 和 `output_tokens` 没有进入断言，因此这两行被删除或注释不会被发现。

**影响**

`run.json` 的 usage 字段发生回归时测试无法拦截。

**处理**

已修复。改成整体比较：

```python
assert meta["usage"] == {
    "input_tokens": 10,
    "output_tokens": 2,
    "total_tokens": 12,
}
```

并补充 `tokens["items"] == 0` 时 usage 保持 `None` 的用例：`test_run_recorder_keeps_usage_none_without_tokens`。

**复查结论**

2026-12-05：`uv run pytest` 通过（65 passed）。整体断言生效后，任一 usage 字段被删改都会导致测试失败，问题闭环。

**沉淀规则**

结构化产物的测试断言整体字典，不对单个字段做弱断言。

## SC-002 互斥字段校验分支未覆盖

**位置**：`sqlmate/evaluation/dataset.py:162`、`:171`、`:176`

**现象**

`validate_raw_samples` 中三条“互斥字段”负向分支只有 clear/ambiguity 一条有测试：

- clear 不应设置 `expected_error`：未覆盖
- ambiguous 不应设置 `expected_error`：未覆盖
- edge 不应设置 `ambiguity`：未覆盖

**原因**

clear 测试样本都没有设置 `expected_error`；设置 `expected_error` 的用例全是 `category="edge"`。ambiguous 和 edge 的互斥字段也没有构造过冲突数据。

**影响**

这些分支被删除或改错时测试不会失败，样本可能同时带有语义冲突的字段而未被拦截。

**处理**

已补三条测试：`test_clear_rejects_expected_error`、`test_ambiguous_rejects_expected_error`、`test_edge_rejects_ambiguity`。

**复查结论**

2026-12-05：`uv run pytest` 通过（68 passed），三条分支均有断言覆盖。

**沉淀规则**

校验函数新增“互斥字段”规则时，正反两个方向各补一条用例；只测合法样本不算覆盖约束分支。

## SC-003 evaluate_file 编排层未覆盖

**位置**：`sqlmate/evaluation/runner.py:263-271`

**现象**

注释掉 `RunRecorder.create(...)` 中的 `split=split` 后，`uv run pytest` 仍然通过。

**原因**

1. 没有测试真正执行 `evaluate_file`：`test_cli.py` 用 monkeypatch 替换了它，`test_eval_artifacts.py` 直接调用 `RunRecorder`。
2. 当前 `data/eval/` 的样本都没有 `split` 字段，计算结果恒为 `None`，与 `RunRecorder.create` 的默认值相同，真实运行也观察不到差异。

**影响**

`evaluate_file` 中 `stage` / `limit` / `run_dir` / `split` / `on_run_created` 的转发全部没有回归保护；等 dev/test 切分写入样本后，run_id 与 `run.json` 的 split 可能悄悄回退成 `all` / `null`。

**处理**

新增 `tests/unit/test_runner.py`，monkeypatch 模型、沙箱与 `RunRecorder`，覆盖：

- `split` 为 `dev` / `test` 时汇总为 `dev/test` 并传给 `RunRecorder.create`
- `stage` / `limit` / `run_dir` 正确转发
- `on_run_created` / `record_item` / `finish` 被调用
- `save=False` 时不创建 `RunRecorder`

**复查结论**

2026-12-05：`uv run pytest` 通过（70 passed）。注释掉 `split=split` 后 `kwargs["split"]` 会变成 `None`，对应断言失败。

**沉淀规则**

编排函数即使依赖外部服务，也要用 monkeypatch 做一次参数转发测试，不能只测下游组件。

## SC-004 `_cached_execute` 缓存命中分支未覆盖

**位置**：`sqlmate/evaluation/runner.py:93`

**现象**

`_cached_execute` 的测试只验证了缓存未命中时会写入结果，没有断言第二次调用不再执行 SQL。
把 `if sql not in cache` 改成恒真或删掉缓存检查，现有测试仍然通过。

**原因**

缺陷是通过阅读实现发现的：调用方只在 ambiguous 候选比较时使用该函数，单元测试没有直接针对缓存语义写用例。

**影响**

缓存失效会导致候选 SQL 在每道题中重复执行，增加数据库压力与延迟，但不会让结果错误，因此很难从指标上发现。

**处理**

新增 `test_cached_execute_reuses_cached_result`：统计 `execute_sql` 调用次数，断言两次调用只执行一次、返回同一对象、缓存内容正确。

**复查结论**

2026-12-05：`uv run pytest` 通过（95 passed）。删除 `if sql not in cache` 后断言 `calls == ["SELECT 1"]` 会失败。

**沉淀规则**

缓存函数至少覆盖“未命中写入”和“命中复用”两条路径，命中路径要断言下游调用次数。

## SC-005 `summarize` 归因聚合未覆盖

**位置**：`sqlmate/evaluation/runner.py:424-431`

**现象**

失败类型计数、归因标签计数、`semantic_labels` 自增三处逻辑没有直接测试。
现有测试只通过 `evaluate_file` 断言 `summary["total"]`，没有构造带 `failure_type` / `attribution` 的结果。

**原因**

`summarize` 依赖 `EvalItem`，而测试都走端到端流程，样本要么全对、要么只验证总数，聚合分支从未进入。

**影响**

`semantic_failures`、`attributed_semantic_failures`、`unknown_semantic`、`semantic_errors` 任一统计写错，测试都不会失败，诊断冒烟（修复前）错误分布会直接失真。

**处理**

新增 `test_summarize_aggregates_failure_types_and_attribution`，直接构造 5 条 `EvalItem`，覆盖无失败、执行错误、两条同标签语义错误、一条 `unknown_semantic`，并整体断言 6 项汇总字典。

**复查结论**

2026-12-05：`uv run pytest` 通过（95 passed）。删除 `semantic_labels` 自增或把非语义标签计入 `semantic_errors`，对应断言都会失败。

**沉淀规则**

汇总函数直接构造输入对象测试，不依赖端到端流程；统计类输出断言整体字典，避免单字段弱断言。

## SC-006 归因规则的否定与解析失败处理

**位置**：`sqlmate/evaluation/attribution.py:240`、`:328`

**现象**

逐类验证归因规则时发现两处误判：

1. `payment_type NOT IN ('credit_card')` 与 `payment_type IN ('credit_card')` 归一化后得到同一个过滤条件，差异丢失，`wrong_filter` 无法命中；
2. `SELEC bork` 被 sqlglot 解析成非查询节点，返回空表集合，最终被归为 `wrong_table`，而不是 `unknown_semantic`。

**原因**

1. `find_all(exp.In)` 只取内层 `In` 节点，外层 `Not` 没有进入归一化文本；
2. `extract_features` 只校验 `parse_one` 是否返回 `None`，没有校验根节点是否为查询语句。

**影响**

否定条件写错时会被归成其他标签或 `unknown_semantic`，污染错误分布；无法解析的预测 SQL 被错误归因成选表错，掩盖真实问题。

**处理**

- 比较节点若存在 `exp.Not` 祖先，在归一化 key 前加 `not ` 前缀；
- `extract_features` 增加根节点类型校验，非 `Select/Union/Intersect/Except/Subquery` 一律视为解析失败；
- 补 `test_wrong_filter_negation` 与 `test_unparseable_pred_is_unknown`。

**复查结论**

2026-12-05：`uv run pytest` 通过（95 passed）。恢复旧的 `is not None` 判断或去掉 `not ` 前缀，对应新用例都会失败。

**沉淀规则**

SQL 归一化要保留否定、括号等语义修饰；结构特征提取前先校验根节点类型，解析器“能返回对象”不等于“是合法查询”。

## SC-007 首轮轮次与尝试次数未测

**位置**：`sqlmate/evaluation/runner.py:174`、`:345`

**现象**

`_build_attempt` 的轮次参数改为显式传入后，只有执行错误、语义错误等分支间接断言了 `attempts[0]["attempt"] == 1`；
LLM 生成失败分支（`runner.py:174`）完全没有测试，`final.attempt_count` 也没有任何断言。
把 `attempt_count` 改成常量 1，或让生成失败分支不写 attempts，现有测试不会失败。

**原因**

测试只覆盖单轮成功/失败路径，没有构造两条 attempts 的记录，也没有触发 `generate_sql` 抛异常的分支。

**影响**

后续接入自修复后，轮次编号、`attempt_count` 或生成失败记录可能悄悄回退，导致“首轮错误记录”失真，且无法从汇总指标发现。

**处理**

- 执行错误、gold 错误、完全匹配三条分支补充 `attempts[0]["attempt"] == 1` 断言；
- 新增 `test_evaluate_one_records_generation_error_attempt`，校验生成失败也会写入首轮 attempts 与 `attempt_count=1`；
- 新增 `test_to_record_counts_all_attempts`，用两条 attempts 断言 `attempt_count=2` 且轮次为 `[1, 2]`。

**复查结论**

2026-12-05：`uv run pytest` 通过（108 passed）。把 `attempt_count` 改为常量 1 或删除生成失败分支的 attempts，对应用例都会失败。

**沉淀规则**

轮次、尝试次数这类计数字段必须用多轮构造数据测试；异常分支也要断言是否写入首轮记录，不能只测正常返回路径。

## SC-008 时间谓词文本比较误判语义等价谓词

**位置**：`sqlmate/evaluation/attribution.py:225-250`（`_predicates`）、`:430-444`（`_attribute_features` 的 `wrong_time_basis` 分支）

**现象**

诊断冒烟人工校准 9 条失败时发现，`clear_008` 与 `clear_009` 被自动归因为 `wrong_time_basis`，但人工核对后真正导致 EX 失败的是 `wrong_filter`（模型多加了 `order_status` 过滤）：

- `clear_008`：预测用 `EXTRACT(YEAR FROM order_purchase_timestamp) = 2017`，gold 用半开区间 `>= '2017-01-01' AND < '2018-01-01'`。两者对 timestamp **语义完全等价**，但 `time_predicates` 文本集合不同，`wrong_time_basis` 抢先命中；
- `clear_009`：预测多出一个 `order_purchase_timestamp IS NOT NULL`，该列全表近乎非空，对结果无实质影响，但因为列名含 `timestamp` 被算进 `time_predicates`，再次触发 `wrong_time_basis`。

**原因**

`_predicates` 把每个时间相关比较节点归一化成文本后放进 `frozenset`，`_attribute_features` 直接比较 `gold.time_predicates != pred.time_predicates`。文本集合比较无法识别：

1. 语义等价但写法不同的谓词（`EXTRACT(YEAR)=X` ↔ 半开区间、`BETWEEN` ↔ 双边比较）；
2. 对结果无害的谓词（非空列上的 `IS NOT NULL`、对全表恒真的条件）。

而 `wrong_time_basis` 在优先级中高于 `wrong_filter`（见 `LABELS`），于是时间谓词的文本差异抢先命中，把真正的 `order_status` 过滤差异掩盖掉。

**影响**

自动分布会**高估 `wrong_time_basis`、低估 `wrong_filter`**。修复前 run 上这一偏差达到 2 条（3→1 / 2→5 中的 2 条），足以改变阶段 3 的优化优先级判断。在修复前，不能直接拿自动 `semantic_errors` 分布决策。

**处理**

已修复（2026-12-05，修复后 run 验证通过，修复前 run 保留为 before 基线）。实施内容：

1. **时间谓词语义归一化**（新增 `_canonicalize_time_predicates`）：将 `EXTRACT(YEAR FROM col) = YYYY` 与 `col >= 'YYYY-01-01' AND col < '(YYYY+1)-01-01'` 统一归一成 `year:col:YYYY`，归一化后相等即视为无时间谓词差异；
2. **`IS NULL` / `IS NOT NULL` 归入 `filters`**：`_predicates` 中 `exp.Is` 节点不再进入 `time_predicates`；`extract_features` 的全局 `time_columns` 扫描排除 `exp.Is` 祖先下的列，避免非空列上的无害谓词被当成时间口径差异；
3. 以上使得 `clear_008` / `clear_009` 不再命中 `wrong_time_basis`，下探命中真正的 `wrong_filter`。

**验证**

- 单测：新增 3 个最小测试（`test_extract_year_equals_half_open_range_not_time_basis` / `test_different_year_is_still_time_basis` / `test_is_not_null_on_time_column_is_filter_not_time`）+ 9 条修复前 run 真实 SQL 回归；全量 127 passed，无回归。
- 端到端修复后 run（`20261205T181900_...`）：`wrong_time_basis` 从修复前的 3 降至 1（仅剩 `ambiguous_001` 的真实口径差异），`wrong_filter` 从 2 升至 5，与人工校准完全一致；`unknown_semantic` 仍为 0，EX 与分层结果未变（证明仅归因变化、模型输出可复现）。

**复查结论**：修复达成预期，时间谓词的文本差异不再污染高优先级标签，`wrong_filter` 这一真实最大根因浮现。无遗留问题。

**沉淀规则**

归因规则做结构差异比较时，不能停留在文本集合层面；对时间这类有多种等价写法的谓词，必须做语义归一化，并过滤对结果无害的谓词，否则高优先级标签会系统性污染错误分布。

## SC-009 `wrong_table` 标签过粗，掩盖过滤 / 形状 / 金额口径根因

**位置**：`sqlmate/evaluation/attribution.py:27`（`LABELS` 优先级）、`:405-412`（`_attribute_features` 的 `wrong_table` 分支）

**现象**

修复前自动分布把 3 条失败标为 `wrong_table`（`ambiguous_002` / `ambiguous_005` / `ambiguous_006`），但人工核对发现模型**没有选错表**，表集合不同只是表象：

| id | 自动 | 人工根因 | 真实差异 |
|---|---|---|---|
| ambiguous_002 | wrong_table | wrong_filter | 多 join `orders` 仅为加 `order_status NOT IN (...)`，金额与表均正确 |
| ambiguous_005 | wrong_table | wrong_result_shape | 卖家与销量算对，仅多输出 `seller_city` / `seller_state` 两列致列数不等（gold=2, pred=4） |
| ambiguous_006 | wrong_table | wrong_column（金额口径） | 金额来源错：`order_payments.payment_value` vs `order_items.price + freight_value` |

**原因**

`_attribute_features` 的第一个判定就是 `if gold.tables != pred.tables: return wrong_table`，且 `wrong_table` 在 `LABELS` 中优先级仅次于 `ambiguous_intent`。只要预测比 gold 多（或少）一张表，无论多出来的表是用来做过滤、补列还是换金额来源，都会被一刀切标为 `wrong_table`，后续 `wrong_filter` / `wrong_result_shape` / `wrong_column` 分支根本不会执行。

**影响**

1. 自动分布**高估 `wrong_table`**（修复前 run 上 3→0），会误导阶段 3 以为要优先做 Schema 检索，但实际模型的表选择能力很强；
2. 真正的根因（filter / shape / 金额口径）被掩盖，错误分布对优化优先级的指导意义下降；
3. `ambiguous_005` 这种"算对数但多输出两列"的样本是自修复阶段最容易修的（删两列即可），被标成 `wrong_table` 后会误判为"选表错，难修"。

**处理**

已修复（2026-12-05，修复后 run 验证通过，修复前 run 保留为 before 基线）。实施内容：

1. **新增 `_table_diff_is_root_cause(gold, pred)`**：重新定义 `wrong_table` 命中条件——预测缺少 gold 必需的表（结果必然错）→ 根因；预测多表为 gold 超集 → 非根因（降级）；替换表场景下若存在 `aggregate_args` / `projection_columns` 差异 → 非根因（降级），否则才是根因。
2. **新增 `_effective_join` + `_join_involves`**：表差异判定为非根因时，过滤掉涉及 `gold_only | pred_only` 表的伴随 join 特征，避免换表带来的 join 差异抢先命中 `wrong_join_path`。
3. **重构 `_attribute_features`**：表是根因 → `wrong_table`；表非根因 → 先按 `time → agg → filter → column → shape` 判定非 join 差异（抽出 `_attribute_non_join`），命中即返回，再检查有效 join，否则 `unknown_semantic`；表相同 → 先检查 join 再判定非 join 差异。
4. **暂缓新增标签**：原修复方向第 3 条（`wrong_amount_basis` / `wrong_null_policy`）本次不落地。`ambiguous_006` 的金额口径错与 `edge_002` 的 NULL 归属暂由现有标签承载（见下方局限），避免在 30 条样本上过拟合标签体系。

**验证**

- 单测：新增 3 个最小测试（`test_superset_table_downgrades_to_filter` / `test_replaced_table_with_agg_diff_not_wrong_table` / `test_full_replace_without_specific_diff_is_wrong_table`）+ 9 条修复前 run 真实 SQL 回归；全量 127 passed，既有 111 测试无回归。
- 端到端修复后 run（`20261205T181900_...`）：`wrong_table` 从修复前的 3 降至 0，与人工校准完全一致；`unknown_semantic` 仍为 0，EX 与分层结果未变。
- 9 条失败中 7 条与人工校准完全一致，消除了"误导做 Schema 检索"的风险。

**已知局限**

- `ambiguous_005`（多输出 2 列，人工 `wrong_result_shape`）与 `ambiguous_006`（金额口径错，人工 `wrong_column`）在修复后 run 落到 `wrong_aggregation_grain`：这两条静态可见 `GROUP BY` 差异，规则按优先级归到聚合粒度；人工根因（结果形状 / 金额口径）需要业务语义理解才能精确区分。当前静态规则接受此状态，测试中断言为 `wrong_aggregation_grain` 并注释说明；待阶段 3 引入业务口径层后可精化。

**复查结论**：核心目标达成——`wrong_table` 不再因最粗的表集合特征抢先命中，`wrong_filter` 等真实根因得以浮现，阶段 3 的优化优先级判断不再被误导。标签语义已同步到 `docs/evaluation.md`。

**沉淀规则**

"表集合不同"是结构表象，不等于"选错表"。归因规则不能把优先级最高的标签建立在最粗的结构特征上；多 join 一张表做过滤 / 补列 / 换口径时，应继续判定实际导致结果差异的根因，否则错误分布会系统性误导优化方向。

## SC-010 题干把物理表名 / 列名当作用户已知信息

**位置**：`data/eval/gold.json` 的 `question` 字段，代表性样本为 `clear_039`、`clear_042`、`clear_050`。

**现象**

部分 Clear 题干直接使用物理存储结构或 SQL 输出别名：

- `clear_039`：`统计orders表中的订单总数……返回order_count`；
- `clear_042`：`使用order_items.price……返回avg_item_price`；
- `clear_050`：`实际签收时间order_delivered_customer_date非空……不对order_status字段增加筛选`。

普通业务用户只知道“订单”“商品金额”“实际签收时间”等业务概念，不知道数据拆成哪些表、字段如何命名，也不会要求返回某个 SQL 别名。`clear_086` 中的 `delivered` 是存储枚举值而非列名，但也属于同类问题：题干直接暴露了用户通常不可见的物理表示。

**原因**

早期样本为了保证 Clear 的唯一解，把本应记录在 `semantics` 或 gold SQL 中的物理映射直接写进了 `question`。这种做法虽然能降低歧义，却把“自然语言理解 + schema linking”退化成了带有答案提示的 SQL 翻译。

**影响**

1. 题干不符合真实用户视角，演示时容易暴露“为数据库出题”而非“为用户解题”；
2. 表名、列名直接泄露选表和选列信息，可能高估模型在真实场景下的 EX；
3. 用物理字段消除歧义，掩盖了金额、时间、粒度、状态和空值等业务口径是否表达清楚的问题；
4. 输出别名是评测实现细节，不应成为用户问题的一部分。

**改写示例**

改写只移除物理实现提示，保留原有业务口径：

- `clear_039`
  - 原叙述：`统计orders表中的订单总数，不限制时间或订单状态。返回order_count。`
  - 建议叙述：`全部订单共有多少笔？不限制下单时间或订单状态。`
- `clear_042`
  - 原叙述：`计算全部商品明细的平均单行商品金额，使用order_items.price……返回avg_item_price。`
  - 建议叙述：`全部商品明细的平均单行商品金额是多少？金额不含运费，每条商品明细等权参与平均，不按订单先汇总，忽略金额缺失的明细，不四舍五入。`
- `clear_050`
  - 原叙述：`统计实际签收时间order_delivered_customer_date非空的订单数……不对order_status字段增加筛选。`
  - 建议叙述：`有多少笔订单已经实际签收？这里只以是否存在实际签收时间为准，不额外筛选订单状态。`

**处理**

2026-12-07 补充问题定义、改写示例和检查规则。当前仅沉淀走查结论，尚未批量修改对应题干（现位于 `gold.json`），因此状态记为 `待处理`；后续改题后必须重新执行字段校验、gold 稳定性校验和 Clear 唯一解复核。

**沉淀规则**

1. 普通 Clear / Ambiguous 的 `question` 只使用业务语言，不出现表名、列名、点分字段、SQL 别名或 SQL 片段；技术用户排错场景除外，但必须在样本备注中说明这是题目的考察目标。
2. 物理表列映射写入 `gold_sql`，隐含业务口径写入 `semantics`，易错点写入 `notes`，不能靠题干暴露 schema 来替代这些字段。
3. Clear 的唯一解应通过明确的时间范围、金额口径、统计粒度、订单状态和空值策略保证，而不是通过指定 `orders`、`order_items.price` 等实现细节保证。
4. 入库前单独走查 `question`：普通用户在不查看数据库的前提下，应能完整理解问题；若删掉表名或列名后口径不完整，应补业务定义，而不是保留 schema 提示。

## SC-011 M0 自动归因不能直接作为优化阶段分工

**位置**：`artifacts/runs/20261208T193512_dev_deepseek-v4-flash-0731-w8a8_6873fa/failures.md`

**状态**：待处理（阶段 3.1 失败分诊、3.2.1～3.2.4 规则草案与 3.3 文本冻结已完成；自动归因规则不在本次修改范围内）

**现象**

M0 的 33 条失败已有确定性归因，但结构标签不总是业务根因。例如 `wrong_time_basis`
包含日期输出类型、额外列和数值舍入，`wrong_join_path` 包含同义 join 写法与时间粒度歧义，
`wrong_aggregation_grain` 包含默认状态过滤与额外输出列。若直接按标签分配优化工作，会把
A1、M2、M3 和 Schema 的职责混在一起。

### 分诊口径

- 只使用 M0 dev 140 的首轮失败记录，核对题干、`gold_semantics`、预测 SQL 与 gold SQL；
  不读取或使用 test，不修改冻结评测集。
- 每条样本只指定一个主负责阶段：A1 通用口径 / M2 澄清 / M3 执行修复 / Schema /
  暂不确定；次要在备注中说明，不重复计数。
- `ambiguous_intent` 默认归 M2，不为了 M1 短期 EX 把用户意图改成全局 prompt 规则。
- A1 候选表示“存在可提炼的通用规则”，不表示该样本一定能在 A1 转为 EX。
- 本次不修改 `attribution.py`；标签偏差不回写 M0 历史产物，后续若改规则需先补对应回归样例。

### 分诊总览

| 主负责阶段 | 数量 | 说明 |
|---|---:|---|
| A1 通用口径候选 | 15 | 默认状态过滤、订单粒度、半连接去重、结果形状 |
| 阶段 4（M2）澄清 | 14 | 时间窗口 / 粒度、金额来源、聚合粒度、NULL 策略 |
| 阶段 5（M3）执行修复 | 3 | 列归属与 SQL 别名作用域 |
| Schema | 0 | 没有独立的选表 / 检索主根因 |
| 暂不确定 | 1 | `edge_002` 同时存在指标口径、NULL 策略与 Edge 归属问题 |
| 合计 | 33 | 每条仅计入一个主阶段 |

### A1 候选台账（15 条）

| id | 自动标签 | 人工核对的核心差异 | 候选规则 |
|---|---|---|---|
| clear_009 | wrong_filter | “已签收”额外加上 `order_status='delivered'`，gold 只要求签收时间非空 | R1 默认状态过滤 |
| ambiguous_002 | wrong_filter | 销售额计算额外限定 delivered；品类 NULL 处理也不同 | R1 默认状态过滤 |
| ambiguous_006 | wrong_aggregation_grain | 预测按 customer_id 汇总而非 order_id，另含运费、排除取消单；金额来源本身仍是歧义 | R1 + R2；金额来源留 M2 |
| ambiguous_034 | wrong_aggregation_grain | 商品销量口径基本一致，主要差异是额外排除 canceled / unavailable | R1 默认状态过滤 |
| edge_007 | wrong_filter | “尚未签收”同时使用 delivered 与签收时间 IS NULL，引入矛盾状态条件 | R1 默认状态过滤 |
| edge_008 | wrong_filter | 月度销售额额外排除 canceled | R1 默认状态过滤 |
| edge_019 | wrong_aggregation_grain | 卖家金额和订单去重方式基本一致，主要差异是额外限定 delivered | R1 默认状态过滤 |
| ambiguous_044 | wrong_join_path | 评价直接 join 商品明细，同一订单多条卖家明细会重复计算评价 | R3 半连接去重 |
| edge_029 | wrong_join_path | 支付直接 join 评价，同一订单多条 5 分评价会重复放大支付金额 | R3 半连接去重 |
| ambiguous_005 | wrong_aggregation_grain | 卖家与销量计算基本一致，额外输出城市和州导致列数不同 | R4 结果形状 |
| clear_091 | wrong_join_path | join 实质相同；预测把占比乘 100 并四舍五入，gold 返回未舍入小数比例 | R4 结果形状 |
| clear_101 | wrong_time_basis | 时间过滤语义等价；主要差异是首次 / 最后下单输出 timestamp 而非 date | R4 结果形状 |
| clear_103 | wrong_time_basis | 时间过滤语义等价；预测拆成 year + quarter + count 三列，gold 用季度首日 + count 两列 | R4 结果形状 |
| clear_105 | wrong_time_basis | 时间窗口与等待时长计算一致；预测额外 ROUND 到两位，并把月份格式化为文本 | R4 结果形状 |
| clear_119 | wrong_time_basis | 时间过滤与支付汇总语义基本一致；主要差异是月份输出为文本而非原生时间桶 | R4 结果形状 |

### 阶段 4（M2）澄清台账（14 条）

| id | 自动标签 | 需要澄清的口径 |
|---|---|---|
| ambiguous_001 | wrong_time_basis | “最近一个月”的时间锚点与自然月 / 滚动窗口 |
| ambiguous_011 | ambiguous_intent | 指定时点向前 30 天还是 31 天（`time_range`） |
| ambiguous_012 | ambiguous_intent | 指定时点向前 30 天还是按日历月边界（`time_range`） |
| ambiguous_013 | ambiguous_intent | 指定时点向前 30 天还是按日历月边界（`time_range`） |
| ambiguous_014 | ambiguous_intent | 指定时点向前 30 天还是按日历月边界（`time_range`） |
| ambiguous_017 | wrong_join_path | “各个时间段”指自然月还是自定义年度区间；join 差异只是别名表象 |
| ambiguous_023 | ambiguous_intent | 累计金额是否含运费（`sales_amount`） |
| ambiguous_024 | ambiguous_intent | 月度订单金额是否含运费（`sales_amount`） |
| ambiguous_025 | ambiguous_intent | 平均每笔订单金额是否含运费（`sales_amount`） |
| ambiguous_027 | ambiguous_intent | 交易金额取商品金额还是支付金额（`amount_basis`） |
| ambiguous_031 | ambiguous_intent | 每笔交易金额取商品金额还是支付金额（`amount_basis`） |
| ambiguous_038 | ambiguous_intent | 平均分期数按支付行平均还是先按订单平均（`aggregation_grain`） |
| ambiguous_048 | wrong_join_path | 品类 NULL 是排除还是归 unknown；LEFT JOIN 还引入未售商品 |
| ambiguous_050 | wrong_aggregation_grain | 品类 NULL 是排除还是归 unknown（`null_policy`） |

### 阶段 5（M3）执行修复台账（3 条）

| id | 错误码 | 修复方向 | 备注 |
|---|---|---|---|
| clear_029 | column_not_found | 英文品类字段应归属于翻译表别名，而非 products | 无独立 Schema 检索需求 |
| clear_097 | column_not_found | CTE 固化工作日分类，避免在 CASE / ORDER BY 中引用别名作用域外名称 | 分类与时间语义本身一致 |
| clear_106 | column_not_found | CTE 固化送达分类，避免别名作用域错误 | 另有多加 delivered 的次要风险；M3 修复后仍需按 R1 复核 |

### 暂不确定（1 条）

| id | 自动标签 | 待复核原因 |
|---|---|---|
| edge_002 | wrong_table | 预测统计商品目录并归 NULL 为 unknown，gold 统计已售订单行并排除 NULL；同时涉及“商品件数”指标口径、NULL 策略和 Edge 不应承载语义陷阱的边界。阶段 3（M1）冻结集上不改题，不把它当作 Schema 检索证据 |

### A1 候选规则目录与后续分组

| 规则 | 覆盖 | 下一批工作 |
|---|---:|---|
| R1 默认状态过滤：题干未要求时不得自行增加订单状态条件 | 7 条主样本 | 3.2.1，优先整理；明确“已签收 / 未签收”等时间非空条件与状态条件的边界 |
| R2 订单聚合粒度：平均每笔订单须先按 order_id 汇总，再对订单等权聚合 | 1 条主样本 | 3.2.3；`ambiguous_006` 的金额来源仍留 M2，不设全局金额默认值 |
| R3 半连接去重：按相关订单过滤评价 / 支付时使用 EXISTS / IN，避免 1:N 放大 | 2 条主样本 | 3.2.3，与行粒度规则一起整理 |
| R4 结果形状：不自行增加列、舍入或改时间输出类型；占比和时间的表示需统一 | 6 条主样本 | **新增 3.2.2**，在 3.2.1 后优先整理 |

补充结论：

1. A1 的 15 条存在规则重叠，不能按规则覆盖数直接预测 EX 增量；`ambiguous_006` 还可能只获得部分修复。
2. 金额来源的 5 条 `ambiguous_intent` 归 M2，不能总结成“所有交易金额都用 price”或“都用 payment_value”。
3. 真正的相对时间窗口与时间粒度失败均归 M2；3.2.4 只整理通用时间字段定义，不为
   `ambiguous_001`、`ambiguous_011`～`014`、`ambiguous_017` 预设 A1 收益。
4. 阶段 3.1 没发现独立 Schema 主根因，不支持提前启动 A2（检索组）；是否在 A1 后启动检索仍按冻结协议复核。
5. 建议执行顺序调整为 **3.2.1 → 3.2.2 → 3.2.3 → 3.2.4 → 3.3**，优先处理覆盖最大且证据最直接的状态过滤与结果形状。

### 3.2.1 默认包含 / 排除规则（草案，2026-12-09）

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

#### 规则卡 3.2.1.1 订单状态默认中性

| 项 | 内容 |
|---|---|
| 规则 | 题干未明确要求按订单状态筛选时，不得添加 `order_status` 条件；取消、不可用、处理中等状态只要满足题干其他条件，均计入统计。 |
| 适用范围 | 涉及 `orders` 的销售额、销量、订单数、配送、评价等统计与排名；`scope=customer` 同样适用。 |
| 禁止行为 | 不得以“只统计有效交易”“数据清洗”“排除异常单”为由自行添加 `order_status = 'delivered'` 或 `NOT IN ('canceled','unavailable')`；只有题干点名状态（如“已取消订单”“状态为 delivered”）时才允许过滤。 |
| dev 依据 | 主样本 `clear_009`、`ambiguous_002`、`ambiguous_034`、`edge_007`、`edge_008`、`edge_019`；`ambiguous_006` 为次要重叠。反证 `edge_012` 说明“显式提及才过滤”。全量反查见上。 |
| 预期改善标签 | `wrong_filter`；部分 `wrong_aggregation_grain` 的差异实际由额外状态条件造成。 |

#### 规则卡 3.2.1.2 签收语义按时间事实判断

| 项 | 内容 |
|---|---|
| 规则 | “已签收 / 未签收 / 已送达”按 `order_delivered_customer_date` 判断：已签收为 `IS NOT NULL`，未签收为 `IS NULL`；计算配送时长时同时要求签收时间非空。不得把“已签收”映射为 `order_status = 'delivered'`。 |
| 适用范围 | 配送天数、提前 / 逾期、签收率、未签收订单数等以签收为口径的问题。 |
| 禁止行为 | 不得用订单状态代替签收时间；不得在“未签收”上再叠加 `order_status = 'delivered'` 形成矛盾条件；题干未要求时不得顺手补充 `order_purchase_timestamp IS NOT NULL` 等无关过滤。 |
| dev 依据 | `clear_009`（gold 仅要求签收时间非空）、`edge_007`（gold 仅 `IS NULL`；预测叠加 delivered 后条件矛盾）。正例参照 `clear_002`、`clear_050`、`clear_056`、`clear_061`、`clear_084`、`clear_093`、`clear_104`、`clear_106`，均按签收时间字段判定。 |
| 预期改善标签 | `wrong_filter`。 |

#### 规则卡 3.2.1.3 缺失分类值：排名排除，完整列举保留

| 项 | 内容 |
|---|---|
| 规则 | 按品类等可空分类维度做“最高 / 前 N”排名时，缺失分类（NULL）不参与排名；按“各品类分别是多少”完整列举时，缺失分类单独成组返回。不得未经题干要求就把 NULL 归入 `unknown`。 |
| 适用范围 | `product_category_name` 及类似可空分类维度；不扩展到金额、时间字段的 NULL 策略。 |
| 禁止行为 | 不得一律 `IS NOT NULL` 排除（会漏掉完整列举中的未知组），也不得一律 `COALESCE(..., 'unknown')` 或无条件下使用 LEFT JOIN 引入未售商品。 |
| dev 依据 | 排名类 `ambiguous_002`、`ambiguous_035` 的 gold 排除 NULL；完整列举类 `edge_015` 的 gold 保留 NULL 独立分组；`clear_030` 仅在题干明确要求时归入 unknown。`ambiguous_048`、`ambiguous_050` 属 M2 的 NULL 口径歧义，本规则不承诺把它们转为 EX。 |
| 预期改善标签 | `wrong_filter`；`wrong_join_path` 中由 LEFT JOIN 引入未知组或未售商品的差异。 |

#### 3.2.1 覆盖与预期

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

#### 候选口径段（草稿，阶段 3.3 再合并）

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

### 3.2.2 结果形状规则（草案，2026-12-09）

**范围**：只处理输出列集合、时间桶表示与数值表示；不改变筛选、金额来源、聚合粒度等
3.2.1 / 3.2.3 / M2 的职责。本批只使用 dev 140 的 gold、`semantics` 与 M0 首轮失败。

**全量反查**（防止规则制造 `正确 → 失败`）：

- dev gold 中没有任何 `ROUND(...)` 或乘 100 的写法；唯一的 `TO_CHAR` 是 `edge_021`，
  题干明确要求“格式化成 YYYY-MM”。
- M0 预测中使用 `ROUND` / 乘 100 的样本全部失败（`clear_091`、`clear_105`）；唯一的
  `TO_CHAR` 通过样本是 `edge_021`，与题干显式要求一致。
- 按月 / 季度分组的 gold 统一使用 `DATE_TRUNC` 单列；按年分组使用
  `EXTRACT(YEAR ...)::integer` 单列。题干明确说“该月第一天的日期”时再 `::date`
  （`clear_052`、`clear_055`、`clear_061`），只说“月份”时保留时间戳桶（`clear_098`、
  `clear_105`、`clear_119`）；题干说“日期”时用 `::date`（`clear_099`、`clear_101`），
  说“时间 / 时刻”时保留时间戳（`clear_098`）。

#### 规则卡 3.2.2.1 只返回题目要求的列

| 项 | 内容 |
|---|---|
| 规则 | `SELECT` 列表只包含题干点名的维度与指标；问“是谁 / 哪个”时返回标识列和指标列，不附带城市、州、属性等辅助列。 |
| 适用范围 | 所有查询，尤其是 join 后容易顺手带出属性列的场景。 |
| 禁止行为 | 不得为了“信息更全”增加题干未要求的列；不得把本应作为一个时间维度的结果拆成多个辅助列。 |
| dev 依据 | `ambiguous_005`（gold 2 列：卖家 ID + 销量；预测 4 列，额外带出城市和州）。`clear_103` 的拆列问题同时由 3.2.2.2 覆盖。 |
| 预期改善标签 | `wrong_join_path`、`wrong_aggregation_grain` 中由列数差异造成的失败。 |

#### 规则卡 3.2.2.2 时间桶与日期类型

| 项 | 内容 |
|---|---|
| 规则 | 按月 / 季度分组时，用 `DATE_TRUNC` 生成单个时间桶列；按年分组时用 `EXTRACT(YEAR ...)::integer` 单列；按天或题干明确说“日期 / 该月第一天”时输出 `::date`；题干说“时间 / 时刻”时保留时间戳。 |
| 适用范围 | 所有按时间分组或输出时间字段的查询。 |
| 禁止行为 | 不得用 `TO_CHAR` 把月份转成 `YYYY-MM` 文本；不得把季度拆成“年 + 季”两个整数列；不得在题干说“日期”时输出时间戳，或说“时间”时截成日期；时间桶只输出一列。 |
| dev 依据 | `clear_101`（“下单日期”输出 timestamp）、`clear_103`（年 + 季两列代替季度桶）、`clear_105`（月份转文本）、`clear_119`（月份转文本）。正例：`clear_008`、`edge_008`、`clear_033`、`clear_052`、`clear_055`、`clear_061`、`clear_066`、`clear_098`、`clear_099`、`clear_103`、`clear_105`、`clear_119`、`ambiguous_024`、`ambiguous_046`、`edge_020`；唯一显式格式化例外为 `edge_021`。 |
| 预期改善标签 | `wrong_time_basis`。 |

#### 规则卡 3.2.2.3 占比与舍入

| 项 | 内容 |
|---|---|
| 规则 | “占比 / 比例”默认返回 0～1 的小数（`AVG(CASE ... THEN 1.0 ELSE 0.0 END)` 或分子除以分母）；题干未明确要求时不 `ROUND`，保留原始精度；只有题干写明“百分比”时才乘 100，写明“保留 N 位 / 四舍五入”时才舍入。 |
| 适用范围 | 占比、比例、平均值及所有浮点结果。 |
| 禁止行为 | 不得默认把占比写成 0～100 的百分数；不得主动 `ROUND(..., 2)` 或其他精度截断；不得用文本拼接隐藏原始数值。 |
| dev 依据 | `clear_091`（gold 返回未乘 100、未舍入的比例；预测乘 100 并 `ROUND` 两位）、`clear_105`（gold 返回原始 `AVG`；预测 `ROUND` 两位）。全量反查：dev gold 无 `ROUND` / 乘 100，`clear_061` 明确“比例为 0 到 1 之间的小数且不四舍五入”，`clear_042`、`clear_046` 明确“不四舍五入”。 |
| 预期改善标签 | `wrong_time_basis`、`wrong_join_path` 中由数值表示造成的失败。 |

#### 3.2.2 覆盖与预期

| 样本 | 3.2.2 作用 | 预期 | 残余根因 |
|---|---|---|---|
| ambiguous_005 | 3.2.2.1 去掉城市 / 州两列 | 可转 EX | 无 |
| clear_091 | 3.2.2.3 去掉乘 100 与 `ROUND` | 可转 EX | 无 |
| clear_101 | 3.2.2.2 首次 / 最后下单改为 `::date` | 可转 EX | 无 |
| clear_103 | 3.2.2.1 / 3.2.2.2 改为单列季度桶 | 可转 EX | 无 |
| clear_105 | 3.2.2.2 月份改回时间桶，3.2.2.3 去掉 `ROUND` | 可转 EX | 无 |
| clear_119 | 3.2.2.2 月份改回时间桶 | 可转 EX | 无 |

上述“可转 EX”是规则层面的预期，不是已测结果；最终以 A1 实跑与逐题配对为准。

#### 候选口径段（3.2.2 部分，阶段 3.3 合并时统一编号）

> 1. 只返回问题要求的列；问“是谁 / 哪个”时给出标识和指标，不要附带城市、州等属性列，
>    也不要把一个时间维度拆成多个辅助列。
> 2. 按月 / 季度统计时用一个时间桶列（`DATE_TRUNC`）；按年统计时用年份整数单列。
>    问题说“日期 / 该月第一天”时输出日期类型，说“时间 / 时刻”时保留时间戳；
>    不要把月份转成 `YYYY-MM` 文本。
> 3. “占比 / 比例”返回 0～1 的小数，不要乘 100；问题未要求时不要 `ROUND`，
>    保留原始精度。

**3.2.2 结论**：6 条主样本都能由三条通用规则覆盖，且反查没有发现会制造
`正确 → 失败` 的冲突；唯一需要保留的例外是题干显式要求 `YYYY-MM` 文本的格式化场景。
时间规则必须同时约束“桶的列数”和“日期 / 时间类型”，只禁 `TO_CHAR` 不足以修复
`clear_101` 与 `clear_103`。

### 3.2.3 订单粒度 / 半连接规则（草案，2026-12-09）

**范围**：只处理“先按订单聚合再平均”的行粒度，以及“按关联订单存在性过滤”时的重复放大；
金额来源、真实时间窗口与 NULL 口径仍归 3.2.4 / M2。本批只使用 dev 140 的 gold、
`semantics` 与 M0 首轮失败。

**全量反查**（防止规则制造 `正确 → 失败`）：

- dev 中涉及“按订单粒度算出每单金额 / 指标后再平均或比较”的 11 条样本，gold 全部先按
  `order_id` 聚合到订单粒度（`clear_003`、`ambiguous_006`、`edge_004`、`clear_064`、
  `clear_066`、`clear_091`、`clear_117`、`ambiguous_014`、`ambiguous_017`、
  `ambiguous_025`、`ambiguous_031`）。
- dev gold 中使用 `EXISTS` / `IN` 子查询的仅 3 条：`clear_121`、`ambiguous_044`、
  `edge_029`，均为“按关联订单是否存在某条件”来筛选，不直接 join 关联表后聚合。
- 已通过样本中也有 join 明细 / 支付 / 评价后聚合的写法，但聚合对象本身是关联表行
  （如评价计数），或已用 `COUNT(DISTINCT order_id)` 去重；因此规则只约束
  “存在性过滤 + 1:N 放大”场景，不是全面禁用 join。

#### 规则卡 3.2.3.1 订单级先聚合再平均

| 项 | 内容 |
|---|---|
| 规则 | 题干说“平均每笔订单 / 每单 / 平均订单金额”时，先在 `order_id` 粒度算出每单金额（或每单指标），再对订单等权求平均；分母是订单数。 |
| 适用范围 | 平均订单金额、平均每单商品数、按州 / 客户 / 时间段汇总后的订单均值等。 |
| 禁止行为 | 不得直接对商品明细行或支付行求平均；不得先按 `customer_id` 合并多笔订单再平均；不得用客户数、明细数或支付行数作分母。 |
| dev 依据 | `ambiguous_006`（预测先按 `customer_id` 汇总再平均；gold 按 `order_id` 汇总后按州平均）。正例：`clear_003`、`edge_004`、`clear_064`、`clear_066`、`clear_091`、`clear_117`、`ambiguous_014`、`ambiguous_017`、`ambiguous_025`、`ambiguous_031` 均为先按订单聚合。 |
| 预期改善标签 | `wrong_aggregation_grain`。 |

#### 规则卡 3.2.3.2 半连接避免 1:N 重复放大

| 项 | 内容 |
|---|---|
| 规则 | 当只是用关联表判断“订单是否存在符合条件的明细 / 支付 / 评价”，且关联表相对订单可能一对多时，使用 `EXISTS` 或 `IN` 子查询；不要直接 join 后再对主表指标做 `SUM` / `COUNT`。 |
| 适用范围 | 按卖家 / 品类 / 评价分数等条件筛选订单后，统计评价条数、支付总额、订单数等。 |
| 禁止行为 | 不得用 inner join 明细 / 支付 / 评价表来表达存在性过滤；`SUM` 场景不能靠 `COUNT(DISTINCT)` 修补；只有聚合对象本身就是关联表行，或已明确按订单去重时，才可直接 join。 |
| dev 依据 | `ambiguous_044`（评价直接 join 商品明细，同一订单多条该卖家明细会重复计评价；gold 用 `EXISTS`）、`edge_029`（支付直接 join 评价，多条 5 分评价会重复放大支付金额；gold 用 `IN`）。正例：`clear_121` 也用 `EXISTS` 做“买过 / 没买过”判断。 |
| 预期改善标签 | `wrong_join_path`。 |

#### 3.2.3 覆盖与预期

| 样本 | 3.2.3 作用 | 预期 | 残余根因 |
|---|---|---|---|
| ambiguous_006 | 3.2.3.1 改为按 `order_id` 汇总后再按州平均 | 部分修复，不转 EX | 金额取 `price + freight` 而非 `payment_value`，属 M2 |
| ambiguous_044 | 3.2.3.2 改用 `EXISTS` 过滤，评价不再被明细放大 | 可转 EX | 无 |
| edge_029 | 3.2.3.2 改用 `IN` 过滤，支付不再被评价放大 | 可转 EX | `expected_error_hit` 仍按 Edge 规则单独统计 |

上述“可转 EX”是规则层面的预期，不是已测结果；最终以 A1 实跑与逐题配对为准。

#### 候选口径段（3.2.3 部分，阶段 3.3 合并时统一编号）

> 1. “平均每笔订单 / 每单”先在订单粒度算出每单金额或指标，再对订单等权平均；
>    不要按客户、商品明细行或支付行作分母。
> 2. 当只是判断关联订单“是否存在”符合条件的明细、支付或评价时，用 `EXISTS` / `IN`
>    半连接；关联表可能一对多时，不要直接 join 后 `SUM` / `COUNT`，避免重复放大。

**3.2.3 结论**：订单平均类问题必须把“先聚合到订单”写成显式步骤，否则模型会错误地按客户
或明细行作分母；半连接规则只覆盖“存在性过滤 + 1:N 放大”场景，不能扩展成全面禁用 join。
`ambiguous_006` 只能获得粒度层面的部分修复，金额来源仍由 M2 负责。

### 3.2.4 时间口径通用定义（草案，2026-12-09）

**范围**：只定义时间字段的业务含义、绝对区间写法和相对时间边界；不改变输出形状
（3.2.2 已覆盖），也不为 M2 的相对窗口 / 粒度歧义预设默认值。本批只使用 dev 140 的
gold、`semantics` 与 M0 失败分析。

**全量反查**（防止规则制造 `正确 → 失败`）：

- dev gold 的时间字段使用分布：`order_purchase_timestamp` 55 条、签收时间 10 条、
  预计送达时间 4 条、`shipping_limit_date` 2 条、`order_approved_at` 1 条；
  没有样本用评价时间做统计。
- dev gold 的绝对时间区间全部是半开写法（45 条使用 `>= start AND < end`），
  没有 `BETWEEN`，也没有对时间字段使用 `<=` 上界。
- 相对时间只出现在 `ambiguous_001`、`ambiguous_011`～`014`、`ambiguous_016`、`017`；
  其中 011～014 的 gold 都以题干“截至 X”为右端点向前取窗口，X 本身不包含。

#### 规则卡 3.2.4.1 按业务事件选择时间字段

| 项 | 内容 |
|---|---|
| 规则 | “下单 / 购买 / 成交 / 下单月份”用 `order_purchase_timestamp`；“签收 / 送达”用 `order_delivered_customer_date`；“预计送达”用 `order_estimated_delivery_date`；“获批 / 审核”用 `order_approved_at`；“发货截止 / 物流时限”用 `order_items.shipping_limit_date`。题干未指定归属时间时，金额和订单按下单时间归属。 |
| 适用范围 | 所有时间筛选、时间分组和事件间隔计算。 |
| 禁止行为 | 不得用签收时间代替下单时间，或用预计送达代替实际签收；不得把获批时间当成下单时间；同一问题里计算间隔时，起止字段必须与题干事件一致。 |
| dev 依据 | `clear_105`（按下单月份归属，间隔用获批时间减下单时间）、`clear_033`（发货截止时间）、`clear_002`、`clear_061`、`clear_106`（预计送达与实际签收比较）、`clear_119`（支付金额归属下单月份）。 |
| 预期改善标签 | `wrong_time_basis`。 |

#### 规则卡 3.2.4.2 绝对区间统一半开

| 项 | 内容 |
|---|---|
| 规则 | 自然月、自然季度、自然年及题干给定的绝对起止，统一用 `>= start AND < end`；月 / 季度 / 年的 `end` 是下一个周期的起点；“截至 X 时”的 X 作为右端点且不包含。 |
| 适用范围 | 所有绝对时间范围过滤。 |
| 禁止行为 | 不得使用 `BETWEEN`，也不得用 `<= end` 把右端点包含进来；不得用相邻区间的首尾重叠写法（如 `<= 某月最后一天`）。 |
| dev 依据 | 45 条绝对区间样本全部为半开写法；全量无 `BETWEEN`、无时间字段 `<=`。`ambiguous_011`～`014` 也以“截至时点”为右开端点。 |
| 预期改善标签 | `wrong_time_basis`。 |

#### 规则卡 3.2.4.3 相对时间与粒度歧义不在 M1 设默认

| 项 | 内容 |
|---|---|
| 规则 | 题干明确“自然月 / 按季度 / 按年”时，按对应日历边界处理；只说“最近一个月”“各个时间段”时，窗口长度和粒度属于 M2 歧义槽位，M1 不写死为 30 天、自然月或月份粒度。 |
| 适用范围 | 相对时间窗口、未指定粒度的时间分段。 |
| 禁止行为 | 不得在业务口径段中把“最近一个月”默认成固定 30 天或自然月，也不得把“各个时间段”默认成自然月；这些选择交给 M2 澄清，不进入 A1 口径。 |
| dev 依据 | `ambiguous_001`、`ambiguous_011`～`014`（窗口长度）、`ambiguous_016`、`ambiguous_017`（时间粒度）。这些样本的 gold 各自选定了一种解释，但 3.1 已明确不把它们计入 A1 收益。 |
| 预期改善标签 | 不设 A1 预期；后续由 M2 的 `time_range` / 时间粒度澄清处理。 |

#### 3.2.4 覆盖与预期

| 样本 | 3.2.4 作用 | 预期 |
|---|---|---|
| clear_101 / clear_103 / clear_105 / clear_119 | 时间筛选本身已等价，失败来自输出形状 | 由 3.2.2 修复，3.2.4 不单独承诺 |
| ambiguous_001 / 011～014 | 相对窗口长度歧义 | 不在 A1 设默认，留 M2 |
| ambiguous_016 / 017 | 时间段粒度歧义 | 不在 A1 设默认，留 M2 |

3.2.4 的关键作用是统一字段含义和区间开闭，避免模型在已等价的时间筛选上引入
`BETWEEN`、闭区间或错误事件字段；它不承担把 M2 时间歧义样本转为 EX 的目标。

#### 候选口径段（3.2.4 部分，阶段 3.3 合并时统一编号）

> 1. 按业务事件选择时间字段：下单用 `order_purchase_timestamp`，签收用
>    `order_delivered_customer_date`，预计送达用 `order_estimated_delivery_date`，
>    获批用 `order_approved_at`；不要混用事件时间。
> 2. 绝对时间区间统一用 `>= start AND < end`，右端点不包含；不要用 `BETWEEN`
>    或 `<=` 包含上界。
>
> “最近一个月”“各个时间段”等未给出明确窗口或粒度的表述不写入 A1 口径，留待 M2 澄清。

**3.2.4 结论**：阶段 3（M1）时间口径只做两件事——锁定事件字段与统一半开区间；相对窗口和粒度
歧义明确排除在 A1 之外。这样不会把 M2 的澄清空间提前压缩，也不会让模型用错误的时间
字段解释题干。
