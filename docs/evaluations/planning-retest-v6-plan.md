# v6 冻结配置与执行记录

> 状态：[已验] 已落地并完成 dev 140 双臂配对；验收未通过，Planning 保持默认关闭。
> 冻结配置：[planning-retest-v6.json](planning-retest-v6.json)。配对 ID：`ddb1059265de407acb628c9667917ae38426a17f5dd2620fc4ed0196710c3d0a`。
> 结果：[v6 配对报告](../../artifacts/runs/v2-planning-retest-v6/planning-pair-report.md)；[v2.2 历史归档](../history/v2_2.md#planning-v6-dev-140-结果)。
> 依据：`v2-plan.md` v2.2.4 验收门与冻结纪律；`docs/evaluations/planning-retest-v5.json`（上一版冻结）。

## 1. 为什么需要 v6

v5 之后按 v2-plan 纪律做了两处会影响 `planning_runtime_config()` 的改动，旧冻结计划已不再适用：

1. `_SYSTEM_PROMPT` 品类空值口径改为「按品类字段来源类型」二分判据（英文翻译品类 `INNER JOIN` 翻译表 + `eng IS NOT NULL`，葡语原始品类默认 `IS NOT NULL` 且不连翻译表），并通过真 `gold_sql` 校准；`system_prompt` 指纹由 `3cf35cb1` 变为 `19783ee2`。
2. 新增约束模块 `sqlmate/agent/planning/probe_constraints.py`，`planning_runtime_config()` 增字段 `probe_constraints: "1"`（v5 无此字段）。

`scripts/evaluate_planning_retest.py:validate_active_config()` 严格要求 `planning_runtime_config(settings) == plan["planning"]["runtime"]`，因此必须新建 v6 冻结计划；对照臂与 dev/task 冻结口径不动。

## 2. v6 相对 v5 的变化清单

| 字段 | v5 | v6 | 说明 |
|---|---|---|---|
| `version` | `5` | `6` | 递增 |
| `qualifying_smoke.directory` | `...probe-route-smoke-20261227-163326` | `artifacts/runs/v2-planning-qualify-smoke-20261228-v9` | 换新通过轮次 |
| `qualifying_smoke.artifacts_sha256` | 旧 4 项 | 新 4 项（见下） | 资格 smoke 全过：路由 13/13、常规 10/10、定向 3/3、token +13.58%、P95 +0.1% |
| `planning_runtime.prompt_sha256.system_prompt` | `3cf35cb1685da0c6…` | `19783ee216b08c0c…` | 品类判据改动 |
| `planning_runtime.probe_constraints` | 无 | `"1"` | 新增约束模块 |
| `base_full_pair_id` | `bda2a410…` | **不变** | 基础 v1/v2/v3/v4 冻结链未动 |
| `probe_routes_sha256` | `54167112…` | **不变** | `planning_routes.py` 未改 |
| `model_http_pacing_rpm` | `20` | **不变** | 沿用滚动 20 RPM |
| `gates` | 九门 | **不变** | 零容忍收益门 |
| 其余 `prompt_sha256` / `probe_routing` / `model_call` / `no_candidate_fallback` / `column_not_found_feedback` / `output_label_validation` | — | **不变** | — |

## 3. v6 冻结 JSON（`docs/evaluations/planning-retest-v6.json`）

```json
{
  "version": 6,
  "base_full_pair_id": "bda2a410bc573dae6c74064fc05d758b1dd3d6216c70c4fffd269b63e5373129",
  "qualifying_smoke": {
    "directory": "artifacts/runs/v2-planning-qualify-smoke-20261228-v9",
    "artifacts_sha256": {
      "smoke/run.json": "a1d210ea47f6f1d10604bc8de49d170b02d083b8b794121f4121554766302d6a",
      "diagnostics/run.json": "25ecf67d3e30d27f1220b0eb0f2ecd7f00452890b2084a00e821242b976f1c1f",
      "probe-audit.jsonl": "57b18e6c51f43e61cac3fd949a7933505eefe33c3fc35891b880723b3526a184",
      "comparison.md": "def4f36d51748e5601da34ddb052b4ecba34f9bb77c76be12989fe06790fd5d7"
    }
  },
  "probe_routes_sha256": "54167112ed82184c4c535f3f7ef28328a33a46a4ca697546f6e076eb6d77a5c3",
  "model_http_pacing_rpm": 20,
  "gates": {
    "edge_execution": "no_regressions",
    "overall_ex": "non_decrease",
    "edge_ex": "non_decrease",
    "token_growth": 0.2,
    "p95_wall_growth": 0.25,
    "complete_usage": true,
    "no_model_errors": true,
    "complete_pairing": true,
    "overall_execution": "non_decrease"
  },
  "planning_runtime": {
    "prompt_sha256": {
      "system_prompt": "19783ee216b08c0cbc3e3c967e8a4fc1fdbac8387768eccfe393ddbcaff0a2dc",
      "qualified_column_hint": "b1c7a27307c76b086c44e8c009f20e58b55f53e601cbe81a1f44f71e2bc91ff0",
      "order_alias_hint": "c162bbb6d453769bb8c98eff13aaab5219ec854b79267b5a23664b3d9b0270de",
      "unclassified_hint": "08862187a26ee898a595c878386ed729aaaaee9854208884485da64e9cceabfe",
      "output_label_hint": "9bc964203c51bce2c87ce0b58587f60b217dfedb766d732b89c0311f46083054",
      "clarification_allowed": "5b7336bc865161cb42d70447ac0c207abbeb267c6535cf5ae584a88d0ad20cb3",
      "clarification_disabled": "a3af159079beaef919ecacf88d551c749b744375740d53faf13f0ba2d8019fc3",
      "observation_prefix": "5b7eb93330a68a160275f372d20e7cfc84b18758445d9b3ec3f0fb25e3444455"
    },
    "probe_routing": {
      "version": "1",
      "max_required": 3,
      "rules": [
        {"rule_id": "category_null_policy", "version": "1"},
        {"rule_id": "purchase_date", "version": "1"},
        {"rule_id": "delivery_date", "version": "1"},
        {"rule_id": "estimated_delivery_date", "version": "1"},
        {"rule_id": "approval_date", "version": "1"},
        {"rule_id": "shipping_date", "version": "1"},
        {"rule_id": "shipping_deadline", "version": "1"},
        {"rule_id": "order_activity_date", "version": "1"}
      ]
    },
    "column_not_found_feedback": "candidate_scope_v1",
    "output_label_validation": "explicit_case_v1",
    "probe_constraints": "1",
    "no_candidate_fallback": {
      "version": 1,
      "reserve_fraction": 0.3333333333333333,
      "repair_rule": "reuse_remaining_revision_budget"
    },
    "model_call": {
      "max_retries": 3,
      "retry_policy": "openai_transient_with_planning_deadline_v1",
      "sdk_retries_per_attempt": 0,
      "timeout_cap_s": 60.0,
      "timeout_rule": "min(timeout_cap_s, remaining_planning_wall_s)",
      "max_output_tokens": 1024,
      "prompt_reserve_bytes": 128,
      "output_rule": "min(max_output_tokens, remaining_planning_tokens_after_prompt_reserve)",
      "streaming": false,
      "enable_thinking": false
    }
  }
}
```

## 4. 配套脚本改动（已落地）

`scripts/evaluate_planning_retest.py`：

1. 新增常量 `RETEST_V6 = PROJECT_ROOT / "docs/evaluations/planning-retest-v6.json"`。
2. 新增 `effective_probe_constraint_full_plan()`，参照 `effective_probe_route_full_plan()`：
   - 校验 `frozen["version"] == 6`、`frozen["base_full_pair_id"] == plan_id(base)`、`frozen["gates"] == {**base["gates"], "overall_execution": "non_decrease"}`、`frozen["model_http_pacing_rpm"] == 20`；
   - 校验 `frozen["probe_routes_sha256"] == sha256_file(PROBE_ROUTES_SOURCE)`；
   - 返回 `{**base, "retest_version": 6, "base_full_pair_id": ..., "qualifying_smoke": ..., "probe_routes_sha256": ..., "model_http_pacing_rpm": 20, "gates": ..., "planning": {**base["planning"], "runtime": frozen["planning_runtime"]}}`。
3. `report_plan()` 的 `retest_version` 白名单加入 `6`。
4. `main()` 新增互斥参数 `--probe-constraint-full`（保留 `--probe-route-full` 指向 v5 以维持历史可复现），`load_plan, default_dir = effective_probe_constraint_full_plan, "v2-planning-retest-v6"`。

单测 `tests/unit/test_evaluate_planning_pair.py`：为 v6 增补与 v5 对等的继承/漂移拒绝用例，确认 `plan_id(v6) != plan_id(v5)` 且 `plan_id(v6) != plan_id(base)`。

## 5. 冻结红线核对

- 对照臂不动；`data/eval/dev.json`、`BUSINESS_SEMANTICS`、`generate.SYSTEM_PROMPT`、`planning_routes.py`、沙箱白名单、test 集均不变。
- `base_full_pair_id`、`probe_routes_sha256`、`model_http_pacing_rpm`、`gates` 与 v5 一致，保证 v6 与 v5 只在提示词与约束模块上单变量可比。
- 配对 ID 由落地后的 `effective_probe_constraint_full_plan()` 生成（含继承的 base 字段），运行 `--preflight-only` 会打印最终 ID 并写入 `retest-plan.json`。

## 6. 运行指令（已执行；后续改动须另冻结版本）

```bash
cd /home/yyy/apps/sqlmate
SQLMATE_MODEL_HTTP_PACING=1 LLM_HTTP_RPM=20 \
  .venv/bin/python -m scripts.evaluate_planning_retest \
  artifacts/runs/v2-planning-retest-v6 --probe-constraint-full \
  --preflight-only --env-file .env
```

预检通过后去掉 `--preflight-only` 正式跑双臂 dev 140（需放行网络，无沙箱隔离）。验收沿用九门，并按「品类 NULL / 时长日期 / 去重 / 标签」分层统计语义类对转错。

## 7. 已知边界

- `ambiguous_035`（葡语品类题仍偶发连翻译表输出英文）与 `edge_015`（葡语品类唯一不过滤、与 `ambiguous_048` 同型却 gold 相反，dev 内在不一致）未被本轮口径覆盖；不写成逐题规则（评测泄漏）。
- 诊断回放 `...diag-constraints-20261228-v3` 显示 9 题对转错修好 7、2 题错转对全保住、零新增退化；全量 dev 140 的净收益以 v6 双臂配对为准。
