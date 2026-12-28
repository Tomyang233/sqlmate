# 阶段 4 · M2 澄清编排

[返回当前状态](../status.md) · [阶段计划](../plan.md)

本页保留该阶段的历史执行与验证记录；当前问题与下一步以状态首页为准。

## 已完成记录

### 架构文档同步（2026-12-10）

按当前代码更新 `docs/architecture.md`，
  补齐 evaluation 子包、单轮 / 澄清调用链、标注隔离、首轮归因与 final_turn 契约、
  产物与续跑边界；明确阶段 4.3.4 专项统计及检索、自修复、UI / API 等尚未实现。
  本次仅修改文档，完成路径与实现核对，未运行模型评测或测试集。

### M2 · 阶段 4.1 盲检测实现（2026-12-09）

新增 `sqlmate/agent/detect.py`：`fast`
  角色单次槽位判断（few-shot；非法/超时输出降级为 `abstain`），命中后按选项逐个以
  temperature=0、固定 seed 生成候选，全部走 `execute_sql` 后两两
  `compare_result_sets`；任一候选生成或执行失败保守不追问。分类结果后加两道固定词表
  闸门（问题已明确该口径 / 输出槽位在问题中无线索），抑制弱分类器误追问。
  `generate.py` 增加可选 `clarification` 段，默认 `None` 时 prompt 与 M0/M1 逐字一致。
  新增 `scripts/calibrate_detection.py`，按 clear / ambiguous 输出检测率、误追问率、
  分歧选项对、调用次数、token 与延迟到 `summary.json`。冒烟结果：6 条代表性样本全部
  符合预期；11 条 M2 靶集 10/11 触发追问、9/11 槽位一致（`ambiguous_027` 误判为
  `sales_amount`，`ambiguous_031` 未触发）。单测覆盖候选等价/不等、`abstain`、解析
  失败降级、显式口径否决、无线索否决与确定性；全量 pytest 与 pyright 通过。
  全量 dev 118 条校准已完成（`artifacts/detection/20261209T194814_dev/summary.json`）：
  校正后 ambiguous 检测率 16/35 = 0.457（v1 槽位范围内 22 条中 16/22 = 0.727，另 13 条
  槽位不在 v1 冻结范围属预期不触发），**dev clear 误追问率 0/83 = 0.0**，满足交付判据。
  中段网关限流使 12 条样本首轮失败，已单独重试合并；同一输入重复运行检测决策
  （槽位 / 分歧 / 分歧选项对）完全一致，仅候选 SQL 别名命名有轻微非确定性（结果集等价）
### M2 · 阶段 4.2 澄清编排循环内核实现（2026-12-09）

新增
  `sqlmate/agent/clarify_loop.py`，定义 `ClarifyTurn` / `ClarifyResult` 轨迹数据结构
  与 `run_clarification` 编排入口。轮次模型 `max_turns=2`：turn 1 为无澄清基线生成
  （`EX@first`），检测命中追问且轮次允许时 turn 2 用所选选项 interpretation 注入
  `clarification` 段重生成（`EX@final`）；检测候选不计入轨迹。用户作答通过抽象
  回调 `answer_callback` 注入，不实现 oracle、不接 runner、不落盘（归 4.3）。
  降级策略：检测异常 / 回调弃权或异常 / 回调返回非法选项 id / 澄清生成执行失败，
  一律保守回退基线轮作为终态，避免澄清把原本正确的答案搞砸（对应 G4 不低于 A1.1）。
  新增 `tests/unit/test_clarify_loop.py` 16 条单测，覆盖不追问走基线、追问修复 EX、
  回调弃权 / 异常 / 非法 id 降级、澄清执行失败回退、`max_turns=1` 消融、检测异常、
  生成异常记 llm_error 轮、无 gold 时 ex 为 None、确定性、JSON 序列化、prompt 只注入
  所选解释，以及生成链路不导入 `clarify_oracle` 的 AST 静态扫描。全量 pytest
  335 passed、pyright 0 errors。4.2 冒烟验收已完成（2026-12-09）：仓库外临时脚本在
  11 条 M2 靶集上真实链路跑通「检测 → 追问 → 重生成 → EX」，产物
  `artifacts/clarify_smoke/20261209T220202_m2_target11/smoke.json`（自验，不写入
  `artifacts/runs/index.md`）。10/11 触发追问（`ambiguous_031` abstain，与 4.1 校准一致）、
  9/11 槽位一致；10 条澄清轮无异常中断、无降级、gold 全部可执行；9/10 重生成结果集
  相对首轮变化。EX@first 0/11 → EX@final 6/11（6 增益、0 退化）。未变化 / 未转对为
  生成遵循度或检测覆盖问题：`ambiguous_038` 未按 `order_first` 重写、`005` 用
  `SUM(order_item_id)` 代替计数、`006` 只改金额来源未改订单粒度、`011` 选 `rolling_30d`
  却写成 31 天窗口、`031` 未触发走基线。同配置重复运行显示网关在 temp=0 / seed=42 下
  仍可能产出不同 SQL（005 / 011），循环决策确定，模型侧复现性留 4.3 观测
### M2 · 阶段 4.3.1 用户模拟器实现（2026-12-10）

新增
  `sqlmate/evaluation/clarify/user_simulator.py`，基于 `clarify_oracle.resolve_intent_option`
  的严格脚本化作答器。`UserSimulator.respond(question)` 返回
  `SimulatorAnswer(option_id, outcome)`，`__call__` 适配 `run_clarification` 的
  `answer_callback`（只吐选项 id）；`outcome` 三态：`matched`（问对槽位且意图可映射，
  返回真实选项）、`wrong_slot`（问错槽位 / Clear / Edge 误追问 / 非目标槽位样本，
  返回**所问问题**的 default_option_id，不泄露真实意图）、`unmapped_intent`（问对
  槽位但意图无法映射，返回 None 触发循环降级）。模拟器只读 `ambiguity.slot` /
  `user_intent`，不读 `candidate_sqls`（爆炸属性单测守卫）；新增静态扫描断言
  `sqlmate/agent/*.py` 不导入 `user_simulator`，守住生成链路不读 gold 标注的边界。
  另提供 `outcome_for_sample(sample, asked_slot)` 供校准 / 汇总侧离线推算预期作答。
  新增 `tests/unit/test_user_simulator.py` 15 条单测覆盖全部 outcome 分支、Clear /
  Edge 误追问、不泄漏、确定性与适配器；全量 371 passed、pyright strict 0 errors。
  4.3.1 仅交付模拟器本体，不接 runner / 不落盘（归 4.3.2 / 4.3.3）
### M2 · 阶段 4.3.2 单题适配实现（2026-12-10）

新增
  `sqlmate/evaluation/clarify/clarify_eval.py`，完成 `ClarifyResult → EvalItem` 转换与单题入口。
  `clarify_result_to_eval_item` 把 `turns` 一一映射为 `attempts`（同序，turn 1 =
  `attempts[0]`），**顶层终态字段（predicted_sql / ex / execution_ok / error_code /
  result_*）直接从 `attempts[final_turn-1]` 读取**，从结构上保证回退场景
  （`final_turn=1` 而有 2 轮）不默认取最后一次 attempt；顶层 `attribution` 固定取首轮
  （失败分布唯一来源，与现有 `_first_attempt_attribution` 约定一致）。gold 失败时错误码
  由 gold 推导（turn 本身执行成功 `error_code` 为 None），与 `evaluate_one` 口径一致。
  `evaluate_one_clarified(sample, gold_cache, ...)` 实例化 `UserSimulator` 作回调接入
  `run_clarification`，返回 `(EvalItem, ClarifyResult, UserSimulator)`，后两者供 4.3.3
  落盘 clarify 元数据块（检测 / oracle outcome / final_turn / 终止原因）读取。顺带把
  `runner._build_attempt` 重命名为公开 `build_attempt`（pyright strict 禁止跨模块私有
  导入，纯改名不改裁决逻辑），同步更新 `test_runner.py` 引用。新增
  `tests/unit/test_clarify_eval.py` 12 条单测覆盖不追问 / 澄清成功 / 第二轮执行失败
  回退 / 生成异常回退 / gold_error / 轮次不变量 / 越界拒绝 / 入口接线，关键断言：
  回退后 `predicted_sql` / `ex` / `error_code` 均来自首轮（attempts[0]），最后一次
  attempt 的错误码不混入终态。全量 383 passed、pyright strict 0 errors。4.3.2 不接
  CLI 批量、不落盘（归 4.3.3）；当时 `item_from_record` 用 `attempts[-1]` 还原的续跑
  隐患已在下一个绿色检查点修复（见下条）
### M2 · 绿色检查点 · 行为保护测试与 final_turn 落盘（2026-12-10）

拆分 4.3.3 /
  4.3.4 前先固定旧行为并修复续跑还原的真实 bug。`EvalItem` 新增 `final_turn: int = 1`；
  `_to_record` 写 `clarify.final_turn`（旧记录无此键，`item_from_record` 缺省按 1，
  单轮下 `attempts[0]==attempts[-1]`，行为完全不变）；`item_from_record` 改为按
  `final_turn` 选 attempt 还原 `execution_ok` / `latency_s` / `result_truncated`，
  修复多轮回退（`final_turn=1`）误取失败最后一轮的 bug（此前会把已回退项误判为未执行，
  拉低续跑汇总的执行率）；`clarify_result_to_eval_item` 写入 `final_turn`。
  新增 5 条行为保护单测（`tests/unit/test_runner.py`）：①旧单轮记录（无 `clarify` 块）
  仍可加载并正常汇总；②续跑合并汇总 == 一次性汇总（`summarize` 输出逐字段一致）；
  ③多轮回退往返后 `execution_ok` / `ex` / `error_code` / `latency_s` 全部来自
  `final_turn` 轮；④`final_turn=2` 正向往返一致；⑤`final_turn` 越界夹取不抛异常。
  全量 388 passed、pyright strict 0 errors。此步不接 CLI、不扩展检测 / outcome 落盘
  （归 4.3.3），但已为 4.3.3 的续跑兼容与回退正确性打下安全网
### M2 · 4.3.3 批量运行与落盘（2026-12-10）

完成 M2 澄清编排的批量调度、落盘与续跑。
  CLI 新增 `--clarify`（默认关）与 `--max-turns`（默认 2）开关并转发到 `evaluate_file`；
  M2 正式运行固定 `--split dev --stage m2 --business-semantics --clarify`。`evaluate_file`
  在 `clarify=True` 时创建 fast 角色模型、走 `evaluate_one_clarified`（延迟导入打破
  `runner ↔ clarify_eval` 循环），把 `clarify_block_meta` 产出的检测 / oracle_outcome /
  asked_slot / terminated_reason / max_turns 经 `_to_record` 合并进 `items.jsonl` 的
  `clarify` 块，`final_turn` 由 `_to_record` 统一写；`clarify=False` 路径完全不变，单轮
  记录的 `clarify` 块只有 `{"final_turn": 1}`。`run.json` 新增 `clarify` 配置块：关闭时
  全 None 且不导入澄清栈（与 M0/M1/A0/A1 解耦），开启时锁定 loop / eval / simulator
  版本与协议 / 意图映射的版本+hash；`RunRecorder.create` 续跑时逐项校验，开关 / 轮次 /
  版本 / hash 任一不一致即拒绝（改协议必须升级版本并另起 run）。新增 15 条单测
  （CLI 转发 3、run.json 形状与续跑校验 6、元数据构造 4、evaluate_file 分发与落盘 2），
  全量 403 passed、pyright strict 0 errors。**本步未做**（归 4.3.4）：`summarize` 不读
  `clarify` 字段；`item_from_record` 仍只还原 `final_turn`，检测 / outcome 等轨迹字段写盘
  后暂不回灌 EvalItem；因此当前续跑汇总与一次性汇总在现有汇总字段上已一致（由行为保护
  测试锁定），澄清专项统计（EX@first/final、outcome 分布、增益、成本拆分）需 4.3.4 补齐
### M2 · 4.3.4 汇总与兼容（2026-12-10）

`EvalItem` 新增 `clarify_detection` /
  `oracle_outcome` / `asked_slot` / `terminated_reason` / `max_turns`，`evaluate_file`
  把 `clarify_block_meta` 写回 item，`_to_record` 与 `item_from_record` 同源读写。
  `summarize` 增加 `ex_first(_rate)` / `ex_final(_rate)`、`transitions`（both_pass /
  fixed / regressed / both_fail / net + 逐题 id）、`clarify` 块（enabled、detected、
  divergent、asked、avg_turns_all / asked、oracle_outcomes、terminated_reasons、
  degraded，以及 detection / first_turn / clarify_turns / total 的 tokens 与延迟拆分）；
  非澄清 run 为 `{"enabled": False}`，旧汇总读取方无感。修复续跑时多轮 item 的
  latency / tokens 只取单轮、比一次性运行少算的问题（澄清 run 改按 attempts 聚合），
  现在中断续跑与连续运行的 summary 逐字段相等。`report_run.py` 增加 EX@first/final
  与「澄清统计」段（旧 summary 自动省略），`compare_runs.py` 在双方有 `ex_first` 时
  增加对应行；确定性测试补追问槽位与所选选项断言。新增 4 条单测，全量 407 passed、
  pyright strict 0 errors
### 结构整理 · evaluation 子包归类（2026-12-10）

按渐进拆分规则，把 `sqlmate/evaluation/`
  下已稳定的同职责模块归并为 3 个子包——`adjudication/`（`compare.py` / `attribution.py` /
  `noise.py`，裁决层）、`dataset/`（`dataset.py` / `sampling.py` / `label_check.py` /
  `validate.py`，数据集闸门）、`clarify/`（`clarify_eval.py` / `clarify_oracle.py` /
  `user_simulator.py`，评测侧澄清）；`runner.py` / `cli.py` / `artifacts.py` 保持平铺
  （4.3.4 将改 `summarize`，职责尚未稳定）。仅移动文件与更新导入 / 文档路径，未改逻辑；
  全量 403 passed、pyright strict 0 errors，`-m sqlmate.evaluation.dataset.validate` 与
  `-m sqlmate.evaluation.cli` 入口验证通过。`docs/spotchecks.md` 为历史审计记录，保留原路径未改写。
## 阶段 4 · M2 验收结果（2026-12-10）

正式 run `20261210T124833_m2_dev140_deepseek-v4-flash-0731-w8a8_6873fa`
（dev 140，`--business-semantics --clarify --max-turns 2`，模型 / seed=42 / temperature=0
与 A1.1 相同）。

| 指标 | M2 | A1.1 基线 |
| --- | ---: | ---: |
| dev `EX@final` | **126/140（90.00%）** | 119/140（85.00%） |
| dev `EX@first` | 119/140 | —（单轮即 119） |
| Ambiguous EX | **31/35** | 23/35 |
| Clear 误追问 | **0/83** | — |
| 澄清成功率（22 条冻结目标集） | **11/22（50.00%）** | — |

- 逐题配对：失败→正确 12、正确→失败 5、净增 **+7**；平均轮数全体 1.14、实际追问 2.0；
  终止原因 `clarified` 19 / `degraded` 1 / `no_clarify` 120；gold/llm error 均为 0。
- 22 条目标集链路：检测 15、问对槽位 13、`matched` 13、最终 EX 19；`ambiguous_032`
  检测通过但终态取自首轮（轮 1），不计成功。未检测的 7 条集中在 `time_range` /
  `aggregation_grain` / `sales_volume`。
- 成本：总 tokens 717,248（检测 342,010 / 首轮 330,288 / 澄清轮 44,950）；总延迟
  1,178s（检测 551s / 首轮 526s / 澄清轮 102s），平均单题 4.48s。
- **退化登记（5 条）**：`ambiguous_025`、`clear_092` 未触发追问，属首轮模型非确定性；
  `edge_015` / `edge_020` / `edge_029` 被误追问（错误槽位），默认选项改写后覆盖首轮
  正确答案，属系统性退化；`edge_027` 同样误追问但最终仍正确。
- **G4 判定：未通过**。主指标、Clear 误追问、轮次与素材封存门均通过；唯一失败门
  `improvements_attributed_to_clarification`——`ambiguous_027` 被问成 `sales_amount`，
  该槽位默认项 `goods_only` 与 gold 的金额口径巧合一致而修对，未完成「问对槽位」链。
  另需修复 Edge 误追问导致的 3 条覆盖式退化。按协议保留负结果，`clarify` 继续默认关，
  不进入 test。
- 产物：`acceptance.json` / `acceptance.md` / `report.md` /
  `comparison_vs_20261209T171704_m1_dev140_…md`；冻结目标清单
  `artifacts/m2/targets_dev.json`，实验卡与前置结果在 `artifacts/m2/`。

## 阶段 4 · M2 G4 修复复评（2026-12-12）

承接上文 2026-12-10 的 G4 未通过结果，修复两个问题后重跑 dev 140 复核。

**修复（冻结目标集 22 条与 G4 阈值均不动）**：`sqlmate/evaluation/clarify/user_simulator.py`
对 `wrong_slot` 的回答由「返回所问槽位的 `default_option_id`」改为「弃权返回 `None`」，
`USER_SIMULATOR_VERSION` v1→v2。编排循环已有的 `None → 不生成澄清轮 → final_turn=1
回退基线` 路径自动接管，错误槽位的默认解释不再注入重生成：既消除 `ambiguous_027`
式的巧合修对（增益无法归因），也消除 `edge_015/020/029` 式覆盖首轮正确答案的退化。
`outcome` 仍记 `wrong_slot` 可观测、不泄露真实意图。同步更新
[澄清编排规格](../plans/stage-4-clarification.md) 与 [架构说明](../architecture.md)。
全量 pytest 全绿、pyright 0 errors；新增端到端回归测试锁定「wrong_slot 不覆盖首轮」；
8 条受影响样本（6 wrong_slot + matched / clear 对照）真实链路验证结构修复生效。

复评 run `20261212T120047_m2_dev140_deepseek-v4-flash-0731-w8a8_6873fa`
（dev 140，`--business-semantics --clarify --max-turns 2`，模型 / seed=42 /
temperature=0 与 A1.1 相同，`simulator_version=v2`，协议哈希与冻结一致）。

| 指标 | M2 复评（v2） | 首跑（v1） | A1.1 基线 |
| --- | ---: | ---: | ---: |
| dev `EX@final` | **125/140（89.29%）** | 126/140 | 119/140（85.00%） |
| dev `EX@first` | 121/140 | 119/140 | — |
| Ambiguous EX | **26/35** | 31/35 | 23/35 |
| Clear 误追问 | **0/83** | 0/83 | — |
| 澄清成功率（22 条冻结目标集） | **9/22（40.91%）** | 11/22 | — |

- 逐题配对（vs A1.1）：失败→正确 8、正确→失败 2、净增 **+6**；正确→失败仅
  `ambiguous_013` / `ambiguous_025`，均为首轮模型非确定性，无 wrong_slot 覆盖退化。
- 22 条目标集链路：检测 14、问对槽位 12、`matched` 12、最终 EX 14；`wrong_slot`
  样本（`ambiguous_027` / `ambiguous_050`）终态轮=1、回退首轮，不计成功。
- **G4 判定：通过**。7 门全 True：`ambiguous_ex_above_baseline`、
  `improvements_attributed_to_clarification`（未归因的 Ambiguous 增益 = 无）、
  `clear_false_clarify_zero`、`total_ex_not_below_baseline`、`turns_bounded`、
  `no_test_samples`、`no_gold_errors`。
- 数字说明：复评绝对 EX（125 / Ambiguous 26）低于首跑（126 / 31），原因是首跑含
  不该计入的巧合修对（`wrong_slot` 默认项蒙对），修复后这些虚假增益被移除；且
  gateway 无缓存、同 seed 不严格可复现，两次 run 首轮输出存在非确定性噪声，不可
  逐题简单相减。相对 A1.1 基线仍有真实净增益（+6 / +3），且全部可归因。
- 成本：总 tokens 693,728（检测 337,299 / 首轮 327,852 / 澄清轮 28,577）；总延迟
  1,647s（检测 762s / 首轮 792s / 澄清轮 93s）。澄清轮 tokens 较首跑下降，因
  wrong_slot 不再做无意义的重生成。
- 产物：`acceptance.json`（`g4_pass: true`）/ `acceptance.md` / `report.md` /
  `comparison_vs_20261209T171704_m1_dev140_…md`，均在 run 目录下。`clarify`
  可默认开启；阶段 4 收尾，下一步进入阶段 5 · M3 自修复。


## 协议冻结与计分前置记录补遗

- 2026-12-09（阶段 4.0）：A1.1 剩余 12 条 ambiguous 失败复核为 11 条 M2、1 条 A1；
  `ambiguous_044` 为半连接重复计数，不纳入好评定义槽位。旧 SC-011 的 14 条 M2 台账
  基于 M0，仅作历史参考。冻结协议 hash `32a89380…37ef01ee`、映射 hash `920a5909…2889c0be`。
- 2026-12-10（阶段 4.4 前置）：11 条靶集 EX@first 0/11 → EX@final 8/11，0 退化；
  fast 40 配对 34/40 vs 34/40，Ambiguous 6/10 → 7/10。唯一退化 `clear_024`
  未追问，属首轮模型波动。新增计分脚本与 5 条单测，全量 412 passed、pyright 0 errors。

以上由原阶段执行细节去重补入（2026-12-12）；正式运行结果见本页对应日期记录。


## 解耦前测试审计（2026-12-12）

按用户要求，本轮仅对当前未提交的阶段 4 等新增测试进行 testteeth 审计和补强，
解耦留待下一轮；未修改 `sqlmate/` 或 `scripts/` 生产代码，也未提交已有工作区改动。
测试修复包括：独立校验冻结清单字段/G4 验收门、确定性用例增加明确预期、保留缺失
用量输入、四种 EX 转移、统计精度/独立预期、旧记录兼容、分层配额多步补扣和空/满桶、
检测降级与成本记录、旧新报告兼容及百分比换算。最终全量 pytest 为
**467 passed、19 skipped**（数据库不可用），比审计前增加 72 个通过用例。

- 抽样：14 个源文件、从 1317 个变异体中均匀采样 300 个；212 killed、55 survived、
  33 no coverage。仅运行 `tests/unit`。
- 专项：计分与分层抽样共 221 个变异体；100 killed、1 timeout、30 survived、
  90 no coverage。此轮已使用部分补强测试，不与首轮分数直接比较。
- 两轮共 81 个不同的存活变异体定点复查，最终 **51 个被捕获、30 个仍存活**；
  其中 13 个等价/非语义变异，17 个原有生成用量、bootstrap、产物、CLI、单轮评测
  测试缺口，逐条分类保存。没有将其宣称为全仓变异清零。
- 另复查抽样中 9 个原未覆盖变异体：8 个被捕获，1 个为非零整数分支等价变异；
  与上述复查有重叠，数字不相加。计分脚本 CLI/文件入口等未覆盖项仍保留在原始报告。
- 当前环境无 `uv`，使用现有 `.venv/bin/python -m pytest/testteeth`；所有检查在
  白名单复制的隔离目录运行，不复制 `.env` 或 `data/raw/`。没有执行真实模型 smoke，
  因为生产逻辑未修改；没有运行封存 test 评测。

原始报告、可复跑脚本与本轮增量补丁：
[`artifacts/testteeth-pre-decouple/`](../../artifacts/testteeth-pre-decouple/README.md)。
该目录为本地产物；反向应用 `changes.patch` 可仅撤销本轮测试/记录修改，保留此前
未提交工作。下一轮先以此测试检查点为基础单独做结构拆分，再另行调整行为。

## runner 职责解耦（2026-12-12）

起点为检查点 `0707a1c`。本轮只拆分 runner 的职责，生产逻辑不改：

- `results.py`：`EvalItem` 与首轮 / 终态字段读取。
- `single_case.py`：单轮单题生成、沙箱执行、EX 裁决与归因。
- `records.py`：attempt 构造、落盘转换、澄清元数据应用与续跑还原。
- `summary.py`：EX、失败归因、维度切片、四格转移与澄清成本。
- `runner.py`：保留批量调度，由 994 行缩至 162 行；兼容原有公共导入。
  澄清适配器直接引用结果契约与记录模块，取消对 runner 的反向依赖。

验证：

1. 拆分前 pytest 为 467 passed、19 skipped；最终 474 passed、19 skipped。
   新增 6 个依赖方向 / 公共导入兼容用例及 1 个不完整 token 计数用例，
   补强已有生成失败用例的默认状态与零命中断言。19 个集成用例因数据库不可用跳过。
2. 迁出的 24 个类 / 函数 AST 与检查点一致；17 次历史运行的 1,138 条非 test
   记录在拆分前后还原出的全部字段及汇总完全一致。
3. 按 D14 对 summary / results 抽样 80 / 231 个变异：首次 74 killed、6 survived；
   补断言后原位复查捕获其中 4 个，最终该抽样共 78 killed。
   余 2 个位于 `_rates([])` 的默认比率分支：公开 `summarize([])` 提前返回，
   分组调用仅传非空列表，属于当前公共路径不可达分支。未改生产代码以消除变异。
   工具另将统计 attempts 的循环误报为重试失败路径；该循环不执行重试。
4. 真实 smoke 已尝试，在模型初始化时因 `LLM_API_KEY` 未配置停止，未取得真实 EX；
   不能把历史回放一致性当作真实模型 smoke 通过。封存 test 未执行。
5. 环境无 uv，使用既有 `.venv/bin/python`；验证在仅复制代码、测试、文档、
   data/eval、pyproject 的隔离副本中执行，不读取或复制受保护的 `.env`。
   原始报告、日志、回放与复查脚本见 `artifacts/runner-decouple/README.md`。

运行时 `gold_result` / EX 的归属，以及比较器跨层依赖仍是独立后续工作。
本轮未自动提交，可相对于上述检查点单独审阅和回滚。


## 文档维护（2026-12-12）

主计划删除重复综述与结果叙述；阶段 3 细节复用 M1 协议及历史，撤掉重复文件；
阶段 4 仅保留执行规格与入口。历史缺项去重补入阶段记录，状态页保留当前结论、
阻塞和下一步。按需阅读与维护约定见 [AGENTS.md](../../AGENTS.md) 和
[决策索引](../decisions.md#阶段计划的维护边界)。该次仅改文档，未重跑测试或评测。

runner 拆分后补做文档收尾：AGENTS 的裁决层入口改为 `summary.summarize`；
D14 增加当前实现位置与汇总变异检查命令，报告示例改为
`artifacts.RunRecorder._write_failures`，区分展示格式缺陷与 EX 裁决语义。
状态页移除维护及旧测试审计的重复经过，保留历史链接、最新 474 passed / 19 skipped
结果与 smoke 凭据阻塞；此前测试审计的完整证据已在本页保留，不重复追加。
本次收尾仅改文档，检查引用位置、状态页行数及差异格式，未重跑代码测试或评测。


## 检测覆盖二轮（2026-12-13）

M2 基线 dev140 为 125/140、Ambiguous 26/35；22 条冻结目标中 7 条未检测
（ambiguous_001/003/010/013/025/031/037）。本轮只改盲检测，不动澄清协议、
选项、循环、模型与数据集；实验卡见
[`artifacts/m2/experiment_card_v2.json`](../../artifacts/m2/experiment_card_v2.json)。

实现（`sqlmate/agent/clarify/detect.py`，`DETECTION_VERSION=v2`）：

- 分类器提示词优先未明确维度；首选槽位已显式明确时，做一次重试并只接受其它未明确且受支持的槽位。
- `amount_basis` 补「交易金额 / 成交金额」线索；`aggregation_grain` 线索收敛到订单/记录/评分/分期/运费等语境。
- 补 NULL 口径与聚合粒度、销量的显式措辞标记，避免把已明确的问题拉回追问。
- 候选 SQL 按 `option_id` **逐项下发口径指令**（自然月用 `date_trunc`、先按订单聚合用 CTE、金额来源与运费范围、销量三种计数），
  不再把同槽位所有口径塞进每个候选 prompt。

校准与门限：

1. dev ambiguous/clear 校准：检测 18/35（v1 为 16/35），Clear 误追问 0/83；累计 347,782 tokens，
   低于 500k 上限。初始两轮曾出现候选口径互相稀释与 2 条 Clear 误追问，均按通用规则修正后复跑。
2. fast40：33/40（基线 34/40，Δ-1，噪声带 7.5pp）；031 修复，013/025 各一次退化。
   fast 切片未覆盖 001/003/010/037 的修复，继续上 dev140。
3. dev140：128/140（91.43%），Ambiguous 30/35；配对净增 +3，噪声带 2.14pp，判定**信号**
   （bootstrap 95% CI [-1.43pp, +5.71pp]）。首轮 EX 121/140，执行率 97.86%。
   运行中 9 条网关限流记录剔除后续跑，7 条通过，025/027 仍为真实失败。
   run：`20261213T203836_m2_dev140_deepseek-v4-flash-0731-w8a8_6873fa`。

结论：检测 v2 达到「Ambiguous ≥29/35 且总 EX ≥125」门限，冻结为当前 M2 检测版本；
013 因候选结果实际相等仍不追问，025 的槽位与标注 `sales_amount` 不一致，均保留为已知边界。
test 未运行。

## 原阶段清单与验收门（自 plan.md 迁入，2026-12-14）

#### 4.0 歧义槽位与澄清协议冻结

- 基于 A1.1 重做剩余失败分诊，区分 M2 与 A1 根因
- 冻结 v1 六槽位、固定选项、输出协议及意图映射的版本与 hash，明确不处理的槽位
- 锁定无泄漏边界：运行时检测与生成不读 gold 歧义字段或候选 SQL；完成协议校验单测

**交付判据**：槽位枚举、选项映射、协议字段三处一致；仓库内不存在运行时代码读取
`ambiguity` 字段的路径（静态扫描可验证）。

#### 4.1 盲检测（候选 SQL 分歧法）

- 实现槽位识别 / abstain、按选项确定性生成候选、沙箱执行与结果集等价比较
- 候选 SQL 不进入后续生成 prompt；解析失败保守降级为不追问
- 完成 dev Ambiguous 35 / Clear 83 离线校准、分层成本观测与无泄漏单测，不使用 test

**交付判据**：同一输入重复运行，检测决策（槽位 / 分歧 / 分歧选项对）完全一致；
dev clear 83 触发追问为 0。

#### 4.2 追问与重生成

- 实现选项式追问、抽象用户回调与口径注入重生成；不追问或降级时复现 A1.1 路径
- 固定 `max_turns=2`，异常保守降级、无静默重试；定义逐轮轨迹数据契约
- 完成 mock 分支测试、无泄漏检查及 11 条 M2 靶集冒烟

**交付判据**：编排循环在 mock 回调下跑通全部分支；同输入同作答下重生成 SQL 与
EX 判定可复现（temperature=0、固定 seed）；11 条 M2 靶集冒烟中追问→重生成链路
无异常中断。4.3 在此基础上接入 oracle 回调与批量落盘。

#### 4.3 用户模拟器与多轮评测

- **4.3.1 用户模拟器**：严格脚本化作答，区分 matched / wrong_slot / unmapped_intent，不泄露正确意图或读取候选 SQL
- **4.3.2 单题适配**：首轮固定 turn 1，终态按 `final_turn` 选择；覆盖第二轮失败回退与生成异常
- 绿色检查点：锁定旧行为、修复 `final_turn` 落盘与续跑还原，测试全绿后再拆分
- **4.3.3 批量运行与落盘**：显式澄清开关、版本 / hash 续跑校验；`attempts` 为 SQL / EX 唯一事实源，澄清块只存元数据
- **4.3.4 汇总与兼容**：首轮 / 终态 EX、双向转移、轮数、outcome、降级原因与分层成本；续跑汇总一致、兼容旧运行

#### 4.4 计分与验收

- 固定 dev 140 分母，报告 EX@first / EX@final、净增与双向逐题转移、平均追问轮数及 Clear 误追问率
- 运行前冻结应澄清的 22 条目标集，按检测→问对槽位→matched→最终 EX 链式计分
- 依次跑 11 条靶集冒烟、fast 小切片、dev 140 正式运行，与 A1.1 配对并登记全部退化

**验收门 G4**
- dev Ambiguous 35 的 `EX@final` 高于 A1.1 的 23/35，且提升可逐题归因到槽位澄清
- dev Clear 83 误追问为 0；dev 140 EX 不低于 A1.1 的 119，任何 `正确 → 失败` 逐条登记
- 任一题轮次 ≤ `max_turns`，无死循环、无静默重试，EX 不参与运行终止或终态选择
- 固定 fake model 下 oracle 与编排轨迹可复现；真实模型同配置重跑需登记逐题槽位、
  SQL 与 EX 变化，不把最终 SQL 逐字一致作为硬门槛
- 全程不使用 test 67，test 只在最终版跑一次；检测、首轮与澄清重生成的 token / 延迟
  按分层记录，成本膨胀可解释

**易错点**
- 用 `gold.ambiguity` / `candidate_sqls` 驱动检测 → oracle 泄漏，指标不可信
- 靠 temperature 采样制造“候选分歧” → temperature=0 下无法复现
- 模拟器在问错槽位时仍给出正确意图 → 澄清成功率虚高
- 用 test 调误追问阈值或槽位集 → test 失去封存意义
- 检测层对 clear 也追问 → 简单问题被搞复杂，G4 直接不通过
- 把候选 SQL 拼进生成 prompt → 等价于答案提示

执行细节：[澄清协议与运行入口](../plans/stage-4-clarification.md)。

## 后续记录的检测边界

- [已验] `ambiguous_013` 的两种时间解释在该客户数据上结果相等，按「无分歧不追问」不检测。
- [已验] `ambiguous_025` 被检测为 `amount_basis`，数据集标注为 `sales_amount`，oracle 判 `wrong_slot` 后回退。
