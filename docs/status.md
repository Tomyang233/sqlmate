# 当前状态

> 更新于 2026-12-08。易变内容，每次阶段性工作后覆盖更新。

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
- **阶段 1.1.1 完成**：30 条字段补齐（difficulty / tables / operators / semantics /
  ambiguity / expected_error），修正重复口径维度与算子漏标/误标，标注 ambiguous_004 与
  edge_006 的重复 SQL 定位、clear_008 与 edge_008 的同型关系；TopN 边界
  （clear_004/005/010、ambiguous_002/005/009、edge_003）核对无并列；30 条全部标记
  `split=dev`，gold 校验 30/30 通过
- **阶段 1.1.2 完成**：覆盖矩阵与补题配额落盘 `docs/coverage.md`。现状缺口：
  `geolocation` 0 条、`sellers` / 品类翻译各 1 条、`min` / `having` 0 条、
  hard 仅 6.7%、edge 错误码 80% 集中于 `column_not_found`；新增配额
  Clear +110 / Ambiguous +40 / Edge +20（总量从 230 调至 200，仅缩减 Clear）
- **评测样本契约扩展（本人数据视角）**：新增 `scope` / `customer_unique_id`
  字段与校验——`scope=customer` 时 gold 与全部候选 SQL 必须包含绑定身份，
  `scope=global` 不得设置身份；现有 30 条保持 `global`。
  登录与身份注入未实现，按约定后续接入
- **demo 客户池筛选完成**：`data/eval/demo_customers.json` 共 10 个客户，
  筛选条件为 ≥2 单、至少 1 个已签收、1 个带评价、1 个分期订单；
  覆盖 7 个州，并包含未签收与取消单样本，供 `scope=customer` 样本绑定
- **评测客户池扩充**：`data/eval/customer_pool.json` 共 50 个账号（保留 10 个 demo），
  从 1,919 个合格客户中按州与评分分层抽取（seed=42），带场景标签；
  估算可支撑 90–120 条候选问题，计划使用 60 条 `scope=customer` 样本；
  用户口吻但查全平台的推荐类问题不占这 60 条，走 Clear / Ambiguous 的 global 配额
- **身份注入（评测链路）**：`generate_sql` 支持 `customer_unique_id`，`runner` 对
  `scope=customer` 样本注入当前登录用户并约束只查本人数据；新增 prompt 单测。
  登录页 / demo 账号与 DB 层强制过滤仍待后续阶段；prompt 变更会改变
  `system_prompt_hash`，旧 run 保留为 global-only 基线
- **Clear D 组补充（2026-12-08）**：新增 3 条 `scope=customer` 反连接题
  `clear_121` ~ `clear_123`，分别在排除已购商品后按件数、订单数、销售额推荐；
  Clear 新增样本 110 → 117，draft 共 173 条；与 gold 合并后总量 207
- **Ambiguous 完成（2026-12-08）**：draft 中 Ambiguous 40 / 40 全部填完，11 个槽位数量与
  coverage 目标逐一对齐。`ambiguous_036` ~ `038` 为 `aggregation_grain`，分别用支付金额、
  商品运费、分期数，按 1:N 重复率选材、避开 review；`ambiguous_048` ~ `050` 为 `null_policy`，
  覆盖品类 NULL 归 unknown（销量计数、商品平均重量）与评价文本 NULL 是否按 0 参与平均。
  所有新增样本均实测两条候选可执行、结果不同且稳定。
  `ambiguous_043` 的空壳槽位由 `positive_review_definition` 调整为 `order_status_scope`
- **Edge 完成（2026-12-08）**：draft 中 Edge 20 / 20 全部填完（`edge_011` ~ `edge_030`），
  Edge-30 配额已满。错误码分布：`column_not_found` 2 / `table_not_allowed` 4 /
  `syntax_error` 3 / `undefined_function` 4 / `grouping_error` 3 / `ambiguous_column` 2 /
  `cardinality_violation` 1 / `type_mismatch` 1。20 条 gold 全部通过校验
  （可执行、未截断、两次结果一致）；每条均用沙箱实测了预期错误码确实成立。
  `table_not_found` 因白名单前置校验不可达，4 条配额统一改为 `table_not_allowed`
- **Ambiguous 修复（2026-12-08）**：修正 5 条历史不合格样本——`ambiguous_026` 改为销售额 Top 10
  避免 3000+ 卖家被截断；`041` 换卖家（customer_unique_id 1824 vs customer_id 1854）；
  `043` 换客户（17 单 vs 15 单 delivered）；`044` 换店铺（≥4 分 1226 条 vs 5 分 869 条）；
  `047` 换客户（全部订单 3 个卖家 vs 仅 delivered 2 个）。draft 全量校验 173/173 通过
- **评测集合并与切分完成（2026-12-08）**：`draft.json` 并入 `gold.json`，按内容去重后
  207 条（Clear 127 / Ambiguous 50 / Edge 30）。两文件有 4 组 id 冲突
  （`clear_031`~`034` 内容不同），draft 侧已改号为 `clear_124`~`127`。新增
  `scripts/split_eval.py`：原 30 条固定 dev，其余 177 条按 (category, difficulty)
  分层、seed=42、最大余数法分配，切分结果 dev 140 / test 67；9 个分层 test 均 ≥2。
  全量校验 207/207 通过（可执行、未截断、两次结果一致、歧义候选有分歧）。
  test 已封存：44 Clear / 15 Ambiguous / 8 Edge，内容 sha256
  `d91a1691b89c17425c882399b4a88e317b4b8fc0ca2f929d8e7abae025b93144`
- **算子 / 表标签一致性审计与加载闸门（2026-12-08）**：新增
  `sqlmate/evaluation/label_check.py`，用 sqlglot AST 从 `gold_sql` 反推实际
  `tables` / `operators` 集合，与标注做精确集合比较（不多标、不漏标），并接入
  `validate_raw_samples` 作为加载硬闸门——不一致即拒绝加载。按"算"口径，
  `date_trunc` 对 `DATE_TRUNC` / `EXTRACT(<时间单位>)` / `TO_CHAR` 一视同仁
  （sqlglot 中分别解析为 `TimestampTrunc` / `Extract` / `TimeToStr`）；
  `order_limit` 须 `ORDER BY` 与 `LIMIT` 同时出现；`null_handling` 不含
  `NULLS LAST`；`tables` 排除 CTE 别名。据此修复 `gold.json` 16 处标签
  （10 处 `order_limit` 误标、`clear_115` 的 `null_handling` 误标、
  `ambiguous_037` / `ambiguous_044` 多标、`edge_021` / `edge_022` 的
  `date_trunc` 漏标、`edge_023` 的 `max` 漏标），并给 `smoke.json` 补齐
  `tables` / `operators` 字段。全量校验 gold 207/207、smoke 10/10 通过；
  新增单测 22 条，测试 127 → 182 passed。test 样本仅改 `operators` 字段，
  封存内容（question / gold_sql / category / difficulty）未动
- 诊断观测字段：逐题输出 `expected_error_hit`；`summary.json` 增加 `expected_error`
  统计以及 `attribution_by_category` / `attribution_by_operator` 分层切片
- 语义错误归因：八类标签 + 固定优先级规则（`sqlmate/evaluation/attribution.py`），
  执行错误沿用沙箱错误码，首轮 attempt 与顶层 attribution 同步落盘
- `summary.json` 输出 `failure_types` / `semantic_failures` / `semantic_errors` /
  `unknown_semantic`，`failures.md` 展示归因说明与证据
- 沙箱补充结构化错误码：grouping_error / undefined_function / ambiguous_column / invalid_datetime
- CLI 支持 `--stage` / `--no-save` / `--run-dir` 并输出产物路径
- `--stage` 默认值从 `m0` 改为 `diag`（2026-12-08）：阶段 1 诊断/冒烟与阶段 2 的 M0 基线不再共用 stage 标签，避免 artifacts 混淆；阶段基线需显式传 `--stage m0` / `m1` / `m2` / `m3`（`cli` / `runner` / `RunRecorder.create` 三处默认值同步，附单测）
- CLI 参数转发的无 LLM 单测覆盖（含 `--json` 输出隔离）
- 产物目录、是否落盘、thinking 开关可通过 settings / 环境变量配置
- **诊断冒烟（30 条）跑通，产出第一版错误分布并完成 9 条失败的人工校准**（见下节）
- 修复归因规则 SC-008 / SC-009（时间谓词语义归一化 + 表差异根因判断与降级），补 16 个单测；修复后新 run 验证自动分布接近人工校准，修复前 run 保留为 before 基线（见下节）
- 测试：183 passed
- **城市列 ASCII 规范化（2026-12-07）**：新增 `scripts/normalize_olist.py`，
  只处理 customers / sellers / geolocation 三个城市列，输出 `data/derived/`
  供 DB 初始化 COPY；城市列加 `COLLATE "C"` 与 ASCII CHECK 约束。
  实测 customers 4,119 不变；sellers 611 → 587（6 行 NULL）；
  geolocation 8,011 → 5,945（4 行 NULL），`sao paulo` 合并后 160,721 行。
  重建后 gold 58/58 通过，smoke 3/3 EX，测试 148 passed / 16 skipped
- **M0 基线协议冻结（2026-12-08）**：`docs/evaluation.md` 新增「阶段 2 · M0 基线协议」，
  `docs/decisions.md` 新增 D12，冻结零技巧单轮配置：全量 9 表 schema、现有
  `SYSTEM_PROMPT`、temp=0 / seed=42 / thinking off、单轮、无检索 / 无 few-shot /
  无口径注入 / 无澄清 / 无自修复，三类样本共用同一 prompt。冻结哈希：
  `system_prompt_hash` `58f0a64e…8bad72`、`schema_hash` `0550cea3…6fef5172`、
  `manifest_sha256` `e12b8595…f3d2ee25`、`gold.json` sha256 `6873fa83…1c0fbb4a`。
  计分口径确定：Ambiguous 严格按 `gold_sql` 判 EX，`ambiguous_intent` 只作观测项；
  Edge 的 `expected_error_hit` 不作通过标准；`llm_error` 计入失败但单列参考值；
  `gold_error` 出现即整轮作废。M0 范围固定为 dev 140（Clear 83 / Ambiguous 35 / Edge 22），
  历史 12-07 的 `stage=m0` smoke 产物（10 条）是旧命名遗留，不构成基线
- **评测入口 split 过滤（2026-12-08）**：`evaluate_file` 与 CLI 新增 `--split dev|test`，
  加载后按 split 过滤；未指定时若数据集含 test 样本直接拒绝运行（test 封存闸门），
  非法 split 或过滤后为空也会提前失败；`--limit` 改为在 split 过滤后截断。
  实测 `--split dev` 得到 140 条（Clear 83 / Ambiguous 35 / Edge 22，
  global 113 / customer 27），与协议一致。新增 6 条单测，全量测试通过
- **M0 计分切片（2026-12-08）**：`EvalItem` 增加 `scope`，`summary.json` 新增
  `by_scope`（global / customer 分层）、`ambiguous_intent_hits`（命中另一条合法候选，
  只作观测、不改变 EX）与 `ex_rate_excluding_llm_errors`（参考值，主指标分母仍为总数）；
  新增 3 条单测，全量测试通过
- **评测续跑（2026-12-08）**：`--resume` 配合 `--run-dir` 跳过 `items.jsonl` 中已完成的样本，
  续跑后 `summary.json` 按全量记录重算（`item_from_record`），避免基线分母少算；
  缺 `--run-dir`、`--no-save`、数据集 sha256 或 stage 不一致时拒绝续跑；
  同一目录非 `--resume` 重跑会报错，防止重复追加。新增 6 条单测，全量测试通过
- **运行目录命名与索引（2026-12-08）**：run 目录改为
  `{时间}_{stage}_{split}{条数}_{模型}_{数据集短哈希}`（如 `…_m0_dev140_…_6873fa`），
  新增 `artifacts/runs/index.md` 自动维护每轮的 stage / split / 样本数 / 模型 / EX /
  执行率 / 状态，续跑与失败覆盖同一 run_id 行；历史目录保留旧命名。新增 4 条单测，
  全量测试通过
- **裁决层测试补强（2026-12-08）**：比较器新增参数化边界表（NaN、bool / 数字 / 文本 /
  bytes / datetime 类型隔离、6 / 7 列退化、重复列名、第 7 位浮点容差），
  `testteeth` 对 `compare.py` 变异分数 **88.9%（32/36）**，剩余 4 个为等价变异
  （`_is_null` 返回值真值性、NULL 标记、`_column_orders` 两个操作数翻转）。
  新增 `tests/integration/test_eval_regressions.py` 固化 M0 的 clear_001 / clear_009 /
  ambiguous_001 三条判定结论；`attribution.py` 抽样变异 58.3%（12/221），
  2 个异常分支未覆盖，列为后续补测项。测试要求写入 `evaluation.md` 与 `AGENTS.md`

## 阶段 2 · M0 基线结果（dev 140，2026-12-08）

- run_id：`20261208T193512_dev_deepseek-v4-flash-0731-w8a8_6873fa`
- 配置：`DeepSeek-V4-Flash-0731-W8A8`，temp=0 / seed=42 / thinking off，单轮零技巧；
  三项冻结哈希与 `gold.json` sha256 均与协议一致（`run.json` 已落盘）
- 产物：`artifacts/runs/20261208T193512_dev_deepseek-v4-flash-0731-w8a8_6873fa/`
  （`run.json` / `summary.json` / `items.jsonl` / `failures.md` / `report.md`）；
  `report.md` 由 `scripts/report_run.py` 生成，后续 M1/M2 可直接复用
- 总体：**EX 107/140（76.43%）**，执行通过率 97.86%，`gold_error` / `llm_error` 均为 0；
  平均 11.70s、P50 1.44s、P95 62.12s；tokens 输入 209,270 / 输出 11,896
- 分层（EX）：Clear 89.16%（74/83）、Ambiguous 45.71%（16/35）、Edge 77.27%（17/22）；
  global 82.30% vs customer 51.85%；simple 90.48% / medium 77.46% / hard 51.85%；
  1 表 85.94% / 2 表 73.58% / 3 表 44.44%
- 首轮归因（33 条失败）：`ambiguous_intent` 10、`wrong_time_basis` 5、
  `wrong_aggregation_grain` 5、`wrong_join_path` 5、`wrong_filter` 4、
  `column_not_found` 3、`wrong_table` 1；`unknown_semantic` 0
- 结论：口径类失败（歧义 10 + 时间 5 + 聚合粒度 5）合计 20/30 语义失败，是最大失分区；
  单表选择能力足够（`wrong_table` 仅 1 条），Schema 检索暂缓的判断得到全量验证；
  Edge 22 条 `expected_error_hit` 仍 0 命中，自修复样本量问题留待 M3

## 诊断冒烟第一版错误分布（30 条，2026-12-05）

> 本节及下节的「修复前 / 修复后」均指 2026-12-05 的两次 30 条诊断冒烟 run，仅用于验证归因规则修复效果；与阶段 2（M0 基线，dev 140 全量）、阶段 3（M1 口径+检索）无关。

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
- Edge 的边界不因命中率低而改变：**只放执行错误陷阱，语义陷阱归 Clear / Ambiguous**
  （唯一口径见 `coverage.md` §8 与 `dataset_authoring_guide.md` §6）。扩集到 Edge-30 时
  陷阱类型不变，只在错误码维度去集中化（补 `table_not_allowed` / `undefined_function` /
  `grouping_error` / `ambiguous_column` 等未覆盖码），**不新增语义类预期错误**，
  也不得伪造 `expected_error` 掩盖语义问题。

### 归因规则发现的问题（已修复，见修复后验证；修复前 run 保持为 before 基线）

- **SC-008**：`time_predicates` 用文本集合比较，把语义等价的时间谓词（`EXTRACT(YEAR)=2017` vs 半开区间）和无害谓词（`order_purchase_timestamp IS NOT NULL`）当成差异，导致 `wrong_time_basis` 抢先命中，掩盖真正的 `wrong_filter`（clear_008 / clear_009）。
- **SC-009**：`wrong_table` 判定只看表集合是否相同且优先级最高，"多 join 一张表做过滤 / 多输出列 / 换金额口径"被一概标为 `wrong_table`，掩盖 `wrong_filter` / `wrong_result_shape` / `wrong_column` 根因（ambiguous_002 / 005 / 006）。

详见 `docs/spotchecks.md`。已修复并经修复后 run 验证（见下节），修复前 run 保留为 before 基线。

## 归因规则修复验证（30 条诊断冒烟，修复后，2026-12-05）

- run_id：`20261205T181900_all_deepseek-v4-flash-0731-w8a8_0d6b00`（与修复前 run 同模型 / temp=0 / seed=42，dataset sha256 后缀相同，修复前 run 保留为 before 基线）
- 产物：`artifacts/runs/20261205T181900_all_deepseek-v4-flash-0731-w8a8_0d6b00/`
- 验证目的：确认修复归因规则后，自动分布是否收敛到接近人工校准的分布，且不影响 SQL 生成与 EX 结果。

### 总体指标（修复前 → 修复后）

| 指标 | 修复前 | 修复后 |
|---|---|---|
| EX | 21/30 = 70.0% | 21/30 = 70.0%（未变，证明 SQL 生成可复现） |
| 执行通过率 | 30/30 | 30/30 |
| 语义失败数 | 9 | 9 |
| unknown_semantic | 0 | 0（修复未引入未归因） |
| 测试覆盖 | 111 passed | 127 passed（+16 单测） |

分层 EX（clear / ambiguous / edge = 80% / 60% / 70%）与修复前完全一致，说明改动仅影响归因标签，不影响模型输出与执行。

### 首轮归因标签分布：修复前 vs 修复后 vs 人工校准（分母 9）

| 标签 | 修复前 | 修复后 | 人工校准 | 修复后与人工一致 |
|---|---|---|---|---|
| wrong_filter | 2 | **5** | 5 | ✓ |
| wrong_time_basis | 3 | **1** | 1 | ✓ |
| wrong_table | 3 | **0** | 0 | ✓ |
| wrong_join_path | 1 | 1 | 1 | ✓ |
| wrong_aggregation_grain | 0 | 2 | 0 | ✗（见下） |
| wrong_result_shape | 0 | 0 | 1 | — |
| wrong_column | 0 | 0 | 1 | — |

### 逐条变化

| id | 修复前标签 | 修复后标签 | 人工标签 | 说明 |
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
3. **阶段 3 决策不变且更可信**：真实最大根因是 `wrong_filter`（5/9 = 56%，全部是模型默认过滤 `order_status`），应优先做业务口径层；Schema 检索对当前模型收益低（修复后的 wrong_table=0 进一步印证）。
4. 修复前与修复后产物均落盘，修复前为 before 基线不覆盖。

## 最近结果

- LLM 冒烟：DeepSeek 调用成功，关闭 thinking 无 `reasoning_content`
- Embedding：Qwen3-Embedding-8B 返回 4096 维
- smoke 评测（10 条）：EX 10/10，执行通过率 100%
- 城市规范化后 smoke 评测（3 条，2026-12-07）：EX 3/3，执行通过率 100%
- gold 校验（30 条）：30/30 通过
- 落盘验证：1 条端到端运行生成完整产物，失败清单、分层统计与 token 用量正常
- 归因链路验证：2 条真实样例端到端通过，产物包含 `failure_types` / `semantic_errors` 与逐题 attribution
- token 采集：单条样例输入 1328 / 输出 45 / 合计 1373
- 延迟：多数 0.5–3s，但出现网关侧尖峰（单题 28s、116s；修复前 run 的 p95 62s / max 71s），非稳定复现

## 已知问题

1. ~~正式评测集尚未扩到 200 条~~（已完成，2026-12-08）：实际 207 条，全量校验 207/207，
   dev/test 已切分并封存 test；~~`draft.json` 已并入 `gold.json`，可删除~~（已删除，2026-12-08）
2. 归因规则 SC-008 / SC-009 已修复（见修复后验证），自动分布已接近人工校准；剩余局限：ambiguous_005 / 006 静态归到 `wrong_aggregation_grain`，与人工的业务语义标签（结果形状 / 金额口径）有差距，需业务口径层才能精确化
3. edge 集的执行错误陷阱对当前模型 0/10 命中，命中率**不作为 edge 的通过指标**；Edge-30 已按
   `coverage.md` §8 补齐（2026-12-08），语义陷阱仍归 Clear / Ambiguous。命中率低会压缩自修复的
   样本量，这是 M3 需单独解决的问题，不能通过把语义陷阱塞进 Edge 来补
4. 网关延迟尖峰可能影响 P95，需要更多样本才能判断分布
5. `sqlmate/pipeline.py` 是待删除的兼容层，后续不要引用
6. `db/init/04_roles.sql` 使用占位密码创建 `olist_ro`；`docker compose down -v`
   重建后需把该账号密码同步为 `.env` 中 `SQLMATE_DSN` 的密码，否则 sandbox 会报
   password authentication failed

## 下一步

1. ~~阶段 2 · M0 基线~~（已完成，2026-12-08）：A 协议冻结、B `--split dev`、C 计分切片、
   D dev 140 全量运行、E baseline 报告、F 结论登记均已完成（见「阶段 2 · M0 基线结果」）
2. **阶段 3 优先做业务口径层**（已由 M0 全量归因确认）：口径类失败占语义失败 20/30，
   按"不默认过滤 order_status"、金额口径（payment_value vs price±freight）、
   时间口径（自然月 vs 滚动窗口）整理口径文档注入 prompt，做 base / +口径 ablation；
   Schema 检索暂缓（`wrong_table` 仅 1/140）
3. ~~修复归因规则 SC-008 / SC-009~~（已完成，见修复后验证）；后续引入业务口径层后可精化
   ambiguous_005 / 006 的标签
4. ~~补齐 edge 集陷阱~~（已完成，2026-12-08）；~~按 seed=42 分层切分 dev / test 并封存 test~~
   （已完成：dev 140 / test 67）
5. ~~评测样本扩集~~（已完成）：draft 与 gold 合并为 207 条（Clear 127 / Ambiguous 50 / Edge 30），
   dev 140 / test 67，test 已封存
6. 之后依次做澄清、自修复、可视化、部署
7. 归因模块补测（低优先）：`attribution.py` 抽样变异暴露的 `_parse` / `_normalize`
   异常分支与 `_has_temporal_literal`、`_trunc_info` 未覆盖路径，按需补负向用例，
   不追求把等价变异全部杀死

## 常用命令

```bash
cd /home/yyy/apps/sqlmate
uv run pytest
uv run python -m sqlmate.evaluation.cli
uv run python -m sqlmate.evaluation.cli --limit 3
cd db && docker compose ps
```
