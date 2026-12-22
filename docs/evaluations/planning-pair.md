# v2.2.4 Planning 配对评测

[冻结计划](planning-pair.json)使用拆分后的 dev 文件，按原顺序固定 140 个 ID，按
`sample.category == "edge"` 固定 22 个 edge ID。v1 最终 M2+M3 产物提供模型、
澄清、修复配置及 gold 指纹。两臂必须使用同一只读全量库，其九张业务表行数和
所有 140 条 gold 结果必须与冻结记录一致。运行期间保持业务数据快照不变。

| 项目 | 冻结值 |
|---|---|
| 对照 | v1 最终 M2+M3，业务口径开启，最多 2 轮澄清、2 次修复 |
| 实验 | 同一配置开启 Planning。规划修订消耗同一题的修复额度，退出后不追加第二套修复循环 |
| 模型 | 主模型和 fast 模型均为 DeepSeek-V4-Flash-0731-W8A8，seed 42、温度 0、关闭 thinking。普通模型调用使用 v1 的 60 秒超时和 3 次传输重试，规划调用按剩余额度限时并关闭重试 |
| 知识检索 | 两臂均关闭 RAG |
| 题内规划预算 | 10 步、8 次工具调用、48000 token、45 秒墙钟、2 次修订 |
| 成本门 | 总模型 token 增量至多 20%，墙钟 P95 增量至多 25% |

v1 的运行元数据仅记录主模型。fast 模型在冻结计划中采用与主模型相同的默认回退值。

预期 edge 终态执行成功率严格上升，总体 EX 持平或上升。edge 执行成功率的分母固定为
22，分子为最终采用的 attempt 有候选 SQL 且沙箱执行成功的题数。合法零行算成功。
缺候选、超时和拒绝算失败。两臂沿用离线 `compare_result_sets` 判定 EX。
token 计入全部尝试及 M2 检测，缺少用量时成本门无法通过。墙钟按逐题端到端耗时，
P95 使用 nearest-rank。模型调用故障、gold 漂移、样本不完整或终态不可追溯时，
配对不可用于验收。未通过时保持默认关闭，复验使用同一冻结计划。

## 运行与回放

通过进程环境或可信配置显式提供 `SQLMATE_DSN`、`LLM_API_KEY`、
`LLM_BASE_URL` 和 `LLM_MODEL`，模型及预算设置以冻结文件为准。运行入口仅在当前进程将两臂的 fast 模型统一设为冻结值，配置文件无需修改。运行入口先
验证模型配置和全量库行数，再依次运行两臂并核对 gold 结果。中断后可用同一命令续跑。
已完成但受故障污染的运行保留供诊断，恢复后使用新目录重新配对。

```bash
uv run python -m scripts.evaluate_planning_pair artifacts/runs/v2-planning-pair \
  --env-file /path/to/trusted-eval.env

uv run python -m scripts.evaluate_planning_pair artifacts/runs/v2-planning-pair --report-only

uv run python -m sqlmate.evaluation.planning_replay \
  artifacts/runs/v2-planning-pair/v2-planning --sample-id edge_001
```

运行目录包含两臂的 `run.json`、`items.jsonl`、运行索引 `index.md`，以及
`planning-pair-report.md`、`planning-pair-summary.json`、`planning-pairs.jsonl`。
退出码 0 表示通过，2 表示产生报告但有门未通过，1 表示配对未完成或无效。

## 本次状态

两臂各完成 140 题。[运行索引](../../artifacts/runs/v2-planning-pair/index.md)、
[验收报告](../../artifacts/runs/v2-planning-pair/planning-pair-report.md)和
[逐题配对](../../artifacts/runs/v2-planning-pair/planning-pairs.jsonl)已落盘。
离线重建报告返回 2，冻结计划、gold 指纹、配对完整性、终态追溯和墙钟门通过。
edge 执行成功 22/22 → 21/22，edge EX 20/22 → 17/22，总体 EX 129/140 → 116/140
（0 题错转对、13 题对转错）。墙钟 P95 59.654s → 49.648s（−16.77%）。

实验组 165 步、153 次工具调用、14 题回退。6 题记录模型故障，其中 clear_012、clear_013 缺少完整用量，实验组总 token
缺失，无法核对 +20% 门。轨迹只保留 model_error 状态，无法从产物区分限流、超时
和其他异常。edge_024 是唯一未成功执行的 edge，终态为 planning_model_error。复验前需通过可信运行日志或脱敏异常分类定位模型故障。
对照 edge 已达 22/22，当前对照成绩下严格提升门无可用空间。清除模型故障仍不足以
满足现行收益门，后续收益复验须另行预先冻结方案。保留本次产物，Planning 默认关闭。
预算耗尽与模型故障的归因修正、零退化复验入口见[退化归因与复验提案](planning-regressions.md)。
