# 评测协议

本页提供评测协议导航、通用运行约束和常用命令。指标定义、归因规则、各版本协议及数据集契约按职责存放于 `evaluations/`。

## 文档索引

| 文档 | 内容 |
|---|---|
| [EX 与评测指标](evaluations/metrics.md) | EX 定义与各项指标 |
| [语义错误归因](evaluations/attribution.md) | 失败分层、语义标签、主标签优先级、记录结构与约束 |
| [标签字典](evaluations/labels.md) | 执行错误码与算子标签 |
| [阶段 2 · M0 基线协议](evaluations/m0-baseline.md) | 配置冻结、样本范围、计分、产物与裁决层检查 |
| [阶段 3 · M1 实验协议](evaluations/m1-experiments.md) | 实验组、业务口径版本、运行与 G3 验收 |
| [M2 多轮计分与 G4 验收](evaluations/m2-acceptance.md) | 多轮计分与验收口径 |
| [规划轨迹与离线回放](planning-tools.md#运行产物与离线回放) | 可选轨迹字段、诊断命令与回退样例 |
| [跨会话 Memory 配对评测](evaluations/memory-pair.md) | 冻结 dev 快照、双臂执行、离线计分与验收结果 |
| [Memory 轨迹与离线复核](architecture/memory-preferences.md#轨迹记录与离线复核) | 合成快照、可共享字段、命中及回退样例 |
| [最终评测报告（阶段 8.0）](evaluations/final-report.md) | 冻结版本的 dev / test 主结果、ablation、误差矩阵与复现命令 |
| [数据集契约与校验](evaluations/dataset-contract.md) | 样本字段、本人数据契约、gold 校验、已有集合与后续规划 |

## 维护约定

- 协议细节在对应子文件维护，本页保留导航与通用约束，避免重复维护同一规则。
- 阶段编号以 [阶段计划](plan.md) 为准；M0、M1、M2 表示模型或基线版本。
- 实验执行方法见 [实验执行协议](experiment_protocol.md)，当前进度与运行结果见 [当前状态](status.md)。
- 历史冻结版本保留原日期和上下文，不因文档拆分改写为当前结论。

## 运行协议

1. 评测前固定 `temperature=0.0`、`seed=42`、`enable_thinking=False`。
2. 所有 SQL（含 gold）必须走沙箱。
3. 每次运行记录：模型名、seed、逐题 SQL、EX、耗时、错误码。
4. `test` 集封存，只在最终版跑一次；few-shot 只从 dev 取。
5. 模型或 embedding 变更必须作为独立 experiment 记录。

## 命令

```bash
uv run python -m sqlmate.evaluation.cli
uv run python -m sqlmate.evaluation.cli --limit 3
uv run python -m sqlmate.evaluation.cli --file data/eval/dev.json
```
