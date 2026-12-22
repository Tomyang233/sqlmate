# Planning 工具契约 v1

服务端为每道题创建一个 `sqlmate.agent.planning_tools.PlanningTools`，调用
`call(name, arguments)`。参数为对象，参数名区分大小写，额外字段会被拒绝。
每次数据库调用沿用沙箱的只读连接和语句超时。服务端可将超时设为
1–5000 毫秒，模型参数无权覆盖。

| 工具 | 参数 | 观察值 |
|---|---|---|
| `schema` | `table`，静态摘要与沙箱白名单共有的表名 | 单表的现有 schema 摘要，包括列、类型和约束 |
| `sample_values` | `table`、`column`，可选整数 `limit`（1–10，默认 10） | `values` 和 `truncated`。每行一项，非空值转成文本并由数据库截到 256 字符。样本可包含空值和重复值，顺序由数据库决定 |
| `try_sql` | `sql`，最多 16384 字符的非空候选 SQL | `row_count` 和 `truncated`。候选经过沙箱的语句与表校验，最多保留 1000 行 |
| `inspect_shape` | 空对象 | 最近一次成功试执行的 `row_count`、`truncated`、总列数 `column_count`、`columns_truncated`。前 64 列按输出顺序返回 `name`、PostgreSQL `type_oid`（不可用时为 null）和 `null_count` |

形状摘要的行数与空值计数均以沙箱保留的行计算。形状检查可重复读取，
采样不会替换候选结果。参数字段通过校验后，一次新的试执行会先清除之前缓存的候选。

`ToolResult` 包含 `status`、可选的 `observation` 和可选的 `error_code`。
`ok` 表示有结果，`empty` 表示成功执行且零行，`no_result` 表示暂无可检查的候选。
`invalid_call` 表示工具名或参数非法，`out_of_scope` 表示结构化表列参数越界，
`rejected` 表示沙箱拒绝候选，`timeout` 表示语句超时，
`database_error` 包含执行或连接错误。失败仅带结构化错误码，原始异常留在沙箱边界内。
返回数据只作为观察值。此契约适用于 v2.2.1，规划循环接入见 v2.2.2。

## 多步规划与回退

服务端配置 `PLANNING_ENABLED=true` 后，会话首轮和澄清后生成使用规划循环。开关
默认关闭。内存会话和持久化会话图都在首问确定配置，等待作答时保存首轮与已用额度，
恢复时只运行续轮。其他调用方可以给 `run_clarification` 传入 `PlanningLimits`。

| 服务端配置 | 默认值 | 计数口径 |
|---|---:|---|
| `PLANNING_MAX_STEPS` | 10 | 每次请求模型一次决策计一步 |
| `PLANNING_MAX_TOOL_CALLS` | 8 | 每次派发工具计一次，含提交时隐式试执行 |
| `PLANNING_MAX_TOKENS` | 48000 | 累计模型响应报告的输入和输出 token。每步对提示词保守预留额度，输出最多 1024 token。模型缺失用量时停止 |
| `PLANNING_TIMEOUT_S` | 45 | 规划运行所耗墙钟时间，含模型、工具、连接池等待和模型客户端初始化。用户作答等待不计入 |

每次调用前检查适用的余额。模型请求关闭传输重试，客户端超时取配置和剩余时间的较小值。
沙箱限制连接池等待并在拿到连接后重新计算语句超时。同步调用返回时再次检查时限，
超时后结束规划，只可回退到截止前已验证的候选。模型网关实际用量按响应结算，超过
额度的响应直接终止规划。

既有 M2 歧义检测仍先运行，检测消耗单独统计。在线修订与采样、试执行共享规划额度，
每个澄清轮次可试执行一个首候选，每题最多 **2 次修订**（沿用 M3 默认修复次数）。
在线规划结束后没有额外的修复循环。离线配对两臂保留 M3 配置，实验组规划修订消耗
该配置的修订额度。[配对配置](evaluations/planning-pair.md)已冻结。

- 模型可以直接提交 SQL，也可以调用工具。提交当轮已成功试执行的同一 SQL 时复用结果，
  合法零行候选可直接结束。工具观察可用于修订，成功执行只证明候选可执行。
- 需要确认口径时，首轮只能请求现有协议中的槽位，选项由服务端构造。M2 已确认的歧义槽位优先。
  第二轮按用户选项重生成并共享首轮剩余额度。
- 候选 SQL 的可修订失败会回灌结构化错误码；非法工具、重复动作、探查失败、连接失败、
  超时和预算耗尽会停止。停止时采用当轮最近一次成功试执行的候选。无候选时沿用失败结果，
  已进入澄清的题按澄清协议继续。澄清后无可用候选时沿用既有首轮回退规则。
- 试执行和探查均留在一次生成轮内。模型提示词和终止决策只访问在线问题、用户口径、业务
  上下文、工具观察和服务器预算。评测产物轨迹由 v2.2.3 接入。

## 运行产物与离线回放

开发集诊断可显式启用规划。例如从 smoke 数据集跑一条并使用新的运行目录：

```bash
uv run python -m sqlmate.evaluation.cli --planning --clarify --stage v2-planning --limit 1
uv run python -m sqlmate.evaluation.planning_replay artifacts/runs/<run-id>
uv run python -m sqlmate.evaluation.planning_replay artifacts/runs/<run-id> --sample-id <sample-id>
```

回放按 JSON Lines 输出，可读取整个运行目录或定位单题。它读取原有 EX 结果与
`clarify.final_turn`，不重试模型、不重跑 SQL。旧产物无规划配置和轨迹时按关闭展示。
规划评测通过 `--planning` 启用，在线服务通过 `PLANNING_ENABLED` 启用。

| 字段 | 含义 |
|---|---|
| `run.json.planning` | `enabled`，启用时附带 `tool_contract_version`、`trace_version` 和有效 `budget`。续跑时要求一致 |
| `attempts[].planning.version` | 轨迹版本，当前为 1。关闭规划时原有 attempt 省略该字段 |
| `attempts[].planning.steps[]` | 按题内递增的 `step` 记录决策 `action`、`status`、耗时及累计 `budget`。工具步骤附带 `tool`，记录白名单参数、是否派发、工具状态、摘要、耗时和结构化错误码 |
| `steps[].candidate_sql` | 已交给沙箱试执行的候选 SQL。以脱敏后的原始候选保存，包括沙箱拒绝的候选。复用提交使用 `candidate_step` 引用原步骤 |
| `attempts[].planning.terminal` | 本轮停止 `reason`、采用方式 `selection`、最终额度使用量 `budget`，以及采用候选的 `selected_step`。由 `clarify.final_turn` 确定实际采用的轮次 |

轨迹只保存采样条数和截断标记、schema 列数、结果形状摘要与结构化错误码。工具观察的
原始采样值、结果行、原始参数对象、模型文本和数据库诊断不落盘。候选 SQL 中已用于
查询的业务字面量随 SQL 保留，连接凭据和密钥格式脱敏。

自动化样例通过真实记录器落盘后再回放：

- **成功**。第 1 步采样，第 2 步试执行返回列不存在，第 3 步执行修订后的候选，第 4 步检查形状，
  第 5 步提交并引用第 3 步。保持一个 attempt，终止原因为 `submitted`，累计四次工具调用。
- **回退**。第一轮试执行成功后进入澄清，第二轮试执行超时，第二条 attempt 保留
  `tool_timeout` 和失败候选。续轮沿用首轮预算，`clarify.final_turn=1` 指向实际采用的首轮结果。

规划模型调用失败步骤可选记录 `model_error_category`，值为 `rate_limit`、
`timeout` 或 `other`。旧轨迹缺省为未知，终止原因仍为 `model_error`。

澄清弃权时优先采用已验证的首轮候选。首轮无可用候选时，可在原剩余额度内续跑
一轮，不注入选项，也不再发起规划澄清。若续轮成功，终态采用续轮并保留 degraded
澄清状态。重复提交已失败的 SQL 时，若当前没有可回退候选且修订与工具仍有额度，
最多给一次模型决策机会修订，重复 SQL 本身不再执行。
