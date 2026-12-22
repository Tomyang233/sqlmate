# v2.2.4 逐题退化归因与复验提案

依据 [逐题配对](../../artifacts/runs/v2-planning-pair/planning-pairs.jsonl)、
两臂既有 attempts 和实验组规划轨迹。保留原 EX 裁决。13 道对转错中，5 道有模型
调用故障、4 道提交了可执行但结果不一致的 SQL、2 道问错澄清槽位、1 道动作无效、
1 道重复动作终止。以下结论来自落盘证据，未重新执行 SQL。

| 题目 | 归因与轨迹证据 |
|---|---|
| clear_003 | 首次模型调用约 45.06 秒后返回 model_error，未产生候选。耗时接近限时，旧轨迹无法确认异常类型。 |
| clear_012 | 首次模型调用约 0.048 秒后返回 model_error，未产生候选，用量不完整。无法定位网关故障类别。 |
| clear_013 | 首次模型调用约 0.050 秒后返回 model_error，未产生候选，用量不完整。无法定位网关故障类别。 |
| ambiguous_048 | 首轮约 45.05 秒后 model_error；用户选项匹配，续轮因共享墙钟耗尽未调用模型，最终首轮无候选。 |
| edge_024 | 首次模型调用约 45.06 秒后 model_error，未产生候选。这是实验组唯一未成功执行的 edge。 |
| edge_004 | 分母口径变化。实验从 orders 左连明细，把无商品明细的订单作为零件订单计入均值；对照只聚合存在明细的订单。 |
| clear_099 | 同样返回 3 行，实验的日期列为 DATE_TRUNC 的 timestamp，缺少对照与 gold 的 date 转型。计数也由按订单去重改为 COUNT(*)；现有证据不足以把全部差异归给计数。 |
| ambiguous_050 | 漏掉商品品类 IS NOT NULL 过滤，额外聚合空品类，实验 74 行、gold 73 行。 |
| edge_023 | 上界从包含最晚下单时间的 <= 改成 <，排除了最晚时刻的订单。 |
| ambiguous_016 | 直接请求 time_range，实际槽位是 time_granularity。oracle 拒答，首轮又没有已验证候选，回退无结果。 |
| ambiguous_017 | 同样把时间分桶粒度问成 time_range。oracle 拒答，首轮没有已验证候选。 |
| clear_089 | 首个响应被判 invalid_action，未派发工具。输出恰达 1024 token 上限，截断是可能原因，旧产物没有原文或结束标记可确认。 |
| clear_106 | 两次候选试执行均返回 column_not_found；查询 schema 后再次提交被重复动作规则拦截。此前没有成功候选。具体缺失列未落盘。 |

后续轨迹的失败步骤可含固定枚举 model_error_category，取值为 rate_limit、timeout
或 other。终止原因保留 model_error，旧记录展示为 unknown。异常文本、响应体、
请求地址和凭据均不进入该字段。

## 下一轮复验建议

保留本次 v2.2.4 失败结论和原始产物。下一轮开跑前在新目录冻结以下口径，本提案
暂未生效：

1. 同批 dev 140 和固定 edge 22 继续用于回归。edge 执行成功改为配对非劣门，
   容忍度 0 题，要求实验组没有任何对照成功而实验失败的 edge。对照为 22/22
   时实验也须为 22/22。总体 EX 及 edge EX 均不得下降。
2. 收益另设独立门。若要宣称提高 edge 执行成功率，先冻结一个未参与修订调参的
   挑战集及全量运行规则，要求同批配对净增至少 1 题并公开分母、双向翻转和区间。
   挑战集对照仍满分时仅能判断非退化。历史退化题可做定向回归，封存 test 不使用。
3. 沿用 token 增量至多 20%、P95 增量至多 25% 的门。先用脱敏类别和可信运行日志
   排查模型故障，正式配对要求完整用量和零模型调用故障。保留失败记录及其样本
   分母。优先验证澄清弃权时的可用候选、重复失败后的明确回退，以及日期类型、NULL
   分组和时间边界的语义检查。

## 独立冻结文件

- [复验计划 v1](planning-retest-v1.json)冻结原 dev 140、edge 22 和零退化门。只要任一
  对照成功的 edge 在实验组执行失败，该门即失败，即使其他题转为成功。总体及 edge EX
  都须持平或上升。其余协议以原计划哈希固定，旧报告和旧验收维持原口径。
- [挑战集计划 v1](planning-challenge-v1.json)单独冻结了 6 道新题、gold SQL、顺序与哈希。
  挑战结果不并入 dev 140。该集仅作探索，升幅需报告执行翻转和配对区间。对照满分时仅
  判非退化。正式开跑前须经沙箱验证全部 gold，验证后再开始两臂。冻结后样本不参与调参。
- 原有 v2.2.4 配对入口仍按原冻结计划判门。本轮只冻结新口径，未生成复验结果。


## 三题定向诊断结果

核对了 [诊断摘要](../../artifacts/runs/v2-planning-retest-diagnostic/diagnostic-summary.json)
及 [逐题轨迹](../../artifacts/runs/v2-planning-retest-diagnostic/items.jsonl)。
ambiguous_016、ambiguous_017 均问错槽位并弃权，第 2 轮各试执行一次并提交，EX 通过。
clear_106 的两次试执行均为 column_not_found，第 3 步读取 schema，第 4 步拦截
重复失败候选且未派发，第 5 步模型异常分类为 timeout，累计约 45.05 秒后结束，
无可提交候选。此次验证了重复拦截和超时分类，未验证重复拦截后的实际修订成功。
定向结果不计入正式配对，原 v2.2.4 验收结论保留。


## clear_106 SQL 根因

单题复跑的两条落盘候选均在同层 ORDER BY CASE 内引用 SELECT 输出别名
arrival_category。该名字不是输入表列，PostgreSQL 仅允许将同层输出别名单独用作
排序项。orders 的签收及预计送达列均存在。第一条另有时间戳直接比较及只保留同日
的过滤问题，第二条已修正日期口径但仍保留错误排序。修复为 column_not_found
提供固定的作用域提示，引导在外层对 CTE 输入列排序。未回灌原始数据库异常、
未修改冻结预算。本次结论来自静态核对及模拟回归。
[PostgreSQL 16 ORDER BY 说明](https://www.postgresql.org/docs/16/queries-order.html)

别名提示版宿主机单题复跑已完成。前两次试执行仍报 column_not_found，第三条候选
将 arrival_category 作为子查询输出并在外层排序，执行与 EX 均通过。3 步、3 次
工具调用、2 次修订、8,851 token、8.49 秒，无模型异常。该次未触发重复拦截，
仅验证收到修订提示后的单题恢复，原配对结论保留。


## 预算耗尽与模型故障的归因修正

回读落盘耗时后，v2.2.4 配对里 6 题 `model_error` 可分成两类：`clear_003`、
`clear_119`、`ambiguous_048`、`edge_024` 是首次模型调用跑满 45.05 秒后中断，
`clear_012`、`clear_013` 才是 0.05 秒内的即时失败。前者是本题墙钟已被截断，
不是网关故障；旧轨迹的 `model_error_category` 一律显示 `unknown`。
[复验三题诊断](../../artifacts/runs/v2-planning-retest-v1-20261221-192302-diagnostic/diagnostic-summary.json)
同理：clear_106 首步 40.31 秒、次步 3.68 秒，第三步只剩约 1 秒，调用立即超时
并记为 `model_error`。

`plan_query` 现在把「异常类别为 timeout 且已到本题截止时间」计为 `time_budget`，
该步状态记为 `budget_exhausted`，脱敏的 `model_error_category` 保留；未到截止时间
的超时仍计 `model_error`。修正只改变终止归因，不改变候选选用、EX、预算和落盘字段
结构，也不改动 `schema_hash`、`system_prompt_hash`、`business_semantics_hash`。

复验入口 [evaluate_planning_retest.py](../../scripts/evaluate_planning_retest.py)读取
[复验计划 v1](planning-retest-v1.json)，把零退化门翻译成报告口径，其余字段沿用参照
计划，运行目录额外落盘 `retest-plan.json`。挑战集本轮不运行。

```bash
uv run python -m scripts.evaluate_planning_retest artifacts/runs/v2-planning-retest \
  --env-file /path/to/trusted-eval.env

# 剔除故障记录后只补跑缺失题：已完成的臂也会续跑
uv run python -m scripts.evaluate_planning_retest artifacts/runs/v2-planning-retest \
  --resume --env-file /path/to/trusted-eval.env
```

归档报告已按当前代码重新离线生成，数字与记录一致（129 → 116、edge 22/22 → 21/22），
差异只在异常分类由空集变为 `unknown × 6`，旧产物没有该字段。


## 复验首轮运行

用该入口在 `artifacts/runs/v2-planning-retest/` 跑完两臂 140 题。第 2–7 题
（clear_002–clear_007）连续 6 条 `rate_limit`，每条 0.08–0.10 秒，属于网关限流突发，
同时触发「无模型调用故障污染」与「模型用量完整」两项失效。这 6 条记录另存为
`contaminated-items.jsonl`，本轮报告与汇总另存为 `contaminated-report.md`、
`contaminated-summary.json`，并从 `v2-planning/items.jsonl` 剔除，待 `--resume` 重跑。

受污染轮次的其余结果：

- edge 执行成功 22/22 → 22/22，edge EX 20/22 → 20/22，零翻转，两项 edge 门通过。
- 总体 EX 127 → 119。11 道对转错中 6 道就是上述限流题，其余为 clear_089、clear_097、
  clear_099、ambiguous_013、ambiguous_050；错转对 3 道。
- clear_106 在实验组 7.78 秒通过，别名作用域提示消除了上一轮的对转错。
- clear_089 首次模型调用跑满 45.06 秒，终态记为 `planning_time_budget`，归因修正生效。
- 墙钟 P95 42.265s → 32.718s（−22.59%）。
- 实验组总 token 因 6 条零用量记录无法求和，token 门须等干净轮次判定。

## 补跑后的干净结果

剔除后以 `--resume` 只补跑这 6 题，全部执行并判定通过，实验组无模型故障、用量完整。
[最终报告](../../artifacts/runs/v2-planning-retest/planning-pair-report.md)、
[汇总](../../artifacts/runs/v2-planning-retest/planning-pair-summary.json)与
[逐题配对](../../artifacts/runs/v2-planning-retest/planning-pairs.jsonl)已落盘。

| 分组 | 样本量 | 执行成功 对照 → 实验 | EX 对照 → 实验 | 错转对 | 对转错 |
|---|---:|---:|---:|---:|---:|
| 总体 | 140 | 139 → 139 | 127 → 125 | 3 | 5 |
| edge | 22 | 22/22 → 22/22 | 20/22 → 20/22 | 0 | 0 |

七项门通过六项：edge 执行成功率不退、edge EX 不退、总 token 增量（+0.65%）、
墙钟 P95（42.265s → 32.718s，−22.59%）、完整配对与可追溯终态、无模型故障、用量完整。
未通过的是「总体 EX 不退」：净 −2 题，成对 bootstrap（seed 42、2000 次）95% 区间
−5.71 至 +2.14 pp，含 0，不能与噪声区分，但零容忍门的判据只有符号。

- 错转对：clear_092、clear_106、clear_121，其中 clear_106 由别名作用域提示修复。
- 对转错：clear_089 首轮 45 秒内未产出候选，终态 `planning_time_budget`；clear_097 把
  输出标签写成 weekend/weekday，结果集与 gold 不等；clear_099 保留 `DATE_TRUNC` 的
  timestamp 且用 `COUNT(*)` 取代去重计数；ambiguous_013 用 `COUNT(*)` 取代
  `COUNT(DISTINCT order_id)`；ambiguous_050 漏掉品类 `IS NOT NULL`，多出空品类一行。
- 收益门仍是结构性的：对照 edge 已 22/22，严格上升在数学上不可满足。本次只能判非退化，
  且总体 EX 净降 2 题，Planning 保持默认关闭。v2.2.4 的结论由「运行无效」更新为
  「干净轮次下 edge 不退、总体 EX 净降 2 题」。



