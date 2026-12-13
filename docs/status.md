# 当前状态

> 更新于 2026-12-13。只保留当前结论、阻塞和下一步；执行经过见阶段历史。

## 当前事项

阶段 0–4 主路径完成。阶段 5 · M3 自修复已完成 5.0 与 5.1，dev 140 正式 run 已跑并
通过验收门 G5（EX 85.00% → 87.86%，信号；修复触发 4 / 恢复 4 / EX 修复 3 / 退化 0）。
test 继续封存，尚未进入最终评测。阶段 3 的 A2 未触发、A3 未启用，不阻塞收尾。

## 下一步

1. 阶段 5（M3）全部完成：5.0、5.1 的矩阵 / 回放 / fast / dev 140 与 M2+M3 组合冒烟均已完成，
   结论见「最近验收」。runner 已放开 `--clarify --repair` 组合，编排在 runner 层（澄清终态后追加 M3）。
2. 独立处理运行时 gold/EX 依赖、比较器归属；Pyright 既有错误已清理。
3. 低优先：按需补归因模块 `_parse` / `_normalize` 异常分支及
   `_has_temporal_literal`、`_trunc_info` 的负向用例，不追求杀死等价变异；
   引入口径后的 `ambiguous_005/006` 标签可继续精化。

## 最近验收

M2+M3 组合冒烟完成（run `20261212T190749_m2m3_dev40_...`，fast=40，`--clarify --repair`）：
- 实现：runner 放开 `clarify + repair` 硬闸门；组合编排放在 runner 层（澄清终态写回后调
  `single_case.repair_after_clarify`），`clarify_eval` 不反向依赖 `single_case`（架构边界测试保持通过）。
  仅在「被采用的澄清轮本身沙箱执行失败」时触发修复，生成异常与语义错误不触发；
  修复轮追加在澄清 attempts 之后，`final_turn` 指向实际采用轮，续跑按同一轮还原。
- 结果：EX 31/40（首轮 30 → 终态 31）；M3 触发 3 / 恢复 3 / EX 修复 2，全部 `recovered`；
  M2 检测 40、分歧 4、实际追问 3、降级 1。
- 一致性：40 条 `final` 与 `attempts[final_turn-1]` 全部对齐，attempt 编号连续，M2 元数据未被 M3 覆盖。
- 唯一「首轮正确→终态失败」为 `ambiguous_013`：`repair.triggered=False`、`clarify.final_turn=2`，
  属 M2 澄清退化（与阶段 4 已知的 ambiguous 退化一致），**非 M3 越界**。
  组合 run 的 `transitions` / `repair.regressed` 会把 M2 与 M3 的变化混在一起，
  逐层归因只读 attempts，组合结果不用于宣称 M3 单变量收益。
- 成本：tokens 修复轮 11198、延迟 7.62s；澄清检测 100808 tokens。
- 质量门：新增组合路径 4 条单测与 runner 组合分发测试，全量 pytest 全绿，Pyright 0 新增错误。

M3 阶段 5.1 完成，验收门 G5 通过（run `20261212T165803_m3_dev140_deepseek-v4-flash-0731-w8a8_6873fa`）：
- dev 140 配对 A1.1：EX **119 → 123（85.00% → 87.86%，+2.86pp，超出 2.14pp 噪声带 → 信号）**，
  执行通过率 96.43% → 100.00%；bootstrap 95% CI `[-0.71pp, +7.14pp]`。
- 修复矩阵：触发 4 / 执行恢复 4 / EX 修复 3 / **退化 0**；执行恢复率 100%、EX 修复率 75%；
  停止原因全部 `recovered`，每题修复轮 1–2（≤ 上限 2），无死循环、无静默重试。
  `by_error`：`table_not_found` 2/2/2（100%），`column_not_found` 2/2/1（50%）；`n<10` 均标记样本不足。
- 逐题：修复直接转对 `clear_024`、`clear_106`，`clear_066` 首轮表名失败经修复保持通过，
  `clear_097` 执行恢复但 EX 未修复（矩阵分列口径的典型）。其余 `失败 → 正确` 的
  `clear_028/064/121`、`edge_027` 来自首轮模型非确定性，不计入修复收益。
- `正确 → 失败` 2 条（`ambiguous_013`、`ambiguous_025`）：均 `triggered=False`、仅 1 次尝试、
  首轮归因 `ambiguous_intent`，属首轮模型/语义差异，**非修复致退化**，与 `repair.regressed=0` 一致。
- 成本：输入 tokens 318190 → 331542（+4.2%），修复轮 13352 in / 1061 out、96.56s；
  P95 延迟 30.77s → 42.21s（4 条触发样本的长尾）。
- 5 条回放（`artifacts/m3/replay_20261212T164503.json`）：触发 5 / 恢复 5 / EX 修复 4 / 退化 0。
  fast=40（`20261212T164520_m3_dev40_...`）：触发 3 / 恢复 2 / EX 修复 1 / 退化 0，`ex_first 33 → 34`。
- 质量门：`summary.repair` 变异检查 `_repair_stats` / `_rate` 100% 杀灭（51/51），新增单测 15 条，
  全量 pytest 全绿；Pyright 本轮 0 新增错误（详见已知问题 2）。

新增通用模块搬迁工具 `scripts/relocate_modules.py`：JSON 路径清单、默认 diff 预览、
`--apply` 执行，更新普通模块的绝对 / 相对导入；遇到覆盖、特殊引用等情况停止。
只扫描 `sqlmate/`、`tests/`、`scripts/`，不自动提取函数，不搬迁现有 M3 代码。
工具专项测试 9 条通过。当前执行环境未提供 `uv`，使用 `.venv/bin/python -m pytest`；
全量测试因集成测试收集时无法访问受保护的 `.env` 而中止，未取得全量通过结论。

M3 阶段 5.0 轨迹检查点完成：在配置、回灌与循环终止/选答之上，`attempts` 已追加修复轮，
每题落盘 `repair={triggered, repair_count, stop_reason, initial_error_code, recovered,
ex_repaired, tokens{first,repair,total}, latency_s{first,repair,total}}`，错误码转移读 attempts；
续跑经 `item_from_record` 还原后与一次性汇总完全一致。全量测试 525 条通过，默认 repair 关闭
smoke 10/10（run `20261212T154815_diag_all10_deepseek-v4-flash-0731-w8a8_b68e35`），repair 开启
smoke 10/10（run `20261212T160711_m3_all10_deepseek-v4-flash-0731-w8a8_b68e35`，10 条均未触发）。
`summary.repair` 汇总矩阵与失败回放已在阶段 5.1 接入（见上）。

M2 模拟器 v2 对 `wrong_slot` 弃权，不覆盖首轮终态；复评 G4 七门通过。
完整指标、run ID、退化和成本见 [阶段 4 修复复评](history/stage_4.md#阶段-4--m2-g4-修复复评2026-12-12)。
这是验收结论，不表示 CLI 默认开关已修改；运行参数见 [澄清执行入口](plans/stage-4-clarification.md)。

## 已知问题

1. edge 集的执行错误陷阱对当前模型 0/10 命中，命中率**不作为 edge 的通过指标**；
   A1.1 dev Edge 22 条无首轮执行失败，全量 5 条自然失败均来自 Clear。M3 按实际失败样本计修复率，
   `n<10` 只报方向，不通过改题库或搬入语义陷阱补样本。
2. Pyright 已清零（2026-12-13）：AST 导入节点位置显式收窄并断言结束位置非空；
   跨模块共用函数改为公开名称，runner 使用已有 `records.to_record` 入口；未放宽检查规则。
   `.venv/bin/pyright`：0 errors / 0 warnings；单测 532 passed，另 2 条因读取受保护
   `.env` 失败（排除这两条后 532 passed / 2 deselected）。全量 pytest 在 3 个集成测试
   收集阶段因同一权限限制中断；smoke 依赖该配置，未运行，不能确认 EX 无退化。
   已尝试对 `summary.py` 采样 20 个变异体（runner / evaluation_summary 单测），
   testteeth 在复制工作区时因 `.env` 权限与临时目录递归复制失败，未产出变异分数。
   当前环境无 `uv`，检查均使用现有 `.venv/bin/` 工具；未修改配置权限。
3. 网关延迟尖峰可能影响 P95，需要更多样本才能判断分布
4. `db/init/04_roles.sql` 使用占位密码创建 `olist_ro`；`docker compose down -v`
   重建后需把该账号密码同步为 `.env` 中 `SQLMATE_DSN` 的密码，否则 sandbox 会报
   password authentication failed

## 历史与协议入口

- 历史：[阶段 0](history/stage_0.md) · [阶段 1](history/stage_1.md) ·
  [阶段 2](history/stage_2.md) · [阶段 3](history/stage_3.md) · [阶段 4](history/stage_4.md)
- 规则与命令：[评测协议](evaluation.md) · [数据与数据库](data.md)
- 最近经过：[测试审计](history/stage_4.md#解耦前测试审计2026-12-12) ·
  [文档维护](history/stage_4.md#文档维护2026-12-12)

## 最近结构调整

2026-12-12：runner 拆为 results / single_case / records / summary，保留批量调度与公共导入兼容；
474 passed、19 skipped；真实 smoke 因凭据缺失受阻，详见 [runner 解耦记录](history/stage_4.md#runner-职责解耦2026-12-12)。
