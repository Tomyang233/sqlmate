# 在线 API 契约

[架构总览](../architecture.md) · [Agent 运行流程](agent-flow.md) · [架构契约与运行约束](contracts.md)

> 阶段 8.1 冻结。本页是后端 `/api/*` 的唯一契约来源：端点、SSE 事件、错误码与会话状态机。
> FastAPI 自带的 `/docs` 与 `/openapi.json` **只覆盖请求体 schema**（Pydantic 模型与状态码声明），
> 不描述 SSE 事件名、事件顺序与 payload、错误码取值和会话状态机，不能当作完整契约使用。
>
> 事件名与错误码收敛在 [contract.py](../../sqlmate/web/contract.py) 常量里，
> 本页事件表与错误码表由 `tests/unit/test_web_contract.py` 与常量逐项比对，改一处必须同步改另一处。

## 端点

所有端点只返回 JSON 或 `text/event-stream`；后端不托管页面，前端在独立仓库
（`../sqlmate_frontend`，hash 路由 `#/chat`、`#/evidence`）。请求体上限 16KB
（`WEB_REQUEST_MAX_BYTES`），超限由最外层中间件直接回 413。

| 方法 | 路径 | 请求体 / 参数 | 成功响应 | 失败响应 | 鉴权与限流 |
|---|---|---|---|---|---|
| GET | `/` | 无 | 200：`service` / `docs` / `health` | — | 无 |
| GET | `/api/health` | 无 | 200：`ok`、`sessions`、`session_backend` | — | 无；不碰数据库与模型 |
| GET | `/api/health/live` | 无 | 200：`{"ok":true,"status":"live"}` | — | 无；只证明进程可响应 |
| GET | `/api/health/ready` | 无 | 200：`status`、`ok`、`components`（database / state_store / artifacts / session_graph） | 503：同一结构，`status=fail` | 无；探针不调用 LLM、不执行用户 SQL |
| GET | `/api/meta` | 无 | 200：`demo_trimmed`、`snapshot_id`、`created_at`、`note`、`session_persistent`；快照探测失败也返回 200，字段置 `null` | — | 无；只读一次元数据 |
| GET | `/api/metrics/summary` | query：`days`（默认 7）、`env` | 200：请求量、P95 延迟、拦截、token 与成本 | 400 `invalid_window`、401 `metrics_unauthorized`、429 `rate_limited`、503 `metrics_unavailable` | 配置 `WEB_METRICS_TOKEN` 时校验 `X-Metrics-Token`；限流 scope `metrics` |
| GET | `/api/evidence/runs` | 无 | 200：`runs`（已完成、dev 全量、产物齐全的 run） | 429 `rate_limited` | 限流 scope `evidence` |
| GET | `/api/evidence` | query：`run_id`、`baseline_run_id`（可选） | 200：证据聚合（问题理解、澄清、答案与 4 个折叠组） | 400 / 404：`detail` 为字符串，无错误码；429 `rate_limited` | 限流 scope `evidence`；只读 `artifacts/runs/` |
| POST | `/api/ask` | `question`（必填）、`session_id`（可选，缺省由服务端生成）、`customer_unique_id`（可选） | 200：SSE，见事件表 | 413 `payload_too_large`、429 `rate_limited`；业务错误以 SSE `error` 事件下发 | 限流按 (IP, `session_id` 或 `anon`)；每日 token 预算按 IP |
| POST | `/api/answer` | `session_id`、`slot`、`option_id`（均必填） | 200：SSE，从待答澄清续跑 | 413 `payload_too_large`、429 `rate_limited`；业务错误以 SSE `error` 事件下发 | 限流按 (IP, `session_id`)；每日 token 预算按 IP |

限流为固定窗口 60 秒（`WEB_RATE_LIMIT_PER_MINUTE`，默认 20 次），超限 HTTP 429；
每日预算默认 200000 token（`WEB_DAILY_TOKEN_BUDGET`），耗尽时 `/api/ask` 与 `/api/answer`
都以 SSE `error` 下发 `budget_exhausted`，不静默重试。`WEB_STATE_DSN` 配置时计数落
`olist_state` 库，多 worker 一致；未配置时退化为单进程内存（仅本地开发）。

三种错误响应体并存，前端按形态区分：

```text
HTTP 413 / 未处理异常          {"error": {"code": "...", "message": "..."}}
HTTP 4xx（校验、限流、鉴权）    {"detail": {"code": "...", "message": "...", "retry_after_s"?: 数字}}
HTTP 400 / 404（证据页）        {"detail": "字符串说明"}
SSE 业务错误                    event: error + {"session_id", "code", "message"}
```

## SSE 事件

`/api/ask` 与 `/api/answer` 都返回 `text/event-stream`：`Cache-Control: no-cache`、
`X-Accel-Buffering: no`（反代不缓冲），空闲 15 秒发送 `: keep-alive` 注释帧。
除注释帧外，每个事件的 `data` 都以 `session_id` 为首字段。

| 事件 | 触发时机 | 主要字段 |
|---|---|---|
| `session` | 每个请求的第一帧 | `session_id`、`created_at` |
| `phase` | 运行内核切换阶段（可多次） | `phase`：INIT / DETECTING / CLARIFYING / GENERATING / EXECUTING / FIXING / FINISHED |
| `clarification` | 命中歧义且需用户作答 | `slot`、`question`、`options`（`id` / `label` / `interpretation`）、`default_option_id` |
| `turn` | 运行结束，下发完整轮次轨迹 | `result`：`ClarifyResult.to_dict()`（`turns`、`final_turn`、`final_sql`、`detection`、`terminated_reason`、`state_history` 等；在线路径 `final_ex` 为 `null`） |
| `result` | 最终轮的执行结果集 | `turn`、`columns`、`rows`、`row_count`、`truncated`、`elapsed_ms`、`error_code`、`error_message` |
| `explain` | 结论与 SQL 溯源（确定性生成，不调模型） | `turn`、`summary`（1~2 句）、`trace`：`parse_ok`、`tables`（`name` / `description` / `columns`）、`unknown` |
| `chart` | 选图结果 | `turn`、`type`（bar / line / pie / table）、`source`（rule / llm）、`option`、`reason` |
| `done` | 每个请求的最后一帧（成功路径） | `final_turn`、`terminated_reason`、`needs_clarification` |
| `error` | 业务错误，替代后续帧 | `code`、`message` |

正常顺序（内存实现与图实现共用）：

```text
session → phase* → turn → result → explain → chart → [clarification] → done
session → phase* → clarification → done        # 首问命中歧义，等 /api/answer 作答
session → error                                 # 参数、会话、预算或内部错误
```

`turn` 的 `result.terminated_reason` 为 `degraded` 且带 `clarification` 时，
`done.needs_clarification` 为 `true`，前端必须等待用户点选后再发 `/api/answer`；
`done.terminated_reason` 另可能出现 `pending_clarification`（图入口中断态）。
`result.error_code` 为执行错误码（沙箱侧），与本页错误码表不是同一套枚举。

## 错误码

| 错误码 | 出现位置 | 触发条件 |
|---|---|---|
| `payload_too_large` | HTTP 413（JSON） | 请求体超过 `WEB_REQUEST_MAX_BYTES`，中间件在建路由前拒绝 |
| `empty_question` | SSE `error` | `question` 去空白后为空 |
| `budget_exhausted` | SSE `error` | 当日 token 预算用尽，`/api/ask` 与 `/api/answer` 都会返回 |
| `rate_limited` | HTTP 429（`detail`） | 固定窗口内请求数超限，附 `retry_after_s` |
| `session_not_found` | SSE `error` | 会话不存在、已被清理或 TTL 过期（图入口先删线程再报错） |
| `no_pending_clarification` | SSE `error` | 该会话当前没有待作答的澄清，或中断载荷已消费 |
| `slot_mismatch` | SSE `error` | `/api/answer` 的 `slot` 与待答问题槽位不一致 |
| `invalid_option` | SSE `error` | `option_id` 不在该槽位的固定选项内 |
| `session_graph_error` | SSE `error` | 图入口基类错误码，当前只作为兜底继承起点，正常路径不会单独下发 |
| `internal_error` | HTTP 500（`error`）或 SSE `error` | 未处理异常；只回通用文案，不泄露堆栈、SQL 或配置 |
| `metrics_unauthorized` | HTTP 401（`detail`） | `/api/metrics/summary` 未带或带错 `X-Metrics-Token` |
| `metrics_unavailable` | HTTP 503（`detail`） | 未配置 `WEB_STATE_DSN`，或指标表缺失 / 查询失败 |
| `invalid_window` | HTTP 400（`detail`） | `days` / `env` 超出允许范围 |

`/api/evidence` 的 400 / 404 只给字符串 `detail`，不进上表。

## 会话状态机

```mermaid
stateDiagram-v2
    [*] --> pending: POST /api/ask 命中歧义（clarification + done.needs_clarification=true）
    [*] --> answered: POST /api/ask 未命中歧义（done.needs_clarification=false）
    pending --> answered: POST /api/answer（session_id、slot、option_id 均合法）
    pending --> expired: TTL 到期 / 容量淘汰 / 服务重启（仅内存实现）
    answered --> [*]
    expired --> [*]: 再访问返回 session_not_found
```

- 状态由服务端持有，前端只回传 `session_id`。内存实现 TTL 2 小时、上限 100 个会话、
  最多保留 10 条历史；图实现由 `SESSION_TTL_S`（默认 7200 秒）与 PG checkpointer 承接，
  刷新、重启与多 worker 后仍可恢复，恢复不重跑检测与首轮生成。
- `pending` 只能通过 `/api/answer` 出边；`/api/ask` 在同一 `session_id` 上再次提问会丢弃旧
  待答问题（图入口先 `delete_thread`），不会静默复用旧澄清。
- `expired` 是终态：不静默新建会话，也不沿用旧 `session_id` 的上下文。
- 未配置 `SESSION_DSN` 时状态只在进程内，重启或多 worker 下等同 `expired`；`/api/meta`
  的 `session_persistent` 与 `/api/health` 的 `session_backend` 用于告知前端当前实现。
