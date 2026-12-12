# 阶段 0 · 数据与脚手架

[返回当前状态](../status.md) · [阶段计划](../plan.md)

本页保留该阶段的历史执行与验证记录；当前问题与下一步以状态首页为准。

## 已完成记录

### 数据与执行基础

- OLIST 9 个 CSV 快照与 sha256 清单（`data/manifest.md`）
- PostgreSQL 16 + pgvector 容器 `sqlmate-pg`，9 表导入约 155 万行
- 只读账号 `olist_ro`（5s 超时 + 只读事务）
- 只读 SQL 沙箱：单 SELECT、9 表白名单、强制 LIMIT、结构化错误码
- EX 结果集比较器：忽略列序/别名/行序、浮点容差、NULL、重复行
- `.env` 配置 + 模型工厂（学校网关、DeepSeek 主模型、Qwen3-Embedding）
- 最小链路：问题 → 生成 SQL → 沙箱 → EX
### 城市列 ASCII 规范化（2026-12-07）

新增 `scripts/normalize_olist.py`，
  只处理 customers / sellers / geolocation 三个城市列，输出 `data/derived/`
  供 DB 初始化 COPY；城市列加 `COLLATE "C"` 与 ASCII CHECK 约束。
  实测 customers 4,119 不变；sellers 611 → 587（6 行 NULL）；
  geolocation 8,011 → 5,945（4 行 NULL），`sao paulo` 合并后 160,721 行。
  重建后 gold 58/58 通过，smoke 3/3 EX，测试 148 passed / 16 skipped
## 早期链路验证结果（原“最近结果”）

- LLM 冒烟：DeepSeek 调用成功，关闭 thinking 无 `reasoning_content`
- Embedding：Qwen3-Embedding-8B 返回 4096 维
- smoke 评测（10 条）：EX 10/10，执行通过率 100%
- 城市规范化后 smoke 评测（3 条，2026-12-07）：EX 3/3，执行通过率 100%
- gold 校验（30 条）：30/30 通过
- 落盘验证：1 条端到端运行生成完整产物，失败清单、分层统计与 token 用量正常
- 归因链路验证：2 条真实样例端到端通过，产物包含 `failure_types` / `semantic_errors` 与逐题 attribution
- token 采集：单条样例输入 1328 / 输出 45 / 合计 1373
- 延迟：多数 0.5–3s，但出现网关侧尖峰（单题 28s、116s；修复前 run 的 p95 62s / max 71s），非稳定复现

