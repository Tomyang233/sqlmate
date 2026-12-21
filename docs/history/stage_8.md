# 阶段 8 · M6 收口

[返回当前状态](../status.md) · [阶段计划](../plan.md) · [最终评测报告](../evaluations/final-report.md)

阶段 8 已完成，G8 五条验收条件于 2026-12-20 复核通过。本页汇总归档前状态页记录，归档时沿用留存结果。

## 8.0 最终评测

[已验] 阶段 8.1 · 交付验收（G8 已达成，2026-12-20）。冻结版本 tag `v1.0-final` / commit `3579167`
（历史重写前为 `36550ca`；相对 `a79ea99` 仅文档改动，`sqlmate/`、`scripts/`、`data/` 零变更）；test 67 条于 2026-12-18
只跑一次：EX 57/67 = 85.07%（95% bootstrap 76.12%–92.54%），执行率 98.51%，
`llm_error` 0、`gold_error` 0，未续跑、未重跑。分层：clear 40/44、ambiguous 13/15、edge 4/8；
首轮 EX 76.12% → 终态 85.07%（追问 6 条，修复触发 3 / 恢复 2 / 退化 0）。产物
`artifacts/runs/20261218T212241_m6_test67_deepseek-v4-flash-0731-w8a8_6873fa/`，
报告见 [最终评测报告](../evaluations/final-report.md)（ablation 只列A0 基线与实际运行的四个对照组，A2 / A3 标「未做」）。

阶段 0–7 已收口，G1–G7 全部达成（演示录屏 2026-12-17 完成，文件不入仓库）；
阶段 7 的执行记录见 [阶段 7 历史](stage_7.md)。test 已按冻结版本跑过并封存，
不再用于任何选择或调参。dev 140 对照仍在：A0 76.43%、A1 85.00%、M2 v2 91.43%、
M3 87.86%、M2+M3 90.71%；报告统一用 `scripts/report_run.py`（单 run，`--ci` 给单 run 区间）与
`scripts/compare_runs.py`（逐题配对、噪声带、bootstrap `seed=42`）生成，不手抄数字。

## 8.1 交付材料

[已验] 2026-12-19 已用留存产物复算 6 个 run 与 4 组 dev 配对比较，test 未重跑。README
已有录屏 Release 地址。2026-12-20 已处理 G8 的两处硬伤、完成历史重写后的重新推送，
并按 G8 逐条复核交付物（结论：五条全部达成）：

1. [已验] **公网交付（已完成）**：录屏资产 200（5,589,935 字节），画面无凭据与 test 样本；
   证据页 `sqlmate-evidence.pages.dev` 可访问，`/evidence/index.json` 只有 4 个 dev run（n=140），
   无 `test` 字样。快照生成于 2026-12-18 20:47，早于 test 运行，dev 数字此后未重跑。
2. [已验] **仓库公开边界（已完成）**：`data/eval/gold.json` 已拆为公开 `data/eval/dev.json`（140 条）
   与仓库外私有 `test.json`（67 条，`/home/yyy/apps/sqlmate-private/`，含原始快照与历史 bundle 备份）；
   `.gitignore` 增加 `data/eval/test*.json` 兜底。已用 `git filter-repo` 从全部历史版本过滤 test 条目
   并统一改名为 `dev.json`（23 个提交、作者与日期均保留；全历史检索 test 题干 0/67 命中）。
   hash 映射：`36550ca→3579167`、`4d5a17f→a79ea99`、`005142d→96d4e81`、`55889a5→22dd2fd`。
   已推送到 `https://github.com/Tomyang233/sqlmate`（tag `v1.0-final` → `3579167`），
   旧仓库改名 `sqlmate-legacy` 并转私有（匿名访问 404）；推送后用镜像克隆复核：全历史无 test 条目，
   根目录只有 `.env.example`，`data/eval/` 仅 dev / smoke 与客户池文件。
3. [已验] **复算产物与区间（已完成）**：`report_run.py --ci` 现覆盖 EX、执行率与延迟（均值 / P50 / P95）
   的 95% bootstrap，并从 `items.jsonl` 与 `summary.json` 互校；`compare_runs.py` 新增
   `--dataset-content-sha256`，用于数据集重打包后的跨版本配对，报告头会写明迁移声明。
   对外入口已补齐：Release 资产 `artifacts-dev-v1`（386,008 字节，sha256 `77993c7d…b4eb`）含
   5 个 dev run 的完整记录，README 与
   [最终评测报告](../evaluations/final-report.md#复算已有产物) 给出下载、解压与复算命令；
   解压后跑 `report_run.py --ci` 已实测复现 A0 的 EX 76.43%、执行率 97.86%、延迟 11.70s/62.12s。
   test 逐题记录仍只在授权环境，不随包分发。

## 已知边界

- [妥协] test 67 失败 10 条以语义为主（wrong_join_path 3、wrong_time_basis 2、
  wrong_aggregation_grain 2、wrong_filter 1、ambiguous_intent 1），执行错误 1 条
  （1 条 edge 样本期望 `syntax_error`、实得 `execution_error`）；检测触发 11 条分歧中
  6 条追问（oracle 判 matched）、5 条因槽位与 gold 标注不一致降级回退。
- [已验] test 已封存，逐题产物留在授权环境。
