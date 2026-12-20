# 阶段 2 · M0 基线协议

[返回评测协议](../evaluation.md)

M0 是后续所有优化（M1 口径与检索、M2 澄清、M3 自修复）的参照组，只回答一个问题：
在零技巧配置下，模型能把 dev 跑成什么样。阶段 1 的 30 条诊断冒烟不算基线——
样本量小，且其错误分布已被用于决定阶段 3 优先级。

## 配置冻结

| 项 | 冻结值 | 记录位置 |
|---|---|---|
| 模型 | `.env` 的 `LLM_MODEL`（当前 `DeepSeek-V4-Flash-0731-W8A8`） | `run.json.model.name` |
| temperature / seed | `0.0` / `42` | `run.json.model` |
| thinking | 关闭（`enable_thinking=false`） | `run.json.model` |
| schema 输入 | 全量 9 表 `render_schema()`，不做检索或列裁剪 | `code.schema_hash` |
| prompt | 现有 `SYSTEM_PROMPT`，不改写 | `code.system_prompt_hash` |
| 生成轮次 | 单轮，`attempts=1` | `items.jsonl.attempts` |
| 身份注入 | 仅 `scope=customer` 注入当前用户 | 逐题 `sample` |
| 数据快照 | `data/manifest.md` 全量快照 | `database.manifest_sha256` |
| 数据集 | `data/eval/dev.json` 的 140 条（拆分前取自 `gold.json` 的 `split=dev`） | `dataset.sha256` / `dataset.content_sha256` / `dataset.split` |

冻结哈希（2026-12-08）：

- `system_prompt_hash`：`58f0a64e27f8a34b7ca70fa1b708c6e6c5d5195248651f1fc14f7962cb8bad72`
- `schema_hash`：`0550cea35adfb556546951f21eddd24d9a512fcda93b6f7c0e2598de6fef5172`
- `manifest_sha256`：`e12b8595e29b03c96abf39a9dbabbdee09444637a8368b27ecada696f3d2ee25`
- 拆分前 `gold.json` sha256：`6873fa835e7557c60e8d276d8ab89fc901f0c1e16fe07cbca0d637b01c0fbb4a`
- 拆分后 dev 子集内容哈希：`9120db25aac4dfe9c1f4eb6c0937899cc22855ec81391d9d6e6e2d3ebbc714ed`

任一哈希变化都说明基线配置漂移：必须另起一次运行并改阶段标签，不得覆盖已登记的
M0 产物。允许网关/SDK 传输层瞬时重试（`max_retries`），不允许基于错误的 SQL 修复重试。

## M0 明确不做的事

- 不做 schema 检索或列裁剪，9 表结构全量喂入；
- 不注入业务口径文档（`semantics` 只用于失败分析，不进 prompt）；
- 不接 few-shot；
- 不做澄清、不做多轮；
- 不做自修复，不基于 SQL 错误重试生成；
- 不对预测 SQL 做修复式改写（只做提取与去分号）；
- 不按 category 定制 prompt：Clear / Ambiguous / Edge 共用同一 prompt，Edge 不提示陷阱。

## 样本范围

dev 140 条：Clear 83 / Ambiguous 35 / Edge 22；按范围 global 113 / customer 27。
test 67 条不参与，few-shot 也不得引用。

## 计分口径

1. 主指标 EX = ex / 140，执行通过率 = 执行成功 / 140，分母固定为全部样本。
2. Ambiguous 严格按 `gold_sql` 判 EX：`gold_sql` 只是候选之一，模型选中另一条合法候选
   仍算错。若执行结果与另一候选等价，归因记 `ambiguous_intent`，`summary.json` 中由
   `ambiguous_intent_hits` 单列（不改变 EX）。任选候选 / 澄清后计分从 M2 开始。
3. Edge 的 `expected_error_hit` 只作观测量，不作通过标准；Edge 的 EX 与 Clear 同口径。
4. `llm_error` 计入失败（分母不变），另报 `ex_rate_excluding_llm_errors`
   （`ex / (140 - llm_error)`）作参考。网关连续失败按环境故障处理：
   停止运行、修环境后整轮重跑，不得记为模型失败。
5. `gold_error` 一出现即中止：先修样本再重跑，该次运行作废。
6. 失败分布取首轮 `attempts[0]`，与 `summary.json` 的 `failure_types` / `semantic_errors` /
   `attribution_by_category` / `attribution_by_operator` 保持同源。

## 运行与产物

```bash
uv run python -m sqlmate.evaluation.cli --file data/eval/dev.json --split dev --stage m0

# 中断后续跑：跳过 items.jsonl 已完成的样本，summary 仍按全量记录重算
uv run python -m sqlmate.evaluation.cli --file data/eval/dev.json --split dev --stage m0 \
  --run-dir artifacts/runs/<run_id> --resume
```

续跑必须与 `--run-dir` 同用、不能用 `--no-save`；数据集 sha256 或 stage 与 `run.json`
不一致时拒绝续跑，同一目录非 `--resume` 重跑也会报错，避免重复追加。

运行目录命名为 `{时间}_{stage}_{split}{条数}_{模型}_{数据集短哈希}`，例如
`20261208T193512_m0_dev140_deepseek-v4-flash-0731-w8a8_6873fa`，看目录名即可知道阶段、
样本范围与条数；`artifacts/runs/index.md` 会自动维护每轮 run 的 stage / split / 样本数 /
模型 / EX / 执行率 / 状态，人工核验先看索引再进目录。续跑或失败会覆盖本 run 在原索引中的行；
历史目录保留旧命名，不回溯改名。

`--split` 已在评测入口实现：`dev` 用于阶段基线，`test` 已封存、只在最终版显式传；
未指定 split 时，只要数据集含 test 样本就直接拒绝运行，避免误跑封存集。`--limit` 在
split 过滤后截断，取文件前 N 条、与 split 无关，不能代替 dev 全集；`data/eval/dev.json`
不存在，dev 子集只通过 `--split dev` 过滤。

每次运行的 `run.json` 必须能逐项对上配置冻结表；`summary.json` 至少包含 EX、
执行通过率、`ex_rate_excluding_llm_errors`、p50 / p95 / max 延迟、错误码分布、
失败类型、语义归因分布、`ambiguous_intent_hits`、`by_scope` 与 token 用量。
基线结论登记到 `docs/status.md`，产物保留不覆盖，作为 M1 的 base 组。
`report.md` 由 `scripts/report_run.py <run_dir>` 从上述产物生成（总体 / 分层 / 归因 /
延迟 / token / 失败样例），同一脚本可用于 M1 / M2 各阶段报告的横向对比。
统计口径调整（如新增切片字段）可基于已有 `items.jsonl` 重算，不需要重新调用模型；
涉及 prompt / schema / 数据的改动必须重跑并另标阶段。

## 裁决层测试与变异检查

裁决层指 EX 比较（`compare.py`）、语义归因（`attribution.py`）、汇总口径
（`runner.summarize`）与数据集加载闸门（`dataset.py` / `label_check.py`）。
这些代码决定"评测结果对不对"，测试必须能证明"实现错了会红"，不能只有正向断言。

1. 每个判定分支至少一条负向用例（应判不等 / 应被拒 / 应归到指定标签），断言落到
   `reason` / `error_code` / `label` 等可解释字段，避免恒真、恒假测试。
2. 改裁决层后跑一次变异检查，限定改动文件与对应单测以控制成本：
   ```bash
   uv run testteeth run sqlmate/evaluation/adjudication/compare.py \
     --pytest-args "tests/unit/test_evaluation_compare.py" --workers 4
   ```
   存活变异体用 `uv run testteeth suggest` 生成补测简报；等价变异体（语义不变）在
   提交说明或 `docs/status.md` 登记，不强行写测试。
3. 真实失败样本固化为回归：M0 的 3 条代表样本在
   `tests/integration/test_eval_regressions.py`，比较器 / 归因行为漂移即报警。
4. 新发现的漏判（假阳性 / 假阴性）先固化为回归样例，再改实现。

