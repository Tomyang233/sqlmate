# M2 多轮计分与 G4 验收

[返回评测协议](../evaluation.md)

1. 主指标为 dev 140 的 `EX@final`，`EX@first` 只作首轮观测；两者分母都固定为 140。
   同时报告 `失败 → 正确` / `正确 → 失败`、净增、平均轮数（全体与实际追问样本）及
   检测 / 首轮 / 澄清轮的 token 与延迟拆分。
2. 应澄清集合在运行前冻结为 dev Ambiguous 中 gold 槽位属于 M2 v1 六槽位的 22 条。
   `scripts/score_m2.py freeze` 将样本 ID、协议哈希与数据集 SHA-256 写入目标清单；
   评分时重新推导并逐项校验，不能按运行结果增删样本或改变分母。
3. 单题澄清成功必须完成「检测到歧义 → 问对 gold 槽位 → `matched` 作答 → 澄清轮
   最终 EX」，且终态来自第 2 轮。澄清成功率固定为成功数 / 22；其余 13 条非目标槽位
   Ambiguous 仍进入 dev 总 EX，但不进入该成功率。
4. Clear 误追问按 `detection.divergent=true` 或实际进入澄清轮任一发生即计，覆盖
   「已提问但作答 / 重生成失败」的情况；G4 要求 0/83。
5. 与 A1.1 逐题配对：Ambiguous `EX@final` 必须高于 23/35，dev 总 EX 不低于 119/140；
   Ambiguous 增益必须能逐题归因到上述澄清成功链，所有 `正确 → 失败` 都登记。
   每题 `attempts` 数不得超过 `max_turns`，`final_turn` 必须指向有效轮次。
6. 全程只使用 dev，不用 test 调槽位、阈值或目标集。

复现命令：

```bash
uv run python -m scripts.score_m2 freeze \
  --dataset data/eval/gold.json --output artifacts/m2/targets_dev.json
uv run python -m scripts.score_m2 score \
  --dataset data/eval/gold.json --targets artifacts/m2/targets_dev.json \
  --baseline-dir artifacts/runs/<A1.1> --run-dir artifacts/runs/<M2>
```

评分在候选目录写入 `acceptance.json` 与 `acceptance.md`；G4 未通过时命令返回 1，
产物仍保留，便于登记负结果。

