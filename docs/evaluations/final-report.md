# 最终评测报告（阶段 8.0）

[返回评测协议](../evaluation.md)

本页只汇总冻结版本的结果；数字全部由 `scripts/report_run.py` 与 `scripts/compare_runs.py`
从 `artifacts/runs/` 生成，不手抄。test 集只在冻结后运行一次，跑完封存，未参与任何调参。

## 结论摘要

- **test 67 条**：EX 57/67 = **85.07%**（95% bootstrap CI 76.12%–92.54%），执行率 98.51%，
  `llm_error` / `gold_error` 均为 0；首轮 76.12% → 终态 85.07%（澄清救回 6 条、无退化）。
- **dev 140 最终配置（M2+M3）**：EX 127/140 = **90.71%**，相对 A0 76.43% 提升 **+14.28pp**
  （配对 bootstrap 95% CI +7.86pp–+20.71pp）。
- **编排收益**：test 追问 6 条全部命中 gold 意图（fail→pass 6、pass→fail 0）；
  自修复触发 3 条、恢复 2 条、退化 0 条，样本量不足 10，只报方向。
- **ablation 边界**：A2（Schema 检索）与 A3（few-shot）**未做**，不作 0 或「无提升」解读。

## 冻结版本与产物

| 项 | 值 |
| --- | --- |
| 代码 | tag `v1.0-final` / commit `36550ca`（相对 `4d5a17f` 仅文档改动） |
| 数据集 | `data/eval/gold.json` sha256 `6873fa835e7557c60e8d276d8ab89fc901f0c1e16fe07cbca0d637b01c0fbb4a` |
| 切分 | dev 140 / test 67（复用同一数据集文件，split 字段过滤） |
| 模型 | `DeepSeek-V4-Flash-0731-W8A8`，`seed=42`、`temperature=0`、thinking 关闭（chat_template） |
| 口径 | `business_semantics` v2，hash `30879f8f…` |
| prompt / schema | system prompt `58f0a64e…`、schema `0550cea3…` |
| 数据库快照 | `data/manifest.md` sha256 `e12b8595…`，沙箱 `olist_ro`、`statement_timeout=5000ms`、`max_rows=1000` |
| test 运行 | `20261218T212241_m6_test67_deepseek-v4-flash-0731-w8a8_6873fa` |
| dev 运行 | A0 `20261208T193512_dev_…`、A1 `20261209T171704_m1_dev140_…`、M2 `20261213T203836_m2_dev140_…`、M3 `20261212T165803_m3_dev140_…`、M2+M3 `20261213T210107_m2m3_dev140_…` |

## 主结果

| 组（split） | 配置 | EX | 执行率 | tokens 合计 | 平均 / P95 延迟 | llm_error |
| --- | --- | ---: | ---: | ---: | --- | ---: |
| A0（dev 140） | 单轮基线 | 107/140 = 76.43% | 97.86% | 221,166 | 11.70s / 62.12s | 0 |
| A1（dev 140） | +业务口径 v2 | 119/140 = 85.00% | 96.43% | 330,337 | 7.22s / 30.77s | 0 |
| M2 v2（dev 140） | +口径 +澄清 | 128/140 = 91.43% | 97.86% | 368,403 | 2.82s / 13.14s | 0 |
| M3（dev 140） | +口径 +自修复 | 123/140 = 87.86% | 100.00% | 344,562 | 6.46s / 42.21s | 0 |
| M2+M3（dev 140） | +口径 +澄清 +自修复 | 127/140 = 90.71% | 100.00% | 374,816 | 4.97s / 30.48s | 0 |
| **M2+M3（test 67）** | 最终交付配置 | **57/67 = 85.07%** | **98.51%** | 182,634 | 5.78s / 25.55s | 0 |

test 的单点不确定性：总体 95% CI **76.12%–92.54%**，噪声带 4.48pp（`3/n`）。
延迟只计 LLM 调用，受网关排队影响，P95 波动大，仅作量级参考。

## 分层结果

### test 67（最终配置）

| 切片 | n | EX | 95% CI | 噪声带 |
| --- | ---: | ---: | --- | ---: |
| 总体 | 67 | 85.07% | 76.12%–92.54% | 4.48pp |
| clear | 44 | 90.91% | 81.82%–97.73% | 6.82pp |
| ambiguous | 15 | 86.67% | 66.67%–100.00% | 20.00pp |
| edge | 8 | 50.00% | 12.50%–87.50% | 37.50pp |
| scope=global | 47 | 87.23% | 76.60%–95.74% | 6.38pp |
| scope=customer | 20 | 80.00% | 60.00%–95.00% | 15.00pp |
| simple / medium / hard | 20 / 31 / 16 | 100.00% / 80.65% / 75.00% | — | 15.00 / 9.68 / 18.75pp |

edge 与各小切片的区间很宽（8–15 条），单独看某一切片的涨跌不构成结论。

### dev 140（各组对照）

| 组 | clear 83 | ambiguous 35 | edge 22 | 合计 140 |
| --- | ---: | ---: | ---: | ---: |
| A0 | 74 | 16 | 17 | 107（76.43%） |
| A1 | 76 | 23 | 20 | 119（85.00%） |
| M2 v2 | 78 | 30 | 20 | 128（91.43%） |
| M3 | 81 | 21 | 21 | 123（87.86%） |
| M2+M3 | 80 | 27 | 20 | 127（90.71%） |

dev 的 scope 分层（M2+M3）：global 105/113 = 92.92%，customer 22/27 = 81.48%。

## Ablation（dev 140，均与 A0 逐题配对）

| 组 | EX | Δ vs A0 | 配对 bootstrap 95% CI | 失败 → 正确 / 正确 → 失败 |
| --- | ---: | ---: | --- | ---: |
| A1（+口径） | 85.00% | +8.57pp | +2.14pp–+15.00pp | 17 / 5 |
| M2 v2（+口径 +澄清） | 91.43% | +15.00pp | +8.57pp–+22.14pp | 24 / 3 |
| M3（+口径 +自修复） | 87.86% | +11.43pp | +6.43pp–+16.43pp | 16 / 0 |
| M2+M3（最终） | 90.71% | +14.28pp | +7.86pp–+20.71pp | 22 / 2 |

- **A2（Schema 检索）未做**：A1 之后剩余失败中没有经复核可由选表 / 选列 / join 检索解决的根因。
- **A3（few-shot）未做**：仅作为可选增量实验存在，未启用。
- 配对校验：数据集 hash、模型、seed、温度、快照、schema / prompt hash 一致，仅 stage 不同；
  `compare_runs.py` 校验不通过时只报不可配对原因，不出差值。

## 编排收益

| 指标 | dev 140（M2+M3） | test 67 |
| --- | ---: | ---: |
| 澄清：检测命中 / 分歧 | 140 / 25 | 67 / 11 |
| 澄清：实际追问 / 平均轮数（全体 / 追问） | 15 / 1.14 / 2.00 | 6 / 1.13 / 2.00 |
| 澄清：oracle matched / wrong_slot | 15 / 10 | 6 / 5 |
| 澄清：失败 → 正确 / 正确 → 失败 | 8 / 0 | 6 / 0 |
| 修复：触发 / 恢复 / 退化 | 3 / 3 / 0 | 3 / 2 / 0 |
| 修复：执行恢复率（分母为首轮失败样本） | 100.00%（3/3） | 66.67%（2/3） |
| 修复：首轮错误码分布 | table_not_found / undefined_function / execution_error | 同左（各 1 条） |

澄清收益的分母是实际追问条数（test 6 条、dev 15 条）；修复率分母是首轮执行失败样本数，
test / dev 都只有 3 条，标 `insufficient_sample`，只报方向不报显著性。

## 误差矩阵（首轮归因 × 分层，含被编排救回的样本）

test 67：

| 归因标签 | clear | ambiguous | edge | 合计 |
| --- | ---: | ---: | ---: | ---: |
| ambiguous_intent | 0 | 4 | 0 | 4 |
| wrong_join_path | 2 | 0 | 1 | 3 |
| wrong_time_basis | 1 | 2 | 0 | 3 |
| wrong_aggregation_grain | 1 | 0 | 1 | 2 |
| wrong_filter | 0 | 0 | 1 | 1 |
| table_not_found | 1 | 0 | 0 | 1 |
| undefined_function | 1 | 0 | 0 | 1 |
| execution_error | 0 | 0 | 1 | 1 |
| 合计 | 6 | 6 | 4 | 16 |

首轮归因共 16 条 = 最终失败 10 条 + 被澄清 / 修复救回 6 条；最终失败中语义 9 条、执行 1 条。

dev 140（M2+M3）：

| 归因标签 | clear | ambiguous | edge | 合计 |
| --- | ---: | ---: | ---: | ---: |
| ambiguous_intent | 0 | 9 | 0 | 9 |
| wrong_join_path | 1 | 2 | 1 | 4 |
| wrong_time_basis | 1 | 1 | 0 | 2 |
| wrong_aggregation_grain | 0 | 1 | 1 | 2 |
| wrong_filter | 0 | 1 | 0 | 1 |
| column_not_found | 2 | 0 | 0 | 2 |
| table_not_found | 1 | 0 | 0 | 1 |
| 合计 | 5 | 14 | 2 | 21 |

首轮 21 条 = 最终失败 13 条 + 救回 8 条。语义失败 18 条，`unknown_semantic` 0 条。

## 方法与不确定性口径

- **单 run 区间**：对逐题 EX 做百分位 bootstrap，`seed=42`、1000 次；
  `scripts/report_run.py <run_dir> --ci` 生成（只读计算，不参与生成与计分）。
- **跨 run 差值**：`scripts/compare_runs.py <baseline> <candidate> --seed 42 --resamples 2000`，
  逐题配对重采样；配置不一致只报不可配对原因。
- **噪声带**：小切片用 `3/n × 100`（pp），落在带内的变化不进归因会。
- **零分母**：比率分母为 0 写 `null` / `—`；样本量 < 10 标 `insufficient_sample`。
- 主指标分母固定为样本总数；`llm_error` 为 0，排除 LLM 错误的参考 EX 与主指标相同。

## 复现

```bash
# 1. 冻结版本
git checkout v1.0-final

# 2. test 只跑一次（产物落到 artifacts/runs/<run_id>/）
uv run python -m sqlmate.evaluation.cli --file data/eval/gold.json --split test --stage m6 \
    --business-semantics --clarify --repair

# 3. 单 run 报告（含 95% bootstrap 区间）
uv run python scripts/report_run.py artifacts/runs/<run_id> --ci

# 4. 与 A0 配对比较（ablation）
uv run python scripts/compare_runs.py artifacts/runs/20261208T193512_dev_deepseek-v4-flash-0731-w8a8_6873fa \
    artifacts/runs/20261213T210107_m2m3_dev140_deepseek-v4-flash-0731-w8a8_6873fa --seed 42 --resamples 2000
```

test 已封存：上述第 2 步不再重跑，后续改动一律视为新实验。

## 限制

- test 只运行一次，没有第二次独立验证；任何 prompt / 口径 / 检测修复阈值 / 计分改动都不再有 test 估计。
- 检测触发 11 条分歧中 5 条因槽位与 gold 标注不一致而降级回退，test 上的澄清收益被低估。
- 自修复在 test / dev 各只触发 3 条，修复率不具备统计意义。
- 单一模型、单一网关、单机运行；延迟与 token 受网关排队影响，不构成线上容量结论。
- 演示裁剪库不参与任何 EX 结论；本报告所有数字来自全量快照。
- `report_run.py --ci` 在 test 跑完后加入，只读 `items.jsonl` 做重采样，不改生成、检测、修复与计分代码；
  冻结项的 schema / prompt hash 与运行产物一致。
