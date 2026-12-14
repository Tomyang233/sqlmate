# 阶段 2 · M0 基线

[返回当前状态](../status.md) · [阶段计划](../plan.md)

本页保留该阶段的历史执行与验证记录；当前问题与下一步以状态首页为准。

## 已完成记录

### M0 基线协议冻结（2026-12-08）

`docs/evaluation.md` 新增「阶段 2 · M0 基线协议」，
  `docs/decisions.md` 新增 D12，冻结零技巧单轮配置：全量 9 表 schema、现有
  `SYSTEM_PROMPT`、temp=0 / seed=42 / thinking off、单轮、无检索 / 无 few-shot /
  无口径注入 / 无澄清 / 无自修复，三类样本共用同一 prompt。冻结哈希：
  `system_prompt_hash` `58f0a64e…8bad72`、`schema_hash` `0550cea3…6fef5172`、
  `manifest_sha256` `e12b8595…f3d2ee25`、`gold.json` sha256 `6873fa83…1c0fbb4a`。
  计分口径确定：Ambiguous 严格按 `gold_sql` 判 EX，`ambiguous_intent` 只作观测项；
  Edge 的 `expected_error_hit` 不作通过标准；`llm_error` 计入失败但单列参考值；
  `gold_error` 出现即整轮作废。M0 范围固定为 dev 140（Clear 83 / Ambiguous 35 / Edge 22），
  历史 12-07 的 `stage=m0` smoke 产物（10 条）是旧命名遗留，不构成基线
### 评测入口 split 过滤（2026-12-08）

`evaluate_file` 与 CLI 新增 `--split dev|test`，
  加载后按 split 过滤；未指定时若数据集含 test 样本直接拒绝运行（test 封存闸门），
  非法 split 或过滤后为空也会提前失败；`--limit` 改为在 split 过滤后截断。
  实测 `--split dev` 得到 140 条（Clear 83 / Ambiguous 35 / Edge 22，
  global 113 / customer 27），与协议一致。新增 6 条单测，全量测试通过
### M0 计分切片（2026-12-08）

`EvalItem` 增加 `scope`，`summary.json` 新增
  `by_scope`（global / customer 分层）、`ambiguous_intent_hits`（命中另一条合法候选，
  只作观测、不改变 EX）与 `ex_rate_excluding_llm_errors`（参考值，主指标分母仍为总数）；
  新增 3 条单测，全量测试通过
### 评测续跑（2026-12-08）

`--resume` 配合 `--run-dir` 跳过 `items.jsonl` 中已完成的样本，
  续跑后 `summary.json` 按全量记录重算（`item_from_record`），避免基线分母少算；
  缺 `--run-dir`、`--no-save`、数据集 sha256 或 stage 不一致时拒绝续跑；
  同一目录非 `--resume` 重跑会报错，防止重复追加。新增 6 条单测，全量测试通过
### 运行目录命名与索引（2026-12-08）

run 目录改为
  `{时间}_{stage}_{split}{条数}_{模型}_{数据集短哈希}`（如 `…_m0_dev140_…_6873fa`），
  新增 `artifacts/runs/index.md` 自动维护每轮的 stage / split / 样本数 / 模型 / EX /
  执行率 / 状态，续跑与失败覆盖同一 run_id 行；历史目录保留旧命名。新增 4 条单测，
  全量测试通过
### 裁决层测试补强（2026-12-08）

比较器新增参数化边界表（NaN、bool / 数字 / 文本 /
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

## 原阶段清单与验收门（自 plan.md 迁入，2026-12-14）

#### 2.0 配置与协议冻结

- 冻结 M0 配置与计分口径（[M0 协议](../evaluations/m0-baseline.md)）

#### 2.1 dev 全量基线运行

- 全量 schema → SQL 生成 → 沙箱执行 → 记录；不做检索
- 跑满 dev 140，记录 EX、执行通过率与延迟

#### 2.2 基线报告

- 输出 baseline 报告：EX、执行通过率、P95 延迟、失败分布（按阶段 1 归因体系汇总）

**验收门 G2**
- dev 全量跑通，指标齐全
- 失败分布可直接回答"选错表/列、聚合维度错、口径错各占多少"

**易错点**
- 基线没跑满就开始调优 → 后续"提升"没有参照

