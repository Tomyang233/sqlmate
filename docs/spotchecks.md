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
