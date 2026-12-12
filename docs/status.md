# 当前状态

> 更新于 2026-12-12。只保留当前结论、阻塞和下一步；执行经过见阶段历史。

## 当前事项

阶段 0–4 主路径完成；阶段 4 G4 已于 2026-12-12 修复复评通过，下一步进入
[阶段 5 · M3 自修复](plan.md#stage-5)。test 继续封存，尚未进入最终评测。
阶段 3 的 A2 未触发、A3 未启用，不阻塞收尾。runner 职责拆分已完成。

## 下一步

1. 在可用的模型与数据库环境补跑解耦后的 smoke；后续独立处理运行时 gold/EX 依赖及比较器归属。
2. 按阶段 5.0 完成错误回灌、有界重试与修复轨迹；先解决 Edge 首轮执行失败样本不足
   的评测设计问题，再按 [实验协议](experiment_protocol.md) 冻结实验卡。
3. 阶段 5.1 产出错误类型 × 修复成功率矩阵；后续按计划推进可视化与部署。
4. 低优先：按需补归因模块 `_parse` / `_normalize` 异常分支及
   `_has_temporal_literal`、`_trunc_info` 的负向用例，不追求杀死等价变异；
   引入口径后的 `ambiguous_005/006` 标签可继续精化。

## 最近验收

M2 模拟器 v2 对 `wrong_slot` 弃权，不覆盖首轮终态；复评 G4 七门通过。
完整指标、run ID、退化和成本见 [阶段 4 修复复评](history/stage_4.md#阶段-4--m2-g4-修复复评2026-12-12)。
这是验收结论，不表示 CLI 默认开关已修改；运行参数见 [澄清执行入口](plans/stage-4-clarification.md)。

## 已知问题

1. edge 集的执行错误陷阱对当前模型 0/10 命中，命中率**不作为 edge 的通过指标**；Edge-30 已按
   `coverage.md` §8 补齐（2026-12-08），语义陷阱仍归 Clear / Ambiguous。命中率低会压缩自修复的
   样本量，这是 M3 需单独解决的问题，不能通过把语义陷阱塞进 Edge 来补
2. 网关延迟尖峰可能影响 P95，需要更多样本才能判断分布
3. `db/init/04_roles.sql` 使用占位密码创建 `olist_ro`；`docker compose down -v`
   重建后需把该账号密码同步为 `.env` 中 `SQLMATE_DSN` 的密码，否则 sandbox 会报
   password authentication failed

## 历史与协议入口

- 历史：[阶段 0](history/stage_0.md) · [阶段 1](history/stage_1.md) ·
  [阶段 2](history/stage_2.md) · [阶段 3](history/stage_3.md) · [阶段 4](history/stage_4.md)
- 规则与命令：[评测协议](evaluation.md) · [数据与数据库](data.md)
- 最近经过：[测试审计](history/stage_4.md#解耦前测试审计2026-12-12) ·
  [文档维护](history/stage_4.md#文档维护2026-12-12)

## 最近结构调整

2026-12-12：runner 拆为 results / single_case / records / summary，保留批量调度与公共导入兼容；
474 passed、19 skipped；真实 smoke 因凭据缺失受阻，详见 [runner 解耦记录](history/stage_4.md#runner-职责解耦2026-12-12)。
