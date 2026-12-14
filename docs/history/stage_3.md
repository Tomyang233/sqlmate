# 阶段 3 · M1 业务口径层（Schema 检索条件触发）

[返回当前状态](../status.md) · [阶段计划](../plan.md)

本页保留该阶段的历史执行与验证记录；当前问题与下一步以状态首页为准。

## 已完成记录

### 实验方法论改造（2026-12-09）

把"开头临时判断 + 结尾读 155 条"压成可复现流程。
  新增 `docs/experiment_protocol.md`：跑前写死 5 行（变量 / 假设 / 预期方向 / 验收阈值 /
  不达标回滚）；噪声带按切片样本量设定 `3/n×100 pp`（n<10 标记样本不足、不判信号），
  落在带内的变化不开归因会；两层评测——先 `--fast` 40 条分层小切片判方向，确认后再全量；
  口径 / 检索 / few-shot 各挂默认关的开关，实验单开、可一键回滚。代码落地：
  `sqlmate/evaluation/adjudication/noise.py`（噪声带与信号判定）、`sqlmate/evaluation/dataset/sampling.py`
  （seed 固定的分层小切片）；`runner.summarize` 每个切片块带 `noise_band_pp`、新增
  `by_ambiguity`（非歧义入 n/a 桶）；`evaluate_file` 支持 `--fast`（先于 limit 切片，
  `dataset.fast_slice` 落盘，续跑校验一致）；CLI 非 JSON 输出改为切片表优先、不再逐条转储
  失败；`compare_runs.py` 切片表加噪声带 / 判定列、覆盖 operator / ambiguity 切片、总体给
  信号判定、拒绝 fast 配置不一致的配对；`report_run.py` 切片前置。新增单测覆盖，全量 pytest
  通过、pyright 0 errors；裁决层 `runner.py` testteeth 变异：`_group_by_ambiguity` /
  `_group_by_table_count` / `_group_by_operator` 均 100% killed，Failure-path gaps 0。
### M1 · 阶段 3.6 A1.1 相对时间锚点修订完成（2026-12-09）

v2 冻结，版本 `v2`、
  1323 字符，`business_semantics_hash` 为 `30879f8f…5d2b3d8f`。run
  `20261209T171704_m1_dev140_deepseek-v4-flash-0731-w8a8_6873fa`，dev 140，
  `gold_error` / `llm_error` 均为 0。EX **119/140（85.00%）**：较 A1 的 118/140
  净增 1（5 修复 / 4 退化，bootstrap 95% CI **[-3.57pp, +5.00pp]**，区间含 0），
  较 A0 的 107/140 净增 12（CI **[+2.14pp, +15.00pp]**）。`edge_023` 已修复：
  SQL 从 A1 的 `< max` 改为 `<= max`，不再排除锚点订单。4 条退化为 `clear_028`
  （翻译表别名无 `product_id`）、`clear_119`（`LIMIT 12` 代替逐月排名）、
  `clear_121`（外层误加当前用户 join）、`edge_027`（`SUM(order_item_id)` 代替
  `COUNT`），均为 SQL 构造 / 别名 / 聚合错误，与 v2 时间锚点规则无关，非系统性退化。
  首轮 A1.1 试点 run `20261209T170235` 曾得 122/140，但该版 v2 草案让“截至 X 零点”
  的显式截止时点被数据 max 覆盖，仅因日期巧合通过 `ambiguous_012/013`，已作废；
  修订为“显式截止时点优先”后重跑得到上述最终结果。标准报告与 A1/A0 配对报告已写入
  run 目录；A1.1 通过判定，M2 以 A1.1 为基线，“最近 / 最新是否包含锚点”不再作为
  澄清槽位
### M1 实验协议冻结（2026-12-09）

`docs/evaluation.md` 新增「阶段 3 · M1 实验协议」，
  `docs/decisions.md` 新增 D13。A0 复用 M0，A1 仅增加统一业务口径且必做；A2 仅在
  检索可解决的 schema 错误或 token / 延迟瓶颈得到确认后启动；A3 few-shot 可选且必须
  leave-one-out。模型、seed、温度、dev 140、单轮及 M0 计分规则保持不变，新增
  `business_semantics_hash` 约束；G3 要求 EX 净提升、目标失败减少、逐题退化可解释，
  并报告成对 bootstrap 95% 置信区间，全程不使用 test
### M1 · 阶段 3.3 业务口径 v1 冻结（2026-12-09）

新增 `sqlmate/agent/business_semantics.py`
  作为口径文本唯一来源，版本 `v1`、1041 字符，`business_semantics_hash` 为
  `f21fcc26…934d5f61`。正文合并 3.2.1～3.2.4 的五组通用规则：订单状态与签收、
  分类维度与空值、输出列与数值表示、时间口径、聚合粒度与连接；相对窗口、粒度、金额
  来源与 NULL 歧义仍排除在 A1 之外。泄漏审查与哈希锁定固化为
  `tests/unit/test_business_semantics.py`（无样本 ID、无 32 位客户标识、无逐题 SQL、
  无具体品类值），4 条测试通过。冻结约束写入 `docs/evaluation.md`「业务口径 v1」；
  文本尚未接入 `generate.py`；阶段 3.4 负责可开关注入、M0 prompt 逐字复现单测与 `run.json`
  哈希记录
### M1 · 阶段 3.2.4 时间口径通用定义（2026-12-09）

完成三张规则卡，写入 `docs/spotchecks.md`
  SC-011。规则为：按业务事件选择时间字段（下单 / 签收 / 预计送达 / 获批 / 发货截止），
  金额与订单未指定时按下单时间归属；绝对区间统一 `>= start AND < end`，禁用 `BETWEEN`
  与 `<=` 上界；“最近一个月”“各个时间段”的窗口长度与粒度明确留给 M2，不在 A1 设默认。
  全量反查 dev gold：时间字段使用以 `order_purchase_timestamp` 为主（55 条），绝对区间
  45 条全部半开，无 `BETWEEN`、无时间字段 `<=`；本批未改 prompt、评测集或裁决代码，
  未使用 test
### M1 · 阶段 3.2.3 订单粒度 / 半连接规则草案（2026-12-09）

完成两张规则卡，写入
  `docs/spotchecks.md` SC-011。规则为：“平均每笔订单 / 每单”先在 `order_id` 粒度汇总
  再对订单等权平均，分母不得是客户、明细行或支付行；按关联订单存在性过滤时使用
  `EXISTS` / `IN` 半连接，避免一对多关联表把 `SUM` / `COUNT` 放大。全量反查 dev gold：
  11 条订单平均样本均为先按订单聚合；`EXISTS` / `IN` 仅用于存在性过滤场景；已通过样本
  中的直接 join 聚合要么聚合对象是关联表行，要么已按订单去重。`ambiguous_044` 与
  `edge_029` 预期可转 EX，`ambiguous_006` 仅获得粒度层面的部分修复，金额来源仍归 M2；
  本批未改 prompt、评测集或裁决代码，未使用 test
### M1 · 阶段 3.2.2 结果形状规则草案（2026-12-09）

完成三张规则卡，写入 `docs/spotchecks.md`
  SC-011。规则为：只返回题干要求的列；按月 / 季度用 `DATE_TRUNC` 单列时间桶、按年用
  `EXTRACT(YEAR)::integer` 单列，日期 / 时间类型随题干措辞；“占比 / 比例”返回 0～1
  小数且默认不 `ROUND`。全量反查 dev gold：无 `ROUND` 或乘 100，唯一 `TO_CHAR` 是题干
  显式要求格式化的 `edge_021`；按月 / 季度分组统一使用时间桶，日期措辞对应 `::date`。
  6 条主样本均可由规则覆盖，未发现 `正确 → 失败` 冲突；本批未改 prompt、评测集或裁决
  代码，未使用 test
### M1 · 阶段 3.2.1 默认包含 / 排除规则草案（2026-12-09）

完成订单状态、签收语义与缺失分类值
  三张规则卡，写入 `docs/spotchecks.md` SC-011。规则为：未明确要求时不加订单状态条件；
  “已签收 / 未签收”按签收时间是否为空判断；“最高 / 前 N”排名排除缺失分类，完整列举
  保留缺失分类独立成组。全量反查 dev gold：状态过滤仅在题干显式提及时出现，签收口径
  均按时间字段实现，分类 NULL 的排名 / 列举口径确有分歧，因此不设全局 NULL 默认。
  R1 的 7 条主样本中 6 条可望转为 EX，`ambiguous_006` 只获得部分修复；本批未改 prompt、
  评测集或裁决代码，未使用 test
### M1 · 阶段 3.5 A1 正式运行完成（2026-12-09）

run
  `20261209T144101_m1_dev140_deepseek-v4-flash-0731-w8a8_6873fa`，dev 140，
  temp=0 / seed=42 / thinking off，仅新增统一口径段；`business_semantics_hash` 与冻结值
  一致，`gold_error` / `llm_error` 均为 0。EX **118/140（84.29%）**，较 A0 的 107/140
  提升 11 题（+7.86pp）；成对 bootstrap（seed=42、2000 次）95% CI **[2.14%, 14.29%]**。
  分层 EX：Clear 78/83（93.98%）、Ambiguous 20/35（57.14%）、Edge 20/22（90.91%）；
  global 88.50% / customer 66.67%。逐题配对：15 条 `失败 → 正确`、4 条 `正确 → 失败`
  （`clear_024` / `clear_064` `column_not_found`、`clear_066` `table_not_found`、
  `edge_023` `wrong_time_basis`），净增 11。A0 中的 `wrong_filter` 4 条与 `wrong_table`
  1 条在 A1 归因中消失；剩余语义失败为 `ambiguous_intent` 11、`wrong_join_path` 3、
  `wrong_time_basis` 2、`wrong_aggregation_grain` 1。token 输入 / 输出
  292,850 / 12,126，平均 / P95 延迟 5.62s / 36.79s。首轮 14:29 运行因网关连续 502
  产生 23 条 `llm_error`，已作废、不作为 A1 结论。标准配对报告见
  `comparison_vs_20261208T193512_dev_deepseek-v4-flash-0731-w8a8_6873fa.md`；
  4 条退化复核：`clear_024` / `clear_064` / `clear_066` 为 SQL 别名或作用域写错
  （执行类，非口径规则冲突），`edge_023` 为把绝对半开区间规则外推到相对窗口
  （相对窗口按协议归 M2），均非系统性退化。A2 未触发：剩余失败中无经复核可由
  Schema 检索解决的选表 / 选列 / join 根因（`clear_097` / `clear_106` 为 GROUP BY
  别名错误，`ambiguous_044` / `ambiguous_048` 为口径问题），token / 延迟也未成为
  明确瓶颈；A3 未启用（可选，默认不做）
### M1 · 阶段 3.4 口径注入完成（2026-12-09）

`generate.py` 新增 `business_semantics`
  开关，在 user prompt 的 schema / 身份段之后、问题之前追加 `BUSINESS_SEMANTICS`；默认
  关闭，CLI 用 `--business-semantics` 开启。`run.json` 的 `code.business_semantics_hash`
  在开启时写入冻结哈希 `f21fcc26…934d5f61`、关闭时为 `null`；续跑时开关与 `run.json`
  不一致直接拒绝，避免 A0 / A1 产物混写。新增单测覆盖关闭路径逐字复现 M0 prompt、
  注入内容、CLI / runner 透传、哈希落盘与续跑校验；全量 249 条测试通过。关闭口径的
  10 条 smoke 仍为 EX 10/10，开启口径的单条联通运行正常
### M1 · 阶段 3.1 失败分诊完成（2026-12-09）

逐条核对 M0 的 33 条 dev 首轮失败，主负责阶段为
  A1 候选 15 / M2 14 / M3 3 / 题库边界待复核 1，独立 Schema 主根因 0。高置信 A1 规则为
  默认状态过滤（7 条）、结果形状（6 条）、半连接去重（2 条）与订单聚合粒度（1 条，
  与状态规则有重叠）；这些数量是候选覆盖数，不代表必然转为 EX。完整台账见
  `docs/spotchecks.md` SC-011；本次不修改 M0 自动归因、评测集或裁决代码，不使用 test

## 原阶段清单与验收门（自 plan.md 迁入，2026-12-14）

#### 3.0 实验组与协议冻结

- 冻结 M1 协议及 A0～A3 实验组；沿用 M0 模型、seed、温度、单轮与计分规则

#### 3.1 失败分诊

- 核对 M0 的 33 条 dev 首轮失败，区分通用口径 / 澄清 / 修复，确认检索优先级

#### 3.2 业务口径规则

- 3.2.1 默认包含 / 排除：订单状态、签收语义、缺失分类
- 3.2.2 结果形状：列集合、时间桶、占比与舍入
- 3.2.3 订单粒度与半连接：先按 `order_id` 聚合、`EXISTS` / `IN` 去重
- 3.2.4 时间口径：事件字段、半开区间、相对时间边界

#### 3.3 口径冻结

- 合并冻结 v1，锁定业务口径 hash，完成泄漏审查与保护单测

#### 3.4 口径注入

- 实现可开关的口径注入与 hash 落盘；关闭时逐字复现 M0 prompt

#### 3.5 运行与验收

- 复用 A0，完成 A1 的 dev 全量运行
- 输出逐题双向转移、归因变化、分层切片与成对 bootstrap 95% 置信区间
- A2（条件未触发）：仅当剩余选表 / 选列 / join 根因可由检索解决，或全量 schema 的 token / 延迟成为瓶颈时启动
- A3（可选）未启用：few-shot 只从 dev 取，逐题 leave-one-out

#### 3.6 相对时间锚点修订（A1.1，v2）

- 冻结 v2：未给截止时点的相对时间默认锚定数据最晚对应事件并包含锚点；明确题意优先
- 更新口径 hash、版本与单测
- A1.1 跑满 dev，登记相对 A1 的逐题修复与退化
- 确认 `edge_023` 修复、无系统性退化，保留 v2，M2 以 A1.1 为基线

**A1.1 验收口径**
- 主对照是 A1（v1），A0 仍为参照；A1.1 只改口径正文一个变量
- 通过后 M2 以 A1.1 为基线；“最近/最新是否包含锚点”不再作为 M2 澄清槽位

**验收门 G3**
- 最终组 dev EX 高于 M0 的 107/140，且至少一类本轮针对的口径失败减少
- 所有 `正确 → 失败` 逐条登记；无法解释的系统性退化不通过
- 每组相邻 ablation 只改一个变量，口径文本及哈希一致且可核验
- 无 `gold_error`、无 test 运行或内容泄漏、无逐题答案注入

**易错点**
- 口径、检索、few-shot 同时上 → 无法判断增益来自哪一项
- 按样本定制口径或注入逐题 SQL → 变成答案泄漏
- 用 test 调口径或 few-shot → test 失去封存意义
- 改了口径正文却不更新 hash → A1 / A2 无法复核是否同一口径

