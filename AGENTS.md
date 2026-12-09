# AGENTS.md

面向 Agent 的操作规则。稳定的、每次任务都要遵守的内容放这里；
架构、数据、评测口径与选型原因见 `docs/`。

## 项目

Olist 巴西电商数据集上的中文 Text-to-SQL Agent，目标是可复现的 EX 评测 +
可展示的澄清/自修复编排。阶段计划见 [docs/plan.md](docs/plan.md)。

## 快速命令

```bash
uv sync                                      # 同步依赖
uv run pytest                                # 全部测试
uv run python -m sqlmate.evaluation.cli     # 跑 smoke 评测（10 条）
uv run python -m sqlmate.evaluation.cli --limit 3
uv run python scripts/smoke_llm.py           # 仅验证模型连通性
uv run python scripts/normalize_olist.py     # 生成 data/derived/ 城市列规范副本
cd db && docker compose up -d                # 启动 PostgreSQL
cd db && docker compose ps
```

## 硬约束

1. `data/raw/` 是只读快照，不修改、不覆盖、不提交 CSV。
2. `.env` 已设为 `400 + chattr +i`：不读取内容到对话、不打印、不提交。
   修改前先解锁，改完恢复：
   ```bash
   sudo chattr -i .env && chmod 600 .env
   # 修改
   chmod 400 .env && sudo chattr +i .env
   ```
3. 所有 SQL（包括 gold）必须经过 `sqlmate.execution.sandbox.execute_sql`，
   不允许绕过沙箱直接连库执行。
4. 评测必须使用 `sqlmate.evaluation.compare.compare_result_sets`，
   不允许肉眼比对结果。
5. `sqlmate/pipeline.py` 已废弃，不要引用、不要恢复旧导入路径。
6. 测试集 `test` 封存，只允许最终版跑一次；few-shot 只能来自 dev。
7. 换模型必须记录模型名、seed、温度；换 embedding 模型或维度必须重建向量索引。
8. 不创建 `utils.py` / `common/` 这类垃圾桶模块，按职责命名。

## 编号约定

- 任务编号以 `docs/plan.md` 为唯一来源：阶段写 `阶段 N`，阶段内写 `N.0`、`N.1`……
- `M0–M6` 只表示模型 / 基线版本与 run 的 `stage` 标签，不与阶段号互称；对应关系见
  `plan.md` 阶段总览。
- `docs/decisions.md` 的 `D1`～`D15` 是 ADR 序号，不是任务步骤编号。
- 抽样记录用 `SC-NNN`；样本 ID 用 `{category}_{NNN}`，只追加、不重排、不复用。
- 引用任务步骤时写 `阶段 N.x`，不要只写裸字母编号。

## 目录

```
data/raw/          原始 CSV（只读）
data/eval/         gold 集（smoke/dev/test）
db/                docker-compose 与初始化 SQL
docs/              计划、架构、数据、评测、选型、状态
sqlmate/execution/ 沙箱与 schema
sqlmate/agent/     SQL 生成（后续澄清、自修复）
sqlmate/evaluation/ EX 比较、评测循环、CLI
tests/unit/        单元测试
tests/integration/ 需要真实数据库的测试
artifacts/runs/    每次评测产物（gitignore）
```

## 修改流程

1. 改代码后先 `uv run pytest`。
2. 涉及生成/评测的改动，再跑 smoke 评测确认 EX 没退化。
3. 改裁决层（`compare` / `attribution` / `runner.summarize` / 数据集闸门）后，
   对改动文件跑一次变异检查，并给新增分支补负向用例：
   ```bash
   uv run testteeth run sqlmate/evaluation/compare.py \
     --pytest-args "tests/unit/test_evaluation_compare.py" --workers 4
   ```
   完整命令、算子说明、结果解读与项目陷阱见 `docs/decisions.md` D14「使用速查」。
4. 实验记录写入 `artifacts/runs/`（模型、seed、逐题 SQL、EX、耗时）。
5. 更新 `docs/status.md` 中的进度与已知问题。

## 文档索引

- 阶段计划：`docs/plan.md`
- 模块与调用链：`docs/architecture.md`
- 表结构、行数、数据质量问题：`docs/data.md`
- EX 定义、语义归因体系与评测协议：`docs/evaluation.md`
- 选型原因（ADR）：`docs/decisions.md`
- 随机抽查与走查问题：`docs/spotchecks.md`
- 当前进度与下一步：`docs/status.md`
