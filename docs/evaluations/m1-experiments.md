# 阶段 3 · M1 实验协议

[返回评测协议](../evaluation.md)

> 步骤编号以 `docs/plan.md` 阶段 3 为准：`3.0` 实验组与协议、`3.1` 失败分诊、
> `3.2` 业务口径规则、`3.3` 口径冻结、`3.4` 口径注入、`3.5` 运行与验收。

M1 的目标是在 M0 零技巧基线上提升基础 EX。协议于 2026-12-09 冻结：根据 M0 的
失败分布，主路径先做业务口径层；Schema 检索和 few-shot 不与首轮口径实验混合。
实施步骤与编号见 `docs/plan.md` 阶段 3；A0～A3 是实验组。

## 实验组与优先级

| 组别 | 配置 | 是否必需 | 归因比较 |
|---|---|---|---|
| A0 | M0 base：全量 schema，无口径、无检索、无 few-shot | 已完成 | 参照组 |
| A1 | A0 + 统一业务口径 | 必做 | A0 → A1，测口径增益 |
| A2 | A1 + Schema 检索 | 条件触发 | A1 → A2，测检索的增量收益 |
| A3 | 预先选定的 A1 或 A2 + few-shot | 可选 | 选定组 → A3，只测 few-shot 增益 |

- A0 直接复用 `20261208T193512_dev_deepseek-v4-flash-0731-w8a8_6873fa`，不重复运行。
- A1 是口径组主路径。A2 是检索组，默认暂缓；只有 A1 报告中仍有经人工复核、可由检索解决的
  选表 / 选列 / join 路径问题，或全量 schema 的 token / 延迟已成为明确瓶颈时才启动。
- A1.1 是 A1 的口径修订轮：只把“最近 / 最新”默认锚定数据最晚事件并包含锚点的约定写入
  v2，不引入检索、few-shot 或澄清；目的是在 M2 前固定项目默认，避免 M2 把该点当成澄清槽位。
- A2 只回答“检索在业务口径层之上的增量收益”，不据此声称检索相对 M0 的独立收益。
  如需独立收益，必须另开 `A0 + 检索` 决策与实验，不能从现有三组结果推算。
- A3 不是 G3 的必需项。若启用，只允许从 dev 选示例，逐题排除当前样本
  （leave-one-out），固定选择规则并记录每题示例 ID；不得使用 test 或直接注入当前题答案。
- 检索未触发、A3 未启用均不阻塞阶段 3 收尾；此时正式 ablation 只有 A0 / A1 两组，
  不得宣称已完成检索或 few-shot 实验。

## 冻结配置

除下表明确的差异外，模型调用、沙箱执行、身份注入和计分规则完整继承 M0：

| 项 | 冻结值 |
|---|---|
| 模型 | `DeepSeek-V4-Flash-0731-W8A8` |
| temperature / seed / thinking | `0.0` / `42` / 关闭 |
| 数据范围 | `data/eval/dev.json` 的 dev 140；拆分前 `gold.json` sha256 为 `6873fa835e7557c60e8d276d8ab89fc901f0c1e16fe07cbca0d637b01c0fbb4a`，dev 内容哈希 `9120db25aac4dfe9c1f4eb6c0937899cc22855ec81391d9d6e6e2d3ebbc714ed` |
| 数据快照 | 与 M0 相同，manifest sha256 固定为 `e12b8595e29b03c96abf39a9dbabbdee09444637a8368b27ecada696f3d2ee25` |
| 生成轮次 | 单轮；不澄清、不基于 SQL 错误修复重试 |
| 身份注入 | 仅 `scope=customer` 注入当前用户，规则与 M0 相同 |
| system prompt | 保持 M0 的 `SYSTEM_PROMPT`，不改写；hash 固定为 `58f0a64e27f8a34b7ca70fa1b708c6e6c5d5195248651f1fc14f7962cb8bad72` |
| A0 / A1 schema | 全量 9 表，不做检索或列裁剪；hash 固定为 `0550cea35adfb556546951f21eddd24d9a512fcda93b6f7c0e2598de6fef5172` |
| A1 唯一新增输入 | user prompt 中的统一业务口径段；关闭该段时必须逐字复现 M0 prompt |
| A0～A2 few-shot | 全部禁用 |

任一模型、数据集、manifest 或 M0 共有配置变化，都不得再与上述 A0 直接比较，必须重新冻结
参照组。业务口径内容变化会形成新的 A1 运行，不得覆盖旧产物；A1 / A2 对比时业务口径内容
及其 hash 必须一致。

## 业务口径内容边界

1. 口径素材只来自 dev 样本的 `semantics` 与 M0 失败分析，不读取 test 题目、gold SQL、
   候选 SQL 或备注来编写 prompt。
2. 只沉淀跨题目成立的通用规则，首批范围为订单状态、金额来源、时间字段与窗口、聚合粒度、
   NULL 策略及 1:N join 重复放大风险。
3. Clear / Ambiguous / Edge 共用同一份口径文本，不按 category、样本 ID、客户 ID 或具体
   问题分支注入；不得包含逐题 gold SQL、候选 SQL、用户意图或答案映射。
4. 可以规定跨题目一致的单轮默认口径，但不得把歧义检测、候选分歧或用户选择预先塞进 M1；
   这些能力仍属于 M2。
5. 实现时将口径段与 schema 分离，`run.json` 新增 `business_semantics_hash`；关闭口径注入的
   行为必须有单测保护，避免破坏 M0 可复现性。

## 业务口径 v1（历史冻结，2026-12-09，A1 首轮）

- 唯一来源：`sqlmate/agent/business_semantics.py` 的 `BUSINESS_SEMANTICS`，版本 `v1`。
- 冻结哈希：`business_semantics_hash = f21fcc26eb0fc5d3f9414076609e2202f7351056d84c9e97d03c779c934d5f61`
  （对正文逐字做 sha256，共 1041 字符）。
- 覆盖五组通用规则：订单状态与签收、分类维度与空值、输出列与数值表示、时间口径、
  聚合粒度与连接。相对时间窗口、时间粒度、金额来源与 NULL 归类歧义不写入口径，仍归 M2。
- 泄漏审查：正文不含样本 ID、32 位客户标识、逐题 gold / 候选 SQL、具体品类值或
  `data/eval` 路径；审查固化为 `tests/unit/test_business_semantics.py`，同时锁定哈希，
  正文任意改动都会使测试失败。
- 变更纪律：修改正文即产生新的 `business_semantics_hash`，必须作为新的 A1 运行落盘，
  不得覆盖旧产物；A1 与后续组的口径文本及哈希必须一致。
- 当前状态：已完成可开关注入。`generate.py` 的 `business_semantics` 参数控制 user prompt
  是否追加该段，CLI 对应 `--business-semantics`（默认关闭）；`run.json` 的
  `code.business_semantics_hash` 在开启时记录冻结哈希、关闭时为 `null`，续跑时开关不一致
  会被拒绝。关闭路径已由单测锁定为逐字复现 M0 prompt。
- 说明：v1 把相对时间窗口整体留给 M2；A1 的 `edge_023` 暴露出“绝对区间半开”规则会被
  外推到相对窗口，因此新增 A1.1 / v2 修订，见下节。

## 业务口径 v2（冻结，2026-12-09，A1.1）

- 唯一来源：`sqlmate/agent/business_semantics.py` 的 `BUSINESS_SEMANTICS`，版本 `v2`。
- 冻结哈希：`business_semantics_hash = 30879f8f42169d8ba17cbb82387749ece200efe1d39ed6eb46c969975d2b3d8f`
  （对正文逐字做 sha256，共 1323 字符）。
- 新增约定：相对时间（“最近 / 最新 / 最近一单 / 此前 N 天 / 以数据最晚时间为锚点”）
  且题目没有给出明确截止时点时，默认以数据中最晚的对应事件为锚点，并包含锚点事件；
  不要用 `CURRENT_DATE` 代替数据锚点，也不要自行补一个排除锚点的上界。
- 显式截止优先：题目明确给出截止时点（如“截至 X 零点”）时，以该时点为边界并按绝对区间
  规则处理，不要用数据最晚时间替换题目给定的截止时点。题目只给下界或使用相对窗口时，
  绝对区间的右端点规则不适用；只有题目明确要求排除锚点（如“不含 / 之前 / 早于”）时，
  才使用开区间上界。
- 不变部分：题目同时给出起止日期的绝对区间仍用 `>= start AND < end`；其余 v1 规则不变。
- 范围边界：v2 只固定“锚点来源 + 锚点包含”这一项目默认；窗口起点（自然月 vs 滚动 30 天）、
  时间粒度、金额来源与 NULL 归类等歧义仍归 M2，不得在 v2 中预先做候选分歧或用户选择。
- A1.1 判定：以 A1（v1）为主对照，A0 为参照；A1.1 的 dev EX 不得低于 A1，`edge_023`
  必须修复，且新增 `正确 → 失败` 必须逐条可解释；否则回退 v1，保留 A1.1 产物作为负结果。
- A1.1 结果（2026-12-09）：run `20261209T171704_m1_dev140_..._6873fa`，EX **119/140
  （85.00%）**，较 A1 净增 1（5 修复 / 4 退化），`edge_023` 已修复；4 条退化为
  别名 / 聚合 / join 构造错误，非 v2 时间锚点规则导致。保留 v2，M2 以 A1.1 为基线。
- 变更纪律同 v1：修改正文即产生新 hash，必须作为新的 A1.1 运行落盘，不得覆盖 A1 / A0。
- `run.json` 同时记录 `code.business_semantics_version` 与 `business_semantics_hash`，
  用于区分配置相同的 v1 / v2 运行。

## 运行、计分与产物

1. 正式组必须跑满 dev 140，使用 `--split dev --stage m1`；A1.1 也使用 `stage=m1`，
   通过 `business_semantics_version` / `business_semantics_hash` 与 A1 区分；`diag`、
   小规模冒烟和 `--limit` 结果只用于联通与调试，不进入正式 ablation 结论。
2. 主指标仍为 `EX / 140`；Ambiguous 严格按 `gold_sql` 计 EX，`ambiguous_intent_hits`
   只作观测；Edge 的 `expected_error_hit` 仍不作通过标准。
3. `gold_error` 出现即中止并作废该轮；环境故障与 `llm_error` 的处理沿用 M0，不能通过
   改分母美化主指标。
4. 每个正式组独立落盘并进入 `artifacts/runs/index.md`，不得续写到 A0 或覆盖其他实验组。
   A2 还需记录 embedding 模型 / 维度、top-k、索引版本、逐题召回表列与最终 schema hash。
5. 每组生成标准 `report.md`。横向比较必须包含逐题配对的 `失败 → 正确`、`正确 → 失败`、
   净增数、目标归因标签变化，以及 category / scope / difficulty / table_count 切片、
   延迟和 token 变化；不能只列两个总 EX。
6. 配对置信区间按样本 ID 成对 bootstrap，seed=42、重采样 2000 次，报告 EX 差值的
   95% 置信区间。该区间用于表达不确定性，不设“必须排除 0”的额外硬门槛。
7. 配对报告用
   `uv run python scripts/compare_runs.py <基线 run 目录> <候选 run 目录>` 生成，
   默认写入候选目录；脚本会校验数据集、system prompt、schema、manifest 与模型配置
   一致，再输出逐题转移、归因变化、分层切片、成本延迟与置信区间。

## G3 验收口径

- 主路径 A1（以及已启动的后续正式组）跑满 dev 140，选定最终组的总体 EX 必须高于
  M0 的 `107/140（76.43%）`。
- 至少一类本轮针对的口径失败减少，增益能映射到通用规则及具体 `失败 → 正确` 样本；
  所有 `正确 → 失败` 均逐条登记，存在无法解释的系统性退化则不通过。
- 每个相邻实验组只改变一个变量，所有共有配置及新增 hash 可核验。
- 无 `gold_error`、无 test 运行或内容泄漏、无逐题答案注入。
- “提升”采用上述可归因的工程口径，不把置信区间未排除 0 单独判为失败；最终 test 的
  置信区间与样本量报告仍按 M6 协议执行。

