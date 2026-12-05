# 架构

## 调用链

```text
用户问题
  -> agent/generate.py   拼 schema prompt，调用 LLM，清洗 SQL
  -> execution/sandbox.py 只读执行（白名单/强制 LIMIT/超时/结构化错误）
  -> evaluation/compare.py 结果集等价比较（EX）
  -> evaluation/runner.py 汇总指标与逐题记录
```

## 模块职责

| 模块 | 职责 | 不负责 |
|---|---|---|
| `sqlmate/settings.py` | 从 `.env` 读取配置，提供 `sql` / `fast` 角色 | 不创建模型实例 |
| `sqlmate/llm.py` | 模型工厂，处理 thinking 传参、embedding 客户端 | 不拼 prompt |
| `sqlmate/execution/schema.py` | 9 表 schema 文本与易错点 | 不做检索 |
| `sqlmate/execution/sandbox.py` | 安全执行 SQL，统一错误码 | 不做结果比较 |
| `sqlmate/agent/generate.py` | prompt、SQL 提取、生成 | 不做评测 |
| `sqlmate/evaluation/compare.py` | EX 结果集比较 | 不连数据库 |
| `sqlmate/evaluation/attribution.py` | 语义错误归因：SQL 结构特征 + 固定优先级规则 | 不执行 SQL、不调用 LLM |
| `sqlmate/evaluation/runner.py` | 评测循环、指标汇总 | 不生成 SQL |
| `sqlmate/evaluation/cli.py` | 命令行入口 | 不实现业务 |

## 关键设计

1. **唯一 SQL 出口**：预测 SQL 和 gold SQL 都走同一个沙箱，保证比较环境一致。
2. **只读账号**：沙箱连接 `olist_ro`，数据库层再兜底一次只读。
3. **结构化错误**：沙箱把 SQLSTATE 映射为 `syntax_error` / `table_not_found` /
   `column_not_found` / `timeout` 等，后续自修复直接消费。
4. **schema 与业务口径分离**：`schema.py` 只描述结构，业务口径计划单独注入，
   便于做 ablation。

## 后续模块（尚未实现）

| 阶段 | 模块 | 作用 |
|---|---|---|
| M1 | `retrieval/` | schema 检索、pgvector 索引、外键图补全 |
| M2 | `agent/clarify.py` | 歧义检测与追问 |
| M3 | `agent/repair.py` | 错误回灌与重试 |
| M5 | `api/` | FastAPI + SSE |
| M4 | `web/` | 对话页与图表 |
