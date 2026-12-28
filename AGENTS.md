# AGENTS.md

面向 Agent 的操作规则。稳定的、每次任务都要遵守的内容放这里；
架构、数据、评测口径与选型原因见 `docs/`。

## 项目

Olist 巴西电商数据集上的中文 Text-to-SQL Agent，目标是可复现的 EX 评测 +
可展示的澄清/自修复编排。v1 已冻结，阶段计划见 [docs/plan.md](docs/plan.md)。
v2 能力补全与验收见 [docs/v2-plan.md](docs/v2-plan.md)，当前进度见 [docs/status.md](docs/status.md)。
会话前端独立在 `../sqlmate_frontend`（React + TS + Vite），后端只提供 `/api/*`。

## 快速命令

```bash
uv run pytest                              # 全部测试
uv run python -m sqlmate.evaluation.cli     # smoke 评测（10 条）
uv run python scripts/preflight.py          # 交付前自检（不调模型、不写业务数据）
uv run uvicorn sqlmate.web.app:app --port 8000   # 后端 API
docker compose up -d --build                # 一键启动 数据库 + 后端 + 前端（8080）
cd ../sqlmate_frontend && npm run dev       # 前端（需 Node 20+）
```

启动、端口及构建步骤见 [README](README.md)。本机默认 Node 12 时先执行
`source ~/.nvm/nvm.sh && nvm use 20`。证据页可离线查看，会话提问需要数据库与模型配置。

pytest 临时结果统一写入 `.pytest-tmp/current`，每次运行会清空该目录。
并行运行时用 `--basetemp=.pytest-tmp/<独立运行名>` 覆盖，避免互相清理。
缓存留在 `.pytest_cache/`，长期报告放 `artifacts/` 或 `docs/`。

## 硬约束

1. `data/raw/` 是只读快照，不修改、不覆盖、不提交 CSV。
2. `.env` 已设为 `400 + chattr +i`：不读取内容到对话、不打印、不提交。
   测试入口不读 `.env`：`tests/conftest.py` 置 `SQLMATE_SKIP_DOTENV=1`，单测只用默认值，
   集成测试只认显式注入的 `SQLMATE_DSN` / `SESSION_DSN` / `SQLMATE_KNOWLEDGE_TEST_DSN`。
3. 所有 SQL（包括 gold）必须经过 `sqlmate.execution.sandbox.execute_sql`，
   不允许绕过沙箱直接连库执行。
4. 评测必须使用 `sqlmate.evaluation.adjudication.compare.compare_result_sets`，
   不允许肉眼比对结果。
5. `sqlmate/pipeline.py` 已废弃，不要引用、不要恢复旧导入路径。
6. 测试集 `test` 封存，只允许最终版跑一次；few-shot 只能来自 dev。
7. 换模型必须记录模型名、seed、温度；换 embedding 模型或维度必须重建向量索引。
8. 不创建 `utils.py` / `common/` 这类垃圾桶模块，按职责命名。
9. `status.md` 的「当前事项」以阶段标识（如 `阶段 N.x`）开头。阶段号变化时，
   **先归档上一阶段，再补「历史与协议入口」链接，最后更新当前事项**。
   v1 归入 `docs/history/stage_N.md`，编号连续，不合并跨阶段。
   v2 按 `v2.N` 归入 `docs/history/v2_N.md`，子任务随所属任务归档。
   跨仓库同样适用。实验结束、明确收尾、长时间等待前、跨天或换会话前，
   有未归档内容时执行相同流程。结论标 `[已验]` / `[妥协]` / `[假设]`，
   素材不全处标假设并注明来源。

## 编号与结构原则

- v1 阶段任务编号以 [docs/plan.md](docs/plan.md) 为唯一来源；引用步骤写 `阶段 N.x`。
- v2 任务编号以 [docs/v2-plan.md](docs/v2-plan.md) 为唯一来源；引用任务写 `v2.N`，
  子任务写 `v2.N.x`，与 v1 阶段号分别维护。
- 计划定义任务与验收门；执行和验收历史查 `docs/history/v2_N.md`。
- `M0–M6` 仅表示模型 / 基线版本与 run 的 `stage` 标签，不与阶段号互称。
- 文件按职责放入现有包；边界稳定后按能力归类，不提前建目录。
  结构搬迁与行为修改分开，前后都需测试全绿；详细规则见下方按需查询入口。

## 修改流程

1. 改代码后先 `uv run pytest`。
2. 涉及生成/评测的改动，再按 [评测协议](docs/evaluation.md) 跑 smoke 确认 EX 未退化。
   模型或数据库不可用时记录阻塞和未验证范围，保持 test 封存。
3. 改裁决层（`compare` / `attribution` / `summary.summarize` / 数据集闸门）后，
   对改动文件跑一次变异检查，并给新增分支补负向用例：
   命令、算子说明、结果解读与项目陷阱见 [D14 使用速查](docs/decisions/d14.md)。
4. 实验记录写入 `artifacts/runs/`（模型、seed、逐题 SQL、EX、耗时）。
5. 更新 `docs/status.md` 中的进度与已知问题。

## 按需查询

执行相关任务前，先查阅对应文档中的规则与操作说明：

- 未指定任务时，先读 `status.md` 的「当前事项 / 下一步」。
- 用 `rg -n` 在对应计划中定位 `阶段 N.x` 或 `v2.N.x`，按段读取目标、验收门和易错点；
  实现需要时再读关联协议，追溯证据时查对应历史。
- 仅跨阶段规划、维护编号体系或全局审查时整读计划。下表按需查询。

| 任务 | 查询入口 |
|---|---|
| 确认当前进度、下一步或已知问题 | [当前状态](docs/status.md) |
| 引用或维护任务编号与验收门 | [v1 阶段计划](docs/plan.md)、[v2 计划](docs/v2-plan.md) |
| 修改跨会话 Memory 或复核配对评测 | [偏好与轨迹契约](docs/architecture/memory-preferences.md)、[Memory 配对评测](docs/evaluations/memory-pair.md)、[D22 授权](docs/decisions/d22.md) |
| 定位或调整模块与目录 | [架构与调用链](docs/architecture.md)、[文件整理脚本](scripts/file_organization/README.md) |
| 安装依赖、验证模型、修改配置 | [D2：uv](docs/decisions/d2.md)、[D5：模型接入](docs/decisions/d5.md)、[D7：配置保护](docs/decisions/d7.md) |
| 启动或维护数据库、规范化数据、查询表结构 | [数据说明](docs/data.md) |
| 修改生成或评测、运行评测 | [评测协议与命令](docs/evaluation.md) |
| 修改裁决层或数据集闸门 | [D14：变异检查使用速查](docs/decisions/d14.md) |
| 设计实验、判断噪声与回滚 | [实验执行协议](docs/experiment_protocol.md) |
| 新增或维护评测样本 | [数据集契约与编号](docs/evaluations/dataset-contract.md)、[填表手册](docs/dataset_authoring_guide.md) |
| 新增抽查或走查记录 | [抽查编号与记录约定](docs/spotchecks.md) |
| 查询选型原因、新增或维护 ADR | [决策索引与编号约定](docs/decisions.md) |
