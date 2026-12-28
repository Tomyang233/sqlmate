# 阶段 5 · M3 自修复

[返回当前状态](../status.md)

阶段 5 已完成，包含阶段 5.0、阶段 5.1 与 M2+M3 组合冒烟，验收门 G5 通过。
dev 140 正式评测 EX 85.00% → 87.86%；修复触发 4 / 执行恢复 4 / EX 修复 3 / 退化 0。
test 继续封存。下一阶段为阶段 6 · M4 可视化 + 解释（lite），首步是优化流程。

本页从 2026-12-13 的状态页归档，保留阶段验收及同期配套整理记录。
以下工具路径、环境限制与测试结果描述各自检查时点，不代表已重新验证。

## 验收与配套整理记录

文件整理工具集中（2026-12-13）：
- 新增 `scripts/file_organization/`，集中标题读取、文档拆分与原模块搬迁工具；
  入口及完整操作流程见[文件整理脚本](../../scripts/file_organization/README.md)。
- 文档拆分支持预览、持久化计划、输入校验、链接与锚点更新、备份、失败回滚及 Markdown 记录；
  本次仅建设工具，未实际拆分架构文档。旧搬迁工具的模块入口已更新，搬迁行为保留。
- 单元测试 592 条通过，Pyright 0 errors / 0 warnings；测试覆盖过期计划、路径边界、
  链接迁移、重复标题、失败回滚及命令行完整流程。
- 全量测试在收集 3 个集成测试文件时仍因 `.env` 权限受阻，未取得新的集成测试通过结果；
  日志：`artifacts/checks/file-organization-pytest.log`。本次不涉及生成或评测行为，未运行 smoke。

澄清运行模块归并（2026-12-13，独立结构改动）：
- 使用 `scripts/relocate_modules.py` 先预览再 `--apply`，将澄清协议、检测、上下文、
  编排循环集中至 `agent/clarify/{protocol,detect,context,loop}.py`，同步所有调用方导入。
  评测模拟器、oracle 与适配保留在 `evaluation/clarify/`，共用状态/单轮执行仍在 `agent/`。
- 更新架构树与阶段 4 文档入口；架构文档已对照代码补齐 M3 / M2+M3 调用链，
  修正 gold/EX 边界、执行结果复用及样本级续跑说明。边界测试递归扫描 Agent 子目录，防止搬迁后漏检。
  四个搬迁模块去除 import 后的 AST 摘要与搬迁前一致，未修改行为、协议或版本号。
- 搬迁前后单测均为 557 条通过，Pyright 0 errors / 0 warnings。
  当前 Agent 环境全量测试仍在集成测试收集阶段因 `.env` 权限受阻；真实 smoke 未运行。
- 清单、预览/执行日志和全量测试受阻日志位于 `artifacts/checks/relocate-clarify*`。


自修复运行模块归并（2026-12-13，独立结构改动）：
- 用户确认搬迁前全量集成测试通过；Agent 复核搬迁前单测 557 条、Pyright 清零。
- 使用 `scripts/relocate_modules.py` 先预览再 `--apply`，将原 `agent/repair.py`
  与 `agent/repair_loop.py` 分别搬至 `agent/repair/protocol.py`、`agent/repair/loop.py`，
  自动生成包入口并更新调用方导入；同步更新边界测试中的文件路径和架构文档。
  评测适配仍在评测层，共用状态与单轮执行仍位于 `agent/`。
- 两个搬迁模块去除 import 后的 AST 摘要与搬迁前一致；未修改运行行为或版本号。
  搬迁后单测 557 条通过，Pyright 0 errors / 0 warnings。
- 当前 Agent 环境仍禁止读取 `.env`；搬迁后全量测试在集成测试收集阶段受阻，
  未重新取得集成测试或真实 smoke 结果。用户确认的通过结果只适用于搬迁前基线。
- 清单：`artifacts/checks/relocate-repair.json`；预览/执行日志：
  `artifacts/checks/relocate-repair-preview.log`、`artifacts/checks/relocate-repair-applied.log`；
  全量测试受阻日志：`artifacts/checks/relocate-repair-pytest.log`。


运行内核解耦与状态显式化（2026-12-13）：
- 新增 `agent.state`（Enum + dataclass、合法转移校验）、`agent.turn`（单轮生成/执行）、
  `agent.repair_loop`（有界修复）；评测侧保留 gold、EX、归因与记录适配。
- 澄清运行不再接收 gold，返回真实执行结果供评测侧判分，避免重复执行该轮 SQL。
  修复节点依据执行反馈停止和选答，不消费 gold/EX；原触发、次数上限和回退规则保留。
- `ClarificationContext` 只将当前歧义点、最新合法选项及其口径注入新 prompt；
  不接收历史对话、旧回答或候选 SQL。原问题/schema/身份/业务口径为独立输入。
- 运行结果暴露 `state_history`，各次调用互相隔离；状态轨迹尚未落盘，未新增跨节点暂停恢复。
  澄清循环/适配与修复循环版本升级至 v2，固定槽位协议仍为 v1；旧 run 不混合续跑。
- 目录搬迁未混入本轮；`detect.py` 对评测比较器的依赖仍待独立处理。
- 验证：557 条单测通过；补齐两个原有单测的配置/沙箱替身，单测不再读取真实 `.env`。
  全量 pytest 仍因 3 个集成测试收集时读取受保护 `.env` 而中断；真实 smoke 未运行，
  不宣称 EX 无退化。环境无 uv，使用现有 `.venv/bin/` 工具。
- Pyright 0 errors / 0 warnings；变异检查对 `clarify_eval.py` / `single_case.py` 使用
  默认算子采样 30/177 个变异体，首轮 21/30 杀灭，补充身份、归因、耗时和截断边界断言后
  30/30 杀灭、0 存活、0 failure-path gaps；不表示未采样变异体已验证。
  为避免复制 `.env` 和工作区递归，只在临时源码/单测副本运行：
  `testteeth run sqlmate/evaluation/clarify/clarify_eval.py sqlmate/evaluation/single_case.py
  --pytest-args "tests/unit/test_clarify_eval.py tests/unit/test_runner.py tests/unit/test_repair.py"
  --workers 4 --max-mutants 30`；临时目录与副本分开。
  报告：`artifacts/checks/state-decoupling-mutation.json`，全量测试受阻日志：
  `artifacts/checks/state-decoupling-pytest.log`。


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
  全量 pytest 全绿；Pyright 本轮 0 新增错误（详见下文「归档时的问题与验证限制」第 2 项）。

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

## 归档时的问题与验证限制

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

## 文档整理记录

2026-12-13：精简文件整理脚本 README，将拆分清单、预览、应用、验证及限制说明迁至
[文档拆分指南](../../scripts/file_organization/document-splitting.md)；入口保留常用命令与原章节锚点。
仅整理文档，未修改代码或评测口径。

2026-12-13：将架构文档拆为总览、[Agent 运行流程](../architecture/agent-flow.md)与
[架构契约与运行约束](../architecture/contracts.md)，按当前运行内核补充澄清/回退/组合修复
及有界修复流程图；更新入站章节链接。拆分快照验证通过，后续流程图补充另做链接校验；
仅修改文档，未运行模型评测或封存 test 集。后续将子文档集中至 `docs/architecture/`，移除架构拆分清单与迁移记录，直接维护文档。

## M2+M3 组合 dev140（2026-12-13）

在冻结的检测 v2 + 澄清编排之上只把 `--repair` 从关改为开；实验卡见
[`artifacts/m2/experiment_card_v2_combined.json`](../../artifacts/m2/experiment_card_v2_combined.json)。

- 结果：127/140（90.71%），Ambiguous 27/35，执行通过率 100%；
  对照 M2 v2 的 128/140、Ambiguous 30/35，净增 -1（噪声带 2.14pp，判定噪声）。
- 修复只在澄清终态执行失败时触发，共 3 条（clear_024 / clear_097 / clear_106），
  其中 2 条恢复执行并转为 EX，1 条执行恢复但结果仍不一致；`final_turn` 与
  repair attempts 追加关系正常，M2 检测 / oracle 元数据未被覆盖。
- 运行中 5 条网关限流记录剔除后续跑，均通过；最终无 `llm_error`。
  run：`20261213T210107_m2m3_dev140_deepseek-v4-flash-0731-w8a8_6873fa`。
- 结论：组合没有带来可归因的增益，成本与延迟更高；不设为默认。M2 v2 保持独立可用，
  M3 仍按阶段 5 的单独结论使用。

## 原阶段清单与验收门（自 plan.md 迁入，2026-12-14）

**决策依据**：沿用 `P3 → P5` 单变量路径，以 A1.1 为对照，M2+M3 组合另行验证。
A1.1 的 dev Edge 22 条无首轮执行失败，全量仅 5 条且均来自 Clear，因此 G5 不以
Edge-30 或 `expected_error_hit` 为效果门槛；小样本只报告案例与方向。

#### 5.0 错误回灌与重试

- 冻结实验卡与 `--repair` 开关：模型、seed=42、temperature=0、thinking off、dev 140、业务口径 v2 不变；`max_repairs=2`，版本与 prompt hash 落盘并参与续跑校验
- 仅首轮沙箱执行失败触发；回灌原问题、原生成上下文、失败 SQL 与结构化错误，排除生成 / gold / 语义失败
- 执行成功、SQL 重复、达到上限或生成异常即停；成功则采用，否则回退首轮，EX 不参与终止或选答
- `attempts` 追加修复轮，记录错误码转移、停止原因与分层成本；覆盖触发、早停、回退、续跑及无泄漏测试

#### 5.1 误差分析矩阵

- 汇总修复触发数、执行恢复数、EX 修复数与停止原因，产出「首轮错误码 × 修复结果」矩阵及成本（`summary.repair`，`report_run.py` 渲染）
- 5 条 dev 失败回放：`artifacts/m3/replay_20261212T164503.json`，触发 5 / 恢复 5 / EX 修复 4 / 退化 0（clear_097 为执行恢复但 EX 未修复的典型）
- fast=40 集成回归：`20261212T164520_m3_dev40_...`，触发 3 / 恢复 2 / EX 修复 1 / 退化 0；与 A1.1 同 40 条配对，首轮持平 33=33、终态 34（修复净 +1），无修复致退化
- dev 140 正式运行：`20261212T165803_m3_dev140_...`，与 A1.1 配对 EX 85.00% → 87.86%（+2.86pp，信号），
  触发 4 / 恢复 4 / EX 修复 3 / 退化 0，执行通过率 100%
- G5 后再做 M2+M3 组合冒烟，不纳入 M3 单变量收益：`20261212T190749_m2m3_dev40_...`（fast=40，
  `--clarify --repair`），链路通、终态与 final_turn 对齐、M2 元数据未被覆盖；M3 触发 3 / 恢复 3 /
  EX 修复 2，唯一退化由 M2 澄清引入（`ambiguous_013`，`repair.triggered=False`）

**验收门 G5**
- 冻结的 5 条失败回放至少 1 条经错误回灌转为 `EX=true`；正式 run 每次触发都有完整轨迹，首轮 `正确 → 失败` 为 0
- 相对 A1.1 无无法解释的系统性退化；每题修复轮 ≤ 2，无死循环、无静默额外重试
- 矩阵分母固定为实际首轮执行失败数；执行恢复与 EX 修复分列，`n<10` 标记样本不足，零分母比率输出 `null`
- 测试与 Pyright 全绿，汇总改动完成变异检查及负向用例；无 `gold_error`、不使用 test、所有 SQL 仍走沙箱与统一比较器

**易错点**
- 用 Edge 总量或 `expected_error_hit` 当修复分母 → 指标失真
- 回灌 gold、`expected_error`、语义归因或按 EX 选答 → 答案泄漏
- 修复可执行但语义错误的 SQL → 越出 M3 边界，且可能越修越错
- 把跨 run 的全部差异都归给修复 → 忽略模型非确定性，必须看修复轨迹归因

执行细节：[自修复协议与运行入口](../plans/stage-5-repair.md)。

## 评测限流记录

- [已验] dev 140 与组合 run 分别有 9 / 5 条 `llm_error`，剔除失败记录后用 `--resume` 复跑。test 本次 `llm_error` 为 0，未续跑。执行错误样本较少，修复率仅报告方向；P95 受网关延迟尖峰影响，需更多样本判断。
