# 随机抽查记录

记录代码走查、随机抽查和临时验证中发现的问题。目标是把一次性发现沉淀成可复用的检查项，避免同类问题重复出现。

后续开始使用变异测试工具testteeth，代码层面的错误由工具检查，更多的错误可能更偏向前期决策不足带来的功能偏差，后期本页更新偏少。

详细记录存放在 [spotchecks/](spotchecks/)；本页保留记录约定与总索引。SC-011 的分诊记录与四组规则草案分开维护，入口见下方索引。

## 约定

- 每条记录一个编号：`SC-001`、`SC-002`……只追加，不重排、不复用。
- 详细记录写入 `spotchecks/sc-NNN.md`，本页同步登记链接、日期、问题和状态。
- 单条记录含多个独立长篇主题时，保留编号主文件作为入口，专题文件使用同一编号前缀，并提供返回主记录的链接。
- 状态取值：`待处理` / `已修复` / `不修`（不修需写明原因）
- 修复后补充“复查结论”，保留原始现象，不覆盖历史
- 只记录有代表性的问题，不记录纯风格偏好

## 索引

“位置”为发现问题时的代码路径与行号，保留用于追溯，不保证与当前代码布局一致；修复和复查详情见对应记录。

| 编号 | 日期 | 位置 | 问题 | 状态 |
|---|---|---|---|---|
| [SC-001](spotchecks/sc-001.md) | 2026-12-05 | `tests/unit/test_eval_artifacts.py:115` | usage 断言只检查 total_tokens，注释掉 output_tokens 仍通过 | 已修复 |
| [SC-002](spotchecks/sc-002.md) | 2026-12-05 | `sqlmate/evaluation/dataset.py:162,171,176` | 三类样本的互斥字段校验分支只有一条有测试 | 已修复 |
| [SC-003](spotchecks/sc-003.md) | 2026-12-05 | `sqlmate/evaluation/runner.py:263-271` | evaluate_file 编排层无测试，注释掉 split=split 仍通过 | 已修复 |
| [SC-004](spotchecks/sc-004.md) | 2026-12-05 | `sqlmate/evaluation/runner.py:93-98` | `_cached_execute` 只覆盖未命中分支，缓存复用无断言 | 已修复 |
| [SC-005](spotchecks/sc-005.md) | 2026-12-05 | `sqlmate/evaluation/runner.py:424-431` | `summarize` 的失败类型与归因聚合完全未测 | 已修复 |
| [SC-006](spotchecks/sc-006.md) | 2026-12-05 | `sqlmate/evaluation/attribution.py:240,328` | `NOT IN` 被归一成 `IN`；解析失败的 SQL 被误归为选表错 | 已修复 |
| [SC-007](spotchecks/sc-007.md) | 2026-12-05 | `sqlmate/evaluation/runner.py:174,345` | 轮次编号与 `attempt_count` 只在单轮 happy path 下验证，LLM 失败分支未测 | 已修复 |
| [SC-008](spotchecks/sc-008.md) | 2026-12-05 | `sqlmate/evaluation/attribution.py`（`_predicates` / `extract_features` 的 time 扫描 / `_attribute_features`） | `time_predicates` 文本比较把语义等价的时间谓词与无害 `IS NOT NULL` 当差异，`wrong_time_basis` 抢先命中掩盖 `wrong_filter` | 已修复 |
| [SC-009](spotchecks/sc-009.md) | 2026-12-05 | `sqlmate/evaluation/attribution.py`（`_table_diff_is_root_cause` / `_attribute_features`） | `wrong_table` 只看表集合是否相同且优先级最高，多 join 做过滤 / 多输出列 / 换金额口径被一概标为 `wrong_table`，掩盖真实根因 | 已修复 |
| [SC-010](spotchecks/sc-010.md) | 2026-12-07 | `data/eval/gold.json` 的 `question` 字段 | 普通用户题干直接出现表名、列名和输出别名，把物理存储结构当作用户已知信息，泄露 schema 并削弱业务语义考察 | 待处理 |
| [SC-011](spotchecks/sc-011.md) | 2026-12-09 | M0 run 的 33 条 dev 失败 | 自动归因标签不能直接等同于优化阶段，需要逐题业务分诊 | 待处理 |
| [SC-012](spotchecks/sc-012.md) | 2026-12-24 | `db/migration-test/evaluate_memory_pair.py:116-120,187-188` | 删除首会话初态或 gold 完整性校验的变异体仍能通过配对回归 | 已修复 |
| [SC-013](spotchecks/sc-013.md) | 2026-12-24 | D22「本人订单」模板及 v2.3.2 常用客户验收 | 模板只有时间范围选项，无法验证常用客户的默认采纳与选项排序 | 已修复 |
