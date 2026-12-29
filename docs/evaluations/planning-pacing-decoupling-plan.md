# 限速等待与规划截止时间解耦准备方案（已评估·暂缓）

> 状态：**已评估，暂缓实施（2026-12-28）**。本方案未改核心代码、未补单测、未新建 v7 冻结计划；全文保留作为备查档，不列为当前待办。
> 依据：v6 全量配对（`artifacts/runs/v2-planning-retest-v6/`，9 门过 6 门，成本门与总体 EX 门未过）；D21 决策；`v2-plan.md` v2.2.4 冻结纪律。
> 目标：把「网关限速等待」从 30s 规划预算（及 15s 回退预算）中剔除，消除预算耗尽与回退重生成，再在稳定窗口复验成本门。
>
> **暂缓理由**（见 [v6 残差与工具必要性复核](../history/v2_2.md#v6-残差与工具必要性复核2026-12-28收口)）：
> 1. 前置顺序未满足：收口前 `docs/status.md` 的下一步要求「先复核 v6 残差与工具必要性，再另冻结新版本」，本方案跳过了这一步。
> 2. 收益面窄：主要作用于 token 增量与 `time_budget` 次数，方案第 7 节已说明墙钟 P95 未必下降，且不解决 v6 的 8 题语义口径对转错；总体 EX 门无改善路径。
> 3. 核心叙事未被证实：v6 轨迹中模型主动 `action=tool`、约束修订触发均为 0，即「模型自主规划调用工具」本身尚无收益证据；在此状态下投入 8 个核心文件改动与三轮验证，边际收益偏低。
> 4. 评估当时优先固化交付版本。后续已在 `6852861` 固化代码与文档并完成[宿主机回归验收](../history/v2_2.md#宿主机回归验收)。暂缓决定仍基于上述收益与成本分析。
>
> **重启条件**：工具必要性复核已收口（结论为「dev 140 未展示自主工具调用收益」）。若日后重启 Planning，须先给出可证伪的自主工具收益方案，再按本方案第 4–6 节落地并新建 v7 冻结。D21 后果段「现有规划和回退截止时间涵盖限速等待」维持有效，不修订、不新增 D24。

## 1. 耦合链路（精确到行）

`deadline` 目前是 `time.monotonic()` 墙钟绝对时刻，而限速闸门的 `time.sleep()` 推进同一个墙钟，因此等待时间直接吞掉规划预算：

| 位置 | 现在的行为 |
|---|---|
| `sqlmate/agent/clarify/loop.py:470` | `deadline = started + max(0, planning_limits.timeout_s - elapsed_before)`（45s 总墙钟截止，含此前澄清轮已耗时间） |
| `sqlmate/agent/clarify/loop.py:473` | `planner_limits.timeout_s = 45 * (1 - 1/3) = 30s`（规划），回退预留 15s，共用同一 `deadline` |
| `sqlmate/agent/planning/loop.py:223` | `deadline = started + max(0, limits.timeout_s - usage.elapsed_s)`（30s 规划墙钟截止） |
| `sqlmate/agent/planning/loop.py:186` | `_request_decision`：`remaining = deadline - now`，作为 `llm_timeout` 传给 `create_chat_model`，`llm_max_retries=0` |
| `sqlmate/agent/planning/retry.py:80` | `request_deadline = min(now + timeout_s, deadline)`，重试退避也以 `now >= deadline` 截断 |
| `sqlmate/llm.py:28` | `call_model_before(deadline, request)`：起守护线程，`with model_request_deadline(deadline)`，主线程 `wait([reply], timeout=deadline - now)` |
| `sqlmate/model_pacing.py:60` | `GatewayPacer.wait_for_request()`：读 `_deadline.get()`，滚动窗口算 `ready`；`ready >= deadline` 抛 `GatewayPacingDeadline`，否则 `time.sleep(delay)` 等待放行 |
| `sqlmate/agent/planning/loop.py:367` | 捕获 `GatewayPacingDeadline` 或 `timeout` 且 `now >= deadline` → `_stop("time_budget", best)` |
| `sqlmate/agent/planning/fallback.py:26,49,53` | `_DeadlineModel` 与 `call_model_before(self.deadline, ...)` 同样受限速等待挤压；`GatewayPacingDeadline` 归为 `planning_fallback_time_budget` |

**D21 决策后果段已明确记载**：「现有规划和回退截止时间涵盖限速等待」。本次解耦即要修订这条后果。

## 2. 量化证据（为什么先动这一处）

- **v6 的 6 次 `budget_exhausted` 步**：每次都是 `timeout_s ≈ 30.0s` 的 `timeout` 错误（`retry_stop` 为空，非 `GatewayPacingDeadline`）——即 `call_model_before` 把「限速等待 + 模型推理」一起算进 30s，请求尚未拿到响应就撞上墙钟截止，抛 `ModelDeadlineExceeded` 并被分类为 `timeout`。6 题（`ambiguous_005`、`edge_010`、`clear_058`、`clear_064`、`clear_099`、`edge_029`）最终都靠回退救回（`final_ex=True`），但每次贡献一个 30s+ 尾部，并额外产生回退重生成 token。
- **墙钟分解**：v6 两臂单轮模型延迟 p95 反而是 control 24.95s / planning 23.78s（规划臂更低），但整题墙钟 p95 达 35.9s / 48.5s；规划臂内部模型耗时 p95 仅 23.8s，其余「限速等待 + 澄清/修复/回退」差值 p95 达 37.0s。
- **限速等待体量**：v5 HTTP trace 共 1550 次请求累计限速等待 2763s，其中 `planning` 阶段 678s、`clarification` 862.5s、`generation` 653.4s；单次等待 p95 2.6s、max 2.7s。20 RPM 下每题规划臂多次请求叠加，等待足以吃掉 30s 预算的大头。
- **成本门实际数字**：token +21.75%（阈值 ≤20%）、P95 +35.01%（阈值 ≤25%），均为边缘超标；`time_budget` 终止 7 次、本地预算耗尽 6 次、回退 10 题。

## 3. 解耦定义与不变量

**活跃预算** = 墙钟 − 累计限速等待。规划 30s 与回退 15s 只计「模型实际推理 + 工具执行 + 本地处理」，不计「等待限速闸门放行」。

| 不变量 | 约束 |
|---|---|
| 对照臂语义完全不变 | 只有 Planning 臂挂载等待账户，对照臂的 deadline 计算一字不改，保证单变量可比、冻结基线不动 |
| 限速等待有独立上限 | 新增 `max_pacing_wait_s`（建议 60s，与 `planning_timeout_s` 同量级），防止网关持续 429 时无限等待 |
| 总墙钟仍有上界 | 活跃预算 + 限速等待上限 + 少量余量，避免挂起；不追求「无限顺延」 |
| 不新增终态、不改收益门 | 仍沿用九门与 `external-only-v2` 故障策略，不改 EX 判定，不把 dev 错例写成规则 |

**关键实现机制**：`call_model_before` 用 `copy_context().run` 把 `model_request_deadline` 传入守护线程，ContextVar 在子线程是复制的、标量 `set` 不会回传主线程。因此累计等待必须挂在**共享可变对象**（带 `Lock`）上，主线程与子线程持有同一引用：

- `model_pacing.py` 新增 `PacingWaitAccount`（`wait_s`、`cap_s`、`lock`，方法 `add(s)` / `effective(deadline)`）、ContextVar `_pacing_account`、`@contextmanager pacing_wait_account(account)`、`pacing_wait_total() -> float`。
- `GatewayPacer.wait_for_request()`：放行后把本次 `pacing_wait` 累加到当前 account；准入判断用 `effective_deadline = deadline + account.wait_s`，且 `account.wait_s >= cap_s` 时抛 `GatewayPacingDeadline`（独立等待上限耗尽）。
- 统一有效截止：所有跨线程/跨模块的预算判断用 `deadline_effective = deadline + pacing_wait_total()`；规划循环内 `now >= deadline` 改为活跃时钟 `now - pacing_wait_total() >= deadline`。

## 4. 逐文件改动清单

| 文件 | 改动 |
|---|---|
| `sqlmate/model_pacing.py` | 新增 `PacingWaitAccount`、`pacing_wait_account()`、`pacing_wait_total()`；`wait_for_request()` 累加等待并用顺延截止 + 独立上限判定 |
| `sqlmate/llm.py` | `call_model_before` 的 `wait(timeout=...)` 与 `model_request_deadline` 传有效截止 |
| `sqlmate/agent/planning/loop.py` | `plan_query` 入口用 `pacing_wait_account(...)` 包裹；`_request_decision` 与循环内 `now >= deadline` 改活跃口径；`planning_runtime_config()` 增 `pacing_budget` 段 |
| `sqlmate/agent/planning/retry.py` | `request_deadline` 与退避判断用有效截止 |
| `sqlmate/agent/planning/fallback.py` | `_DeadlineModel` 与 `run_planning_fallback` 用有效截止，且在规划账户作用域内 |
| `sqlmate/agent/planning/tools.py` | `statement_timeout` 换算用活跃剩余预算 |
| `sqlmate/agent/clarify/loop.py` | 规划与回退调用置于同一 `pacing_wait_account` 作用域，保证 30s + 15s 共享累计等待 |
| `sqlmate/settings.py` | 新增 `planning_pacing_wait_cap_s`（默认 60.0） |
| `docs/decisions/d21.md` 或新增 `d24.md` | 修订「截止时间涵盖限速等待」后果，记录解耦口径与独立上限 |

## 5. 冻结口径影响

- `model_call.timeout_rule` 语义由 `min(timeout_cap_s, remaining_planning_wall_s)` 变为活跃口径，且 `planning_runtime_config()` 新增 `pacing_budget` 段（版本、上限、口径）——`validate_active_config()` 的严格相等校验会拒绝 v6 计划。
- 因此需新建 `docs/evaluations/planning-retest-v7.json`（新 `planning_runtime` 指纹 + 新资格 smoke），**对照臂、dev/test 冻结、九门 `gates`、20 RPM 限速均不变**。
- 单测：`tests/unit/test_model_http.py`（共享账户累计、顺延截止、独立上限）、`tests/unit/test_planning.py`（限速等待不计入 30s 预算、超时分类）、`tests/unit/test_evaluate_planning_pair.py`（v7 冻结继承/漂移/限速预检）。

## 6. 验收路径（分三步，不直接上全量）

1. **单测**：全量 `tests/unit` 通过，新增用例覆盖「人为制造限速等待时规划活跃预算不被扣减」与「独立等待上限触发后正确终止」。
2. **资格 smoke + 诊断回放**：确认路由 13/13、EX 与执行不退、token/P95 增量守阈值，且 `budget_exhausted` 步消失。
3. **稳定窗口全量 dev 140 双臂配对**：沿用 v7 冻结与九门，重点看 `time_budget` 次数、回退题数、token 增量、P95 增量是否回落。

## 7. 风险与边界（如实说明）

- **解耦的收益有侧重**：主要消除预算耗尽与回退重生成（降 token、稳 EX、减 `time_budget`），但**单题墙钟 P95 未必下降**——不再因等待而提前放弃后，规划臂可能等满活跃预算。P95 门能否达标仍取决于网关慢窗口本身，须在稳定窗口复验。
- **不解决语义口径对转错**：v6 的 8 题对转错全是语义口径且 `exec_ok=True`，解耦不会改善它们；EX 门仍需靠提示词口径与独立挑战集 `planning-challenge-v1.json` 单独判断。
- **共享账户的线程安全**：必须保证子线程累加、主线程读取通过同一对象引用与锁完成，否则累计等待丢失、解耦失效——这是本方案最需要单测锁定的点。
