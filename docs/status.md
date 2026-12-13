# 当前状态

> 更新于 2026-12-13。只保留当前结论、阻塞和下一步；执行经过见阶段历史。

## 当前事项

阶段 0–5 主路径已完成，阶段 5 · M3 自修复通过验收门 G5，M2+M3 组合冒烟完成。
验收指标与执行记录见 [阶段 5 历史](history/stage_5.md)。test 继续封存，尚未进入最终评测。
阶段 3 的 A2 未触发、A3 未启用，不阻塞后续工作。

下一阶段：**阶段 6 · M4 可视化 + 解释（lite）**。

## 下一步

先优化 Agent 流程，再推进可视化与解释展示；具体设计在阶段 6 开始时展开。

## 已知问题

- 检测比较器归属仍待整理；低优先的归因负向用例和部分歧义标签精化按需处理。
- 当前 Agent 环境的全量集成测试与真实 smoke 仍受受保护配置的访问限制；
  最近验证范围见 [阶段 5 历史](history/stage_5.md)。Pyright 既有错误已清零。
- 执行错误样本较少，修复率只报方向；网关延迟尖峰对 P95 的影响仍需更多样本判断。
- 数据库重建后须同步只读账号密码与配置，避免沙箱认证失败。

## 历史与协议入口

- 历史：[阶段 0](history/stage_0.md) · [阶段 1](history/stage_1.md) ·
  [阶段 2](history/stage_2.md) · [阶段 3](history/stage_3.md) ·
  [阶段 4](history/stage_4.md) · [阶段 5](history/stage_5.md)
- 规则与命令：[评测协议](evaluation.md) · [数据与数据库](data.md)
- 架构：[总览](architecture.md) · [Agent 流程](architecture/agent-flow.md) ·
  [契约与运行约束](architecture/contracts.md)

架构子文档统一放在 `docs/architecture/`，由总览链接进入，直接维护，无需拆分清单。
