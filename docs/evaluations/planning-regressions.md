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

以下是 v1 复验的历史命令。新版入口的冻结规则见[复验计划 v2](#复验计划-v2)。

```bash
uv run python -m scripts.evaluate_planning_retest artifacts/runs/v2-planning-retest \
  --env-file /path/to/trusted-eval.env

# 只补跑缺失题：未完成或记录不全的臂默认就会补跑，--resume 仅用于强制重跑整臂
uv run python -m scripts.evaluate_planning_retest artifacts/runs/v2-planning-retest \
  --resume --env-file /path/to/trusted-eval.env
```

入口会先做 3 次短请求的模型连通性探针（上限 20s，落 `model-probe.json`），
每完成一臂立即体检：出现超时或网关故障就把这些题移入 `contaminated-items.jsonl`、
从 `items.jsonl` 剔除并停止，补跑后用同一目录重新汇总。

归档报告已按当前代码重新离线生成，数字与记录一致（129 → 116、edge 22/22 → 21/22），
差异只在异常分类由空集变为 `unknown × 6`，旧产物没有该字段。


## 复验计划 v2

本节记录接入无候选回退前的冻结版本。新版运行需重新冻结，旧目录仍可离线复核。

[新冻结文件](planning-retest-v2.json)按哈希继承 [v1 复验计划](planning-retest-v1.json)和其参照的
[配对计划](planning-pair.json)。沿用 dev、edge、模型、修复和验收门，另冻结 Planning 的系统提示词、
排序修复提示、澄清提示、观察前缀与模型调用配置。规划调用仍是 0 次重试，单次超时取模型上限与规划剩余墙钟的较小值。

开跑和续跑先核对实际配置，运行目录的 `retest-plan.json` 存放整份合并计划。两臂 `run.json` 的
`planning_pair_id` 使用该计划的规范 JSON SHA-256，实验臂另记录 `planning.runtime`。
离线报告从目录快照重算 ID 并校验两臂元数据。提示词更新后需更新冻结指纹并使用新目录。
历史 v1 目录继续支持离线报告，历史报告沿用当时的 ID 和污染口径。

- `time_budget` 等规划额度耗尽、`tool_timeout` 和沙箱 SQL `timeout` 都保留原终态，计入 EX、执行成功率及墙钟 P95。`tool_timeout` 可来自规划剩余时间或沙箱语句限时，两者都受被测配置约束。
- `model_error`、已有的模型调用异常以及沙箱 `connection_error` 属于外部故障。本轮判无效，在线入口归档故障行并停止。故障窗口恢复后，同一配置可续跑缺失题。

```bash
uv run python -m scripts.evaluate_planning_retest artifacts/runs/v2-planning-retest-v2 \
  --env-file /path/to/trusted-eval.env

uv run python -m scripts.evaluate_planning_retest artifacts/runs/v2-planning-retest-v2 --report-only
```

## Planning v3 双臂 smoke

[冻结计划](planning-smoke-v3.json)继承 v2 和原配对配置，固定 Planning 提示词指纹、对照的
3 次重试和 60 秒单请求上限，以及 45 秒总预算中的 15 秒回退预留。冻结题单按 dev 原顺序
运行，共 12 题，其中 3 题为 edge。两臂核对来自 v1 基线的这 12 题 gold 结果指纹。
合并后的完整计划 canonical JSON SHA-256 为
`1253508b8711f8ab57ef434e99abaf405cd49b1cc5882f7e5c52519073f21268`。

- **变量**　对照使用 M2+M3，实验启用 Planning，两臂关闭 RAG。
- **假设**　日期规则和候选处理修订后，定向样例能通过原 EX 与轨迹检查。
- **预期方向**　月聚合三题保留 timestamp，日粒度保留 date，正常澄清和已验证的候选可回放。
- **验收阈值**　双臂完整、无外部故障、总体及 edge EX 不降、无 edge 执行对转错。沿用用量完整、
  token 增量 ≤20%、墙钟 P95 增量 ≤25% 的门。小样本的成本只代表本次运行。
- **不达标时**　Planning 维持默认关闭。外部故障先归档，网关恢复后在同一冻结下补缺失题。
  定向退化按逐题 EX 和轨迹核对后再决定是否全量复验。

| 检查 | 固定题目 |
| --- | --- |
| 月聚合 timestamp 与日粒度 date | `clear_008`、`ambiguous_007`、`edge_008`、`clear_099` |
| 正常澄清与错误槽位后的处理 | `ambiguous_003`、`ambiguous_010`、`ambiguous_016` |
| 已验证候选与语义边界 | `clear_001`、`edge_004`、`clear_106` |
| 历史预算耗尽或调用停滞 | `clear_089`、`edge_024` |

在仓库根目录执行。将 `/path/to/trusted-eval.env` 替换为本机可用的评测配置文件。
配置需提供 `SQLMATE_DSN`、`LLM_API_KEY` 和冻结模型 `LLM_MODEL=DeepSeek-V4-Flash-0731-W8A8`
对应的网关配置。若通过进程环境注入这些值，可省略 `--env-file`。本机已有虚拟环境时，
也可用 `.venv/bin/python` 执行以下各命令中的 Python 模块。

```bash
smoke_dir=artifacts/runs/v2-planning-smoke-v3
trusted_eval_env=/path/to/trusted-eval.env

# 离线预检，不连接数据库或模型
uv run python -m scripts.evaluate_planning_retest "$smoke_dir" --smoke --preflight-only --env-file "$trusted_eval_env"

# 校验业务库后做 3 次模型探针，每次上限 20 秒；通过才开始两臂
uv run python -m scripts.evaluate_planning_retest "$smoke_dir" --smoke --env-file "$trusted_eval_env"

# 双臂完成后，可再次离线生成报告、回放每道题
uv run python -m scripts.evaluate_planning_retest "$smoke_dir" --report-only
uv run python -m sqlmate.evaluation.planning_replay "$smoke_dir/v2-planning"
```

中断或故障题归档后，在同一目录重发第二条命令即可补缺失题。报告退出码 2 表示 smoke 验收门
未全部通过，仍可读报告。对照和实验的终态 EX 见 `planning-pairs.jsonl`。逐题按轨迹核对澄清
终态、所用候选和实际选中的 SQL。若出现 `baseline_fallback`，核对没有已验证候选或待答澄清，
以及 `fallback` 的耗时和 M3 修复。若出现重试，核对每步 `model_requests` 的次数、超时和退避
是否受 30 秒规划截止约束。自然运行没有触发的分支记为未观察。

### 2026-12-23 smoke 结果

3 次模型探针全部通过，耗时 16.661、7.765、0.226 秒。两臂元数据的配对 ID 与目录快照一致，
12 个 ID 和 gold 指纹均与冻结计划匹配。两臂 EX 与执行均为 12/12，edge 均为 3/3，八项门
全部通过。无外部故障或预算、沙箱限时终态。总 token 62,783 → 64,464（+2.68%），
单题墙钟 P95 60.731 → 50.342 秒（−17.11%）。[配对报告](../../artifacts/runs/v2-planning-smoke-v3/planning-pair-report.md)

| 样本 | 终态 EX 对照 / Planning | 轨迹复核 |
| --- | --- | --- |
| `clear_001` | 通过 / 通过 | 首个试执行通过，原候选直接提交。 |
| `clear_008` | 通过 / 通过 | 两臂月聚合列保留 `DATE_TRUNC` 的 timestamp。 |
| `ambiguous_003` | 通过 / 通过 | 两臂正常澄清，采用第 2 轮。 |
| `ambiguous_007` | 通过 / 通过 | 两臂月聚合列保留 timestamp，无追问。 |
| `ambiguous_010` | 通过 / 通过 | 两臂正常澄清，采用第 2 轮。 |
| `edge_004` | 通过 / 通过 | Planning 首个已验证候选提交，均值结果通过 EX。 |
| `edge_008` | 通过 / 通过 | 两臂月聚合列保留 timestamp。 |
| `clear_089` | 通过 / 通过 | Planning 首个已验证候选提交，本次未耗尽预算。 |
| `clear_099` | 通过 / 通过 | 两臂日粒度输出为 PostgreSQL date。 |
| `clear_106` | 通过 / 通过 | 对照两次 M3 修复后成功，Planning 首个候选即通过。 |
| `ambiguous_016` | 通过 / 通过 | Planning 首轮请求 `time_range` 后澄清降级，第 2 轮提交已验证候选。 |
| `edge_024` | 通过 / 通过 | Planning 首个已验证候选提交，本次无模型调用故障。 |

15 个规划步骤各只有一次成功请求。轨迹中的请求超时上限均在 30 秒内，续轮用共享预算的余额。
报告的 1 题回退来自 `ambiguous_016` 的 M2 澄清降级。真实运行中，Planning 无候选时的
`baseline_fallback`、模型重试与退避都未触发，相应分支由自动化回归覆盖。
[逐题配对](../../artifacts/runs/v2-planning-smoke-v3/planning-pairs.jsonl) ·
[Planning 轨迹](../../artifacts/runs/v2-planning-smoke-v3/v2-planning/items.jsonl)

维护者终端的完整 pytest 结果为 912 通过、28 跳过、1 条 FastAPI telemetry 引用
OpenTelemetry 私有模块的弃用告警，耗时 87.10 秒。

## Planning v4 dev 140 全量配对

[v4 冻结计划](planning-retest-v4.json)绑定已通过的 v3 smoke 配对 ID。合并计划沿用 smoke
的模型、seed、温度、Planning 提示词、重试、回退及探针规则。`try_sql` 沿用现有行为。
题单恢复到[原 dev 配对计划](planning-pair.json)按顺序冻结的 140 题、22 道 edge 和完整
gold 结果指纹，两臂各自校验这一指纹。整份合并计划的配对 ID 为
`bda2a410bc573dae6c74064fc05d758b1dd3d6216c70c4fffd269b63e5373129`。

- **变量**　对照 M2+M3，实验 M2+M3 加 Planning，两臂关闭 RAG，按对照、实验的顺序运行。
- **假设**　新版日期规则、候选选择与回退能在全量 dev 上维持对照的总体及 edge EX。
- **预期方向**　总体与 edge EX 持平或上升，edge 零执行对转错，开销在预算内。
- **验收阈值**　八项门为 edge 零执行对转错、总体 EX 不退、edge EX 不退、总 token 增量
  ≤20%、墙钟 P95 增量 ≤25%、完整用量、无外部故障、完整配对与可追溯终态。
- **不达标时**　保持 Planning 默认关闭。外部故障隔离后按同一冻结补缺失题。自身预算耗尽和
  沙箱限时计入当轮结果。两臂尽量安排在同一稳定窗口，报告中的窗口耗时用于评估可比性。

在仓库根目录执行。将 `trusted_eval_env` 设置为本机 smoke 使用的评测配置路径。
也可通过进程环境注入这些配置并省略 `--env-file`。

```bash
full_run=artifacts/runs/v2-planning-retest-v4
trusted_eval_env=/path/to/trusted-eval.env

# 离线核对计划、配置和目标目录
.venv/bin/python -m scripts.evaluate_planning_retest "$full_run" --full --preflight-only --env-file "$trusted_eval_env"

# 校验业务库后做 3 次探针，每次上限 20 秒；通过才依次跑双臂
.venv/bin/python -m scripts.evaluate_planning_retest "$full_run" --full --env-file "$trusted_eval_env"

# 双臂完成后可离线重出报告
.venv/bin/python -m scripts.evaluate_planning_retest "$full_run" --report-only
```

中断或故障题隔离后，在同一目录重发第二条命令补缺失题。报告退出码 2 表示冻结门未全部通过，
可直接查看 `planning-pair-report.md`。

### 2026-12-23 dev 140 离线复核

正式运行有效，**八项冻结门通过 3 项**。探针 3/3，耗时 0.376、0.255、0.229 秒。
两臂 140 条记录均完整且按冻结顺序落盘，包含同一组 22 道 edge。两臂的 gold 结果指纹、
元数据和完整快照配对 ID 均匹配，未记录外部调用故障。将产物复制到临时目录后离线重出报告，
Markdown、JSON 汇总和逐题 JSONL 与原件逐字节一致。复核只使用留存的 EX 和轨迹。
[配对报告](../../artifacts/runs/v2-planning-retest-v4/planning-pair-report.md)

| 冻结门 | 判定 | 复核证据 |
| --- | --- | --- |
| 无 edge 执行对转错 | 未通过 | 22/22 → 21/22，唯一执行退化为 `edge_003`。 |
| 总体 EX 不退 | 未通过 | 127/140 → 126/140，错转对 3、对转错 4。 |
| edge EX 不退 | 未通过 | 21/22 → 18/22，错转对 0、对转错 3。 |
| 总 token 增量 ≤20% | 未通过 | 对照 621,272，实验缺 `edge_003` 的回退模型用量，无法计算增量。 |
| 墙钟 P95 增量 ≤25% | 通过 | 57.448 → 32.839 秒（−42.84%），两臂依次运行。 |
| 模型用量完整 | 未通过 | 仅 `edge_003` 缺用量。 |
| 无外部调用故障污染 | 通过 | 双臂 0 条。6 道规划预算耗尽按冻结口径计分。 |
| 完整配对与可追溯终态 | 通过 | 顺序、分组、gold、EX 和采用的候选均通过回读校验。 |

| EX 翻转 | 样本 | 落盘 SQL 或轨迹差异 |
| --- | --- | --- |
| 对转错 | `edge_003` | 规划用完约 30 秒仍无候选，基线回退用完约 15 秒仍无 SQL。 |
| 对转错 | `clear_038` | 按订单和卖家回连明细，回连条件缺商品品类，州别 × 品类汇总可能混入其他品类的金额。 |
| 对转错 | `edge_015` | 提交的候选添加了品类非空过滤，gold 保留 NULL 品类组。 |
| 对转错 | `edge_027` | 回退 SQL 用 `SUM(order_item_id)` 输出件数，gold 按行计数。 |
| 错转对 | `clear_092` | Planning 分别按客户统计纯信用卡订单和混合支付订单，纠正了对照在同一订单上同时匹配两类支付的连接。 |
| 错转对 | `clear_121` | Planning 从已购品类筛选未购商品，用全站销量排名。 |
| 错转对 | `ambiguous_027` | 两臂均澄清降级，Planning 采用商品金额 `SUM(order_items.price)`，对照采用支付金额。 |

**重试。** 162 个规划步骤共记录 162 次请求，156 次成功，6 次在规划截止时以 `timeout`
结束。6 次均记为本地 `time_budget`，每步均只有 1 次请求，未进入规划重试或退避。
`clear_097` 的第 2 步只获约 0.458 秒请求额度，其余 5 道预算耗尽题均卡在首步约 30 秒。
此计数覆盖规划模型逐次轨迹。对照与基线回退的 SDK 内部请求次数没有逐次落盘。

**回退。** 报告的 12 题是 6 道 `baseline_fallback` 与 7 道澄清降级的并集，
`edge_003` 同时命中两类。6 道基线回退启动时均剩约 15 秒，其中 5 道最终执行成功。
`clear_080`、`clear_091`、`ambiguous_046` 回退生成后 EX 通过。
`clear_097` 回退生成触发一次 M3，恢复执行但 EX 失败，双臂该题均错。
`edge_027` 回退后 SQL 可执行，因聚合口径对转错。
`edge_003` 回退耗尽预算，终态无 SQL、无回退模型用量。
[逐题配对](../../artifacts/runs/v2-planning-retest-v4/planning-pairs.jsonl) ·
[Planning 轨迹](../../artifacts/runs/v2-planning-retest-v4/v2-planning/items.jsonl)

## Planning v5 必做探查 dev 140 配对

[v5 冻结配置](planning-retest-v5.json)绑定 [宿主机资格 smoke](../../artifacts/runs/v2-planning-probe-route-smoke-20261227-163326/comparison.md)的当前 Planning 运行参数及规则源码指纹。v4 提供同一批 dev 140 道题、22 道 edge、题序、全量库行数及完整 gold 指纹。两臂依次运行 M2+M3 和 M2+M3 加 Planning，关闭 RAG，共用 20 RPM 滚动限速。模型为 DeepSeek-V4-Flash-0731-W8A8，seed 42，温度 0，关闭 thinking。

验收沿用 v4 的总体与 edge EX 不退、edge 执行零对转错、总 token 增量 ≤20%、逐题端到端墙钟 P95 增量 ≤25%、模型用量完整、无外部调用故障污染及完整配对与可追溯终态。v5 加入总体终态执行成功率不退，合计九项门。两臂各跑一次完整 dev，test 保持封存。

配对 ID 为 `3707556fbee45452c2b1dcd1e174e04bf94529cb1e3b1f26755aaa8e961ac758`。[实验卡和完整计划](../../artifacts/runs/v2-planning-retest-v5/experiment.md)

在宿主机仓库根目录沿用上次 smoke 的配置执行：

```bash
run=artifacts/runs/v2-planning-retest-v5
export SQLMATE_MODEL_HTTP_PACING=1 LLM_HTTP_RPM=20
export SQLMATE_MODEL_HTTP_TRACE="$run/model-http.jsonl"

# 离线核对当前源码、宿主机配置和配对目录
.venv/bin/python -m scripts.evaluate_planning_retest "$run" --probe-route-full --preflight-only --env-file .env

# 校验全量库，做 3 次模型探针，再在同一进程中依次运行两臂
.venv/bin/python -m scripts.evaluate_planning_retest "$run" --probe-route-full --env-file .env

# 从两臂产物离线重建报告
.venv/bin/python -m scripts.evaluate_planning_retest "$run" --report-only
```

报告 `planning-pair-report.md` 给出九项门及总体、edge 指标，`planning-pair-summary.json`、`planning-pairs.jsonl` 和两臂的 `items.jsonl` 保留详细结果。退出码 0 表示全部通过，2 表示报告已生成且有门未通过，1 表示配对未完成或无效。中断或外部故障题归档后，使用同一目录重发实跑命令补缺失题。

## HTTP 逐请求复验

复用 v4 的 dev 140 冻结计划、题序、两臂和预算。只在设置 `SQLMATE_MODEL_HTTP_TRACE`
时为同步模型客户端落盘请求轨迹。澄清、规划、生成、回退及修复共用同一进程序号，每次 SDK
重试单独计数。日志包括发起时间、响应头耗时、可观测的完成耗时、HTTP 状态、Retry-After
和响应中的实际用量。截止后仍在途的请求可能只有发起记录。日志不包含密钥和消息正文。

```bash
run=artifacts/runs/v2-planning-gateway-http
SQLMATE_MODEL_HTTP_TRACE="$run/model-http.jsonl" \
  .venv/bin/python -m scripts.evaluate_planning_retest "$run" --full --env-file .env
.venv/bin/python -m scripts.report_model_http "$run/model-http.jsonl" > "$run/model-http-summary.json"
```

上述命令在具备原网关和业务库配置的本机终端执行。摘要默认将可观测耗时至少 10 秒的请求
列为慢请求，并与较快的成功请求比较。按同一网关、同一次进程执行计算当前请求距第 5 个和
第 10 个此前请求发起的时间，包含此前已失败或仍在途的请求。阶段分组用于检查是否由单个
阶段的耗时差异驱动。样本不足或进程重启后的窗口留空。观察到节奏相关性仍需和 429、
Retry-After 及请求阶段一同判断。

### 共享限速与 429 退避复验

- 变量：两臂都启用进程内、按网关主机共享的 HTTP 限速。题单、模型、重试次数、超时和预算沿用 v4。
- 假设：让每个实际请求经同一个限速器，并在收到 429 后共享冷却时间，可以减少密集请求导致的拒绝。
- 预期方向：相比未限速对照臂的 66/428 条 429，启用限速后的对照臂 429 次数和比例下降。
- 验收：双臂完成 dev 140，Planning 的 `edge_003` 在原预算内产出通过沙箱执行的 SQL，记录实际用量及 EX。
- 不达标：保持限速实验开关默认关闭，结合 HTTP 日志、限速等待和题目终态定位瓶颈。

设置 `SQLMATE_MODEL_HTTP_PACING=1` 后，每个请求（含 SDK 重试）发出前至少间隔 1.1 秒。
429 使用有效的正数 Retry-After；缺失或无效时共享冷却 10 秒。已有更长的冷却保留。
规划和回退的等待计入原有截止时间，剩余时间内无法发起的请求不进入 HTTP 日志计数。
日志将限速等待和 HTTP 耗时分开。原未限速产物保留在 `v2-planning-gateway-http`。

```bash
run=artifacts/runs/v2-planning-gateway-paced
SQLMATE_MODEL_HTTP_PACING=1 SQLMATE_MODEL_HTTP_TRACE="$run/model-http.jsonl" \
  .venv/bin/python -m scripts.evaluate_planning_retest "$run" --full --env-file .env
.venv/bin/python -m scripts.report_model_http "$run/model-http.jsonl" > "$run/model-http-summary.json"
```

### 滚动 20 RPM 复验

按 [D21](../decisions/d21.md) 改为对同一网关共享滚动 60 秒计数，默认 `LLM_HTTP_RPM=20`。
沿用同一 dev 140 题单与原超时、预算和 429 共享退避。对照前两轮的 66/428 次未限速 429
及固定间隔复验的 2/376 次对照和 0/382 次 Planning 429。验收同时核对滚动峰值不超过 20，
两臂各有 140 条终态，以及 `edge_003` 的沙箱执行、EX、实际用量和墙钟。

```bash
run=artifacts/runs/v2-planning-gateway-20rpm
SQLMATE_MODEL_HTTP_PACING=1 LLM_HTTP_RPM=20 SQLMATE_MODEL_HTTP_TRACE="$run/model-http.jsonl" \
  .venv/bin/python -m scripts.evaluate_planning_retest "$run" --full --env-file .env
.venv/bin/python -m scripts.report_model_http "$run/model-http.jsonl" > "$run/model-http-summary.json"
```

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



## 复验第二轮（2026-12-22）：判定无效

在 `artifacts/runs/v2-planning-retest-current/` 用同一冻结计划跑完两臂 140 题。
对照 129/140、实验 102/140，对转错 28 题。复核后判本轮**无效**，不作为 Planning 结论。

| 成因 | 题数 | 证据 |
|---|---:|---|
| 规划预算/工具超时 | 12 | 11 次 `time_budget`、1 次 `tool_timeout`；单次调用耗时 45.0–45.1s、token 为 0；这 12 题在对照臂全部 EX 通过 |
| 提示词漂移导致的语义回归 | 16 | 其中 13 道把月粒度 `date_trunc(...)` 写成 `::date`，与 gold 的 timestamp 判不等；`clear_009` 改用 `AVG(date - date)` 整数天，gold 是 `EXTRACT(EPOCH)/86400` |

两处结构性成因：

1. **两臂的重试预算不对称**。对照走 `create_chat_model(max_retries=3, timeout=60)`；
   规划臂由 `runner.evaluate_file(planning=True)` 传 `model=None`，`plan_query` 每步重建模型并
   写死 `llm_max_retries=0`、`llm_timeout=min(60, 剩余预算≤45s)`。本轮慢窗口下对照臂单轮耗时
   P95 46.3s、max 69.7s 仍能靠重试完成，规划臂一次卡住即 0 候选。
2. **规划无候选不回退**。`clarify.loop._generate_turn` 在规划终态无候选时直接返回空 SQL 与
   `planning_*` 错误码，不回到基线单轮生成，M2 的「降级不降低基线正确率」保证在这条路径失效。

提示词漂移之所以没被发现，是因为冻结口径只哈希 `generate.SYSTEM_PROMPT`；
`planning._SYSTEM_PROMPT` 不在任何冻结字段里。同臂两轮 EX 翻转 33 题、对照只翻 2 题，
翻转集中的 `clear_008`/`ambiguous_007`/`edge_008` 都是新加的日期规则被扩大到月粒度聚合。

本轮修复（脚本层与提示词，未改规划的重试与回退）：

- `infra_failures()` 把 `time_budget`/`tool_timeout`/`model_error` 终止与
  `planning_time_budget`/`planning_tool_timeout`/`planning_model_error` 错误码并入网关瞬时错误，
  报告先输出「运行有效性」，命中写 `invalid-run.json`，八项门均不判定。
- 运行入口每臂跑完即体检：命中则把故障题追加到 `contaminated-items.jsonl`、从 `items.jsonl`
  剔除并停止；`needs_rerun()` 让记录不全的臂自动补跑，`--resume` 只用于强制重跑。
- 跑前对模型发 3 次短请求（上限 20s），结果落 `model-probe.json`；慢窗口直接拒绝开跑。
- 报告新增两臂单轮耗时 P50/P95/max，标注「不同时间窗，仅作可比性参考」，避免把网关漂移
  当成代码差异。
- 提示词收窄为「只有题干要求按天或按日期展示时才输出 `date`；按月、季、年聚合保留
  `DATE_TRUNC` 的 timestamp」，改动在 `sqlmate/agent/planning/loop.py`。

该轮留下了对齐重试、无候选回退和冻结 Planning 提示词三项工作。三项已接入
[Planning v3 双臂 smoke](#2026-12-23-smoke-结果)的冻结计划，并沿用到
[Planning v4 dev 140 全量配对](#planning-v4-dev-140-全量配对)。



