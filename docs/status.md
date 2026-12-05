# 当前状态

> 更新于 2026-12-05。易变内容，每次阶段性工作后覆盖更新。

## 已完成

- OLIST 9 个 CSV 快照与 sha256 清单（`data/manifest.md`）
- PostgreSQL 16 + pgvector 容器 `sqlmate-pg`，9 表导入约 155 万行
- 只读账号 `olist_ro`（5s 超时 + 只读事务）
- 只读 SQL 沙箱：单 SELECT、9 表白名单、强制 LIMIT、结构化错误码
- EX 结果集比较器：忽略列序/别名/行序、浮点容差、NULL、重复行
- `.env` 配置 + 模型工厂（学校网关、DeepSeek 主模型、Qwen3-Embedding）
- 最小链路：问题 → 生成 SQL → 沙箱 → EX
- 评测样本 schema 与校验（`sqlmate/evaluation/dataset.py`）
- gold 执行校验器：成功 / 未截断 / 两次结果一致 / 歧义候选有分歧
- 30 条样例集 `data/eval/gold.json`（Clear / Ambiguous / Edge 各 10）
- 运行产物落盘：`artifacts/runs/{run_id}/` 下 `run.json` / `items.jsonl` / `summary.json` / `failures.md`
- 逐题记录含首轮 attempts、错误码、结果 hash、token 用量、gold 信息，支持中途失败保留已完成部分
- 首轮错误记录：`attempts[0]` 为失败分布唯一来源，`first_attempt` 与顶层 `attribution`
  固定取首轮，终态单独记录；已用双轮构造单测覆盖"首轮错、终态对"和"终态失败但首轮有记录"
- gold 口径备注：30 条样本全部补齐结构化 `semantics`（金额 / 时间 / 客户粒度 /
  订单状态 / 行粒度 / NULL 口径），校验 30/30 通过；已写入逐题产物与失败清单
- M0 观测字段：逐题输出 `expected_error_hit`；`summary.json` 增加 `expected_error`
  统计以及 `attribution_by_category` / `attribution_by_operator` 分层切片
- 语义错误归因：八类标签 + 固定优先级规则（`sqlmate/evaluation/attribution.py`），
  执行错误沿用沙箱错误码，首轮 attempt 与顶层 attribution 同步落盘
- `summary.json` 输出 `failure_types` / `semantic_failures` / `semantic_errors` /
  `unknown_semantic`，`failures.md` 展示归因说明与证据
- 沙箱补充结构化错误码：grouping_error / undefined_function / ambiguous_column / invalid_datetime
- CLI 支持 `--stage` / `--no-save` / `--run-dir` 并输出产物路径
- CLI 参数转发的无 LLM 单测覆盖（含 `--json` 输出隔离）
- 产物目录、是否落盘、thinking 开关可通过 settings / 环境变量配置
- **M0 冒烟（30 条）跑通，产出第一版错误分布并完成 9 条失败的人工校准**（见下节）
- 修复归因规则 SC-008 / SC-009（时间谓词语义归一化 + 表差异根因判断与降级），补 16 个单测；M1 新 run 验证自动分布接近人工校准，M0 保留为 before 基线（见下节）
- 测试：127 passed

## M0 第一版错误分布（2026-12-05）

- run_id：`20261205T161912_all_deepseek-v4-flash-0731-w8a8_0d6b00`
- 模型：DeepSeek-V4-Flash-0731-W8A8，temperature=0，seed=42，thinking=off
- 数据集：`data/eval/gold.json`（30 条），sha256 `0d6b00…`
- 产物：`artifacts/runs/20261205T161912_all_deepseek-v4-flash-0731-w8a8_0d6b00/`（gitignore，结论已写回本文件）

### 总体指标

| 指标 | 数值 |
|---|---|
| 样本数 | 30 |
| 执行通过率 | 30/30 = 100% |
| EX | 21/30 = 70% |
| 语义失败数 | 9（全部已归因，unknown_semantic=0） |
| gold 错误 / LLM 错误 | 0 / 0 |
| 总 tokens | 41208（input 39709 / output 1499） |
| 延迟 p50 / p95 / max | 1.59s / 62.36s / 70.85s（存在网关侧尖峰） |

### 分层 EX（分母为各层样本数 10）

| 层级 | EX | 执行通过率 |
|---|---|---|
| clear | 8/10 = 80% | 10/10 |
| ambiguous | 6/10 = 60% | 10/10 |
| edge | 7/10 = 70% | 10/10 |

### 自动归因分布（首轮，分母 = 语义失败数 9）

| 标签 | 自动计数 | 占比 |
|---|---|---|
| wrong_time_basis | 3 | 33.3% |
| wrong_table | 3 | 33.3% |
| wrong_filter | 2 | 22.2% |
| wrong_join_path | 1 | 11.1% |

### 人工校准（9 条逐条）

失败分布唯一来源为首轮 `attempts[0]`。下表"人工标签"为逐条核对 gold SQL 与预测 SQL 后的主根因。

| id | category | 自动标签 | 人工标签 | 一致 | 根因说明 |
|---|---|---|---|---|---|
| clear_008 | clear | wrong_time_basis | wrong_filter | ✗ | `EXTRACT(YEAR)=2017` 与半开区间 `[2017-01-01, 2018-01-01)` 对 timestamp **语义等价**；真正差异是预测多加了 `order_status != 'canceled'`。time 谓词的文本差异抢先命中，掩盖了 filter |
| clear_009 | clear | wrong_time_basis | wrong_filter | ✗ | time 差异是无害的 `order_purchase_timestamp IS NOT NULL`（全表近乎非空）；真正差异是预测多加了 `order_status = 'delivered'` |
| ambiguous_001 | ambiguous | wrong_time_basis | wrong_time_basis | ✓ | 滚动 30 天（max 时间锚点）vs 自然月（current_date 锚点），口径确不同 |
| ambiguous_002 | ambiguous | wrong_table | wrong_filter | ✗ | 多 join `orders` 仅为加 `order_status NOT IN (...)`；表选对、金额口径对，主因是多加 filter，`wrong_table` 过粗 |
| ambiguous_005 | ambiguous | wrong_table | wrong_result_shape | ✗ | 卖家与销量均正确，仅多输出 `seller_city` / `seller_state` 两列导致列数不等（gold=2, pred=4），非选错表 |
| ambiguous_006 | ambiguous | wrong_table | wrong_column（金额口径） | ✗ | 金额来源错：gold 用 `order_payments.payment_value`，预测用 `order_items.price + freight_value`，属业务口径而非选表 |
| edge_002 | edge | wrong_join_path | wrong_join_path | △ | 预测用 LEFT JOIN + COALESCE 把 NULL 品类归为 `unknown` 并计入，gold 用 INNER JOIN + IS NOT NULL 排除；join 类型是直接原因，根因是 null_policy（当前无专门标签，暂归 wrong_join_path） |
| edge_007 | edge | wrong_filter | wrong_filter | ✓ | 预测多加 `order_status = 'delivered'` |
| edge_008 | edge | wrong_filter | wrong_filter | ✓ | 预测多加 `order_status != 'canceled'` |

一致 3 条（ambiguous_001、edge_007、edge_008），基本一致 1 条（edge_002），不一致/过粗 5 条。

### 校准后分布（分母 = 语义失败数 9）

| 人工标签 | 计数 | 占比 | 样本 |
|---|---|---|---|
| wrong_filter | 5 | 55.6% | clear_008, clear_009, ambiguous_002, edge_007, edge_008 |
| wrong_time_basis | 1 | 11.1% | ambiguous_001 |
| wrong_result_shape | 1 | 11.1% | ambiguous_005 |
| wrong_column（金额口径） | 1 | 11.1% | ambiguous_006 |
| wrong_join_path | 1 | 11.1% | edge_002 |

### 自动 vs 校准差异

| 标签 | 自动 | 校准 | 差值 | 说明 |
|---|---|---|---|---|
| wrong_filter | 2 | 5 | +3 | 被 wrong_time_basis / wrong_table 抢走，自动严重低估 |
| wrong_time_basis | 3 | 1 | -2 | 时间谓词文本等价被误判为差异（SC-008） |
| wrong_table | 3 | 0 | -3 | 表集合不同只是表象，根因是 filter / shape / 金额口径（SC-009） |
| wrong_result_shape | 0 | 1 | +1 | 被 wrong_table 掩盖 |
| wrong_column | 0 | 1 | +1 | 被 wrong_table 掩盖 |

### 关键洞察（指导阶段 3）

1. **真实最大根因是 `wrong_filter`（5/9 = 56%），且全部是"模型默认过滤 `order_status`"**：clear_008/009、ambiguous_002、edge_007/008 都是模型自作主张加了 `order_status != 'canceled'` / `= 'delivered'`，而 gold 口径（`semantics` 标注）大多不要求过滤 status。这是**系统性行为偏差**，不是 schema 问题。
2. **`wrong_table` 自动标签 3/3 被人工改判**：模型没有选错表。若按自动分布决策，会误判为"优先做 Schema 检索"，但实际模型的表选择能力很强（见下节 edge 陷阱 0/10 全失效）。
3. **结论：阶段 3 应优先做业务口径层**（"不默认过滤 order_status"的口径约束 + 金额 / 时间口径澄清注入 prompt），Schema 检索对当前模型收益低。

### edge 的 `expected_error` 复核（0/10 命中）

10 个 edge 陷阱对 DeepSeek-V4-Flash **全部失效**：8 个 `column_not_found`（列名拼写臆造，如 `length`→`lenght`、`state`→`customer_state`）、1 个 `cardinality_violation`（子查询多行用 `=`）、1 个 `syntax_error`（MySQL 的 `DATE_FORMAT`）。模型一个预期的低级错误都没犯。

其中 edge_002 / edge_007 / edge_008 虽然失败，但失败原因是**高阶语义错误**（null_policy、多加 status 过滤），并非预设陷阱。

**结论**：
- 保留 `expected_error` 字段与统计（记录题目设计意图，仍有观测价值）；
- `0/10` **不作为模型失败指标**，不据此说"edge 表现好"；
- 扩集到 Edge-30 时需**重新设计陷阱**：从"列名 / 语法低级错误"转向"高阶语义陷阱"（如题目暗含默认过滤 status 的诱惑、NULL 归属、金额口径混淆），并重新校准预期错误码——可能需要接受 edge 不强制命中 `expected_error`，或新增语义类预期错误。

### 归因规则发现的问题（已修复，见 M1 验证；M0 保持为 before 基线）

- **SC-008**：`time_predicates` 用文本集合比较，把语义等价的时间谓词（`EXTRACT(YEAR)=2017` vs 半开区间）和无害谓词（`order_purchase_timestamp IS NOT NULL`）当成差异，导致 `wrong_time_basis` 抢先命中，掩盖真正的 `wrong_filter`（clear_008 / clear_009）。
- **SC-009**：`wrong_table` 判定只看表集合是否相同且优先级最高，"多 join 一张表做过滤 / 多输出列 / 换金额口径"被一概标为 `wrong_table`，掩盖 `wrong_filter` / `wrong_result_shape` / `wrong_column` 根因（ambiguous_002 / 005 / 006）。

详见 `docs/spotchecks.md`。已修复并经 M1 验证（见下节），M0 保留为 before 基线。

## M1 归因规则修复验证（2026-12-05）

- run_id：`20261205T181900_all_deepseek-v4-flash-0731-w8a8_0d6b00`（与 M0 同模型 / temp=0 / seed=42，dataset sha256 后缀相同，M0 保留为 before 基线）
- 产物：`artifacts/runs/20261205T181900_all_deepseek-v4-flash-0731-w8a8_0d6b00/`
- 验证目的：确认修复归因规则后，自动分布是否收敛到接近人工校准的分布，且不影响 SQL 生成与 EX 结果。

### 总体指标（M0 → M1）

| 指标 | M0 | M1 |
|---|---|---|
| EX | 21/30 = 70.0% | 21/30 = 70.0%（未变，证明 SQL 生成可复现） |
| 执行通过率 | 30/30 | 30/30 |
| 语义失败数 | 9 | 9 |
| unknown_semantic | 0 | 0（修复未引入未归因） |
| 测试覆盖 | 111 passed | 127 passed（+16 单测） |

分层 EX（clear / ambiguous / edge = 80% / 60% / 70%）与 M0 完全一致，说明改动仅影响归因标签，不影响模型输出与执行。

### 首轮归因标签分布：M0 vs M1 vs 人工校准（分母 9）

| 标签 | M0（修复前） | M1（修复后） | 人工校准 | M1 与人工一致 |
|---|---|---|---|---|
| wrong_filter | 2 | **5** | 5 | ✓ |
| wrong_time_basis | 3 | **1** | 1 | ✓ |
| wrong_table | 3 | **0** | 0 | ✓ |
| wrong_join_path | 1 | 1 | 1 | ✓ |
| wrong_aggregation_grain | 0 | 2 | 0 | ✗（见下） |
| wrong_result_shape | 0 | 0 | 1 | — |
| wrong_column | 0 | 0 | 1 | — |

### 逐条变化

| id | M0 标签 | M1 标签 | 人工标签 | 说明 |
|---|---|---|---|---|
| clear_008 | wrong_time_basis | **wrong_filter** | wrong_filter | 时间谓词语义归一化后不再误判，浮现真正的 status 过滤 |
| clear_009 | wrong_time_basis | **wrong_filter** | wrong_filter | `IS NOT NULL` 归入 filter，不再计入 time 差异 |
| ambiguous_001 | wrong_time_basis | wrong_time_basis | wrong_time_basis | 真实时间口径差异（滚动 30 天 vs 自然月），保留 |
| ambiguous_002 | wrong_table | **wrong_filter** | wrong_filter | 多 join orders 仅为加 filter，表降级后浮现 filter |
| ambiguous_005 | wrong_table | **wrong_aggregation_grain** | wrong_result_shape | 多输出 2 列；静态可见 group_by 差异，归到聚合粒度（业务语义应是结果形状） |
| ambiguous_006 | wrong_table | **wrong_aggregation_grain** | wrong_column | 金额口径错；静态可见 group_by 差异，归到聚合粒度（业务语义应是选列/金额口径） |
| edge_002 | wrong_join_path | wrong_join_path | wrong_join_path | 不变 |
| edge_007 | wrong_filter | wrong_filter | wrong_filter | 不变 |
| edge_008 | wrong_filter | wrong_filter | wrong_filter | 不变 |

### 结论

1. **核心目标达成**：`wrong_table` 3→0（消除"误导做 Schema 检索"）、`wrong_time_basis` 3→1（消除时间谓词误判）、`wrong_filter` 2→5（浮现真实最大根因"模型默认过滤 order_status"）。7/9 与人工校准完全一致。
2. **已知局限**：ambiguous_005 / ambiguous_006 落到 `wrong_aggregation_grain`。这两条静态可见 `GROUP BY` 差异，规则按优先级归到聚合粒度；人工根因是"多输出列"（结果形状）和"金额口径"（业务选列），需要业务语义理解才能精确区分。当前静态规则接受此状态，测试中断言为 `wrong_aggregation_grain` 并注释说明；若后续引入业务口径层可再精确化。
3. **阶段 3 决策不变且更可信**：真实最大根因是 `wrong_filter`（5/9 = 56%，全部是模型默认过滤 `order_status`），应优先做业务口径层；Schema 检索对当前模型收益低（M1 的 wrong_table=0 进一步印证）。
4. M0 与 M1 产物均落盘，M0 为 before 基线不覆盖。

## 最近结果

- LLM 冒烟：DeepSeek 调用成功，关闭 thinking 无 `reasoning_content`
- Embedding：Qwen3-Embedding-8B 返回 4096 维
- smoke 评测（10 条）：EX 10/10，执行通过率 100%
- gold 校验（30 条）：30/30 通过
- 落盘验证：1 条端到端运行生成完整产物，失败清单、分层统计与 token 用量正常
- 归因链路验证：2 条真实样例端到端通过，产物包含 `failure_types` / `semantic_errors` 与逐题 attribution
- token 采集：单条样例输入 1328 / 输出 45 / 合计 1373
- 延迟：多数 0.5–3s，但出现网关侧尖峰（单题 28s、116s；M0 的 p95 62s / max 71s），非稳定复现

## 已知问题

1. 正式评测集尚未扩到 230 条，dev/test 尚未切分与封存
2. 归因规则 SC-008 / SC-009 已修复（见 M1 验证），自动分布已接近人工校准；剩余局限：ambiguous_005 / 006 静态归到 `wrong_aggregation_grain`，与人工的业务语义标签（结果形状 / 金额口径）有差距，需业务口径层才能精确化
3. edge 集的 `expected_error` 陷阱（列名 / 语法低级错误）对当前模型全部失效，需重新设计高阶语义陷阱
4. 网关延迟尖峰可能影响 P95，需要更多样本才能判断分布
5. `sqlmate/pipeline.py` 是待删除的兼容层，后续不要引用

## 下一步

1. ~~修复归因规则 SC-008 / SC-009~~（已完成，见 M1 验证）；后续引入业务口径层后可精化 ambiguous_005 / 006 的标签
2. **阶段 3 优先做业务口径层**：把"不默认过滤 order_status"、金额口径（payment_value vs price±freight）、时间口径（自然月 vs 滚动窗口）整理成口径文档注入 prompt，做 base / +口径 ablation；Schema 检索暂缓（模型表选择能力已足够，M1 印证 wrong_table=0）
3. **重新设计 edge 集陷阱**：高阶语义陷阱，扩集到 Edge-30 时落地
4. 沿用 30 条样例规范，把 Clear 扩到 150、Ambiguous 扩到 50、Edge 扩到 30，分层切分 dev 155 / test 75 并封存 test
5. 之后依次做澄清、自修复、可视化、部署

## 常用命令

```bash
cd /home/yyy/apps/sqlmate
uv run pytest
uv run python -m sqlmate.evaluation.cli
uv run python -m sqlmate.evaluation.cli --limit 3
cd db && docker compose ps
```
