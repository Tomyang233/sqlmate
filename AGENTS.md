# AGENTS.md

面向 Agent 的操作规则。稳定的、每次任务都要遵守的内容放这里；
架构、数据、评测口径与选型原因见 `docs/`。

## 项目

Olist 巴西电商数据集上的中文 Text-to-SQL Agent，目标是可复现的 EX 评测 +
可展示的澄清/自修复编排。阶段计划见 [docs/plan.md](docs/plan.md)。
会话前端独立在 `../sqlmate_frontend`（React + TS + Vite），后端只提供 `/api/*`。

## 快速命令

```bash
uv run pytest                              # 全部测试
uv run python -m sqlmate.evaluation.cli     # smoke 评测（10 条）
uv run python scripts/preflight.py          # 交付前自检（不调模型、不写业务数据）
uv run uvicorn sqlmate.web.app:app --port 8000   # 后端 API
docker compose up -d --build                # 一键启动 数据库 + 后端 + 前端（8080）
cd ../sqlmate_frontend && npm run dev       # 前端（需 Node 20+，本机默认 12）
```

### 本地手动启动

前端需 Node 20+；本机默认 Node 12，先切 nvm：

```bash
# 终端 1：后端（仓库根目录，默认 8000）
uv run uvicorn sqlmate.web.app:app --port 8000

# 终端 2：前端（默认 5173，Vite 代理 /api 到 8000）
cd ../sqlmate_frontend
source ~/.nvm/nvm.sh && nvm use 20
npm run dev -- --port 5173
```

- 会话页：`http://127.0.0.1:5173/#/chat`；能力证据页：`http://127.0.0.1:5173/#/evidence`
- 证据页只读 `artifacts/runs/`，不启动数据库 / 模型也能看；会话页提问需要数据库与模型配置。
- 前端构建：`npm run build`；停止服务：`fuser -k 8000/tcp 5173/tcp`（或各自终端 Ctrl-C）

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
9. `status.md` 的「当前事项」以一行阶段标识开头（形如 `阶段 N.x`）。**该标识里的阶段号
   `N` 一旦变化，先归档上一阶段、再写入新内容**：把「当前事项」中属于上一阶段的内容
   汇总进 `docs/history/stage_N.md`（文件不存在则新建，编号连续、不合并跨阶段），
   在「历史与协议入口」补链接，最后才写新阶段。顺序不可颠倒；跨仓库进行的阶段同样在
   此时归档，素材不全处标 `[假设]` 并注明来源。
   补充触发：实验结束、明确收尾、长时间等待前、跨天或更换会话前，若已存在尚未归档的
   阶段性内容，同样按上述流程处理。归档结论标注 `[已验]` / `[妥协]` / `[假设]`。

## 编号与结构原则

- 阶段任务编号以 [docs/plan.md](docs/plan.md) 为唯一来源；引用步骤写 `阶段 N.x`。
- `M0–M6` 仅表示模型 / 基线版本与 run 的 `stage` 标签，不与阶段号互称。
- 文件按职责放入现有包；边界稳定后按能力归类，不提前建目录。
  结构搬迁与行为修改分开，前后都需测试全绿；详细规则见下方按需查询入口。

## 修改流程

1. 改代码后先 `uv run pytest`。
2. 涉及生成/评测的改动，再跑 smoke 评测确认 EX 没退化。
3. 改裁决层（`compare` / `attribution` / `summary.summarize` / 数据集闸门）后，
   对改动文件跑一次变异检查，并给新增分支补负向用例：
   命令、算子说明、结果解读与项目陷阱见 [D14 使用速查](docs/decisions/d14.md)。
4. 实验记录写入 `artifacts/runs/`（模型、seed、逐题 SQL、EX、耗时）。
5. 更新 `docs/status.md` 中的进度与已知问题。

## 按需查询

执行相关任务前，先查阅对应文档中的规则与操作说明：

- 已指定 `阶段 N.x`：先搜索标题，读取该步骤及所属阶段的目标、验收门、易错点；
  仅在实现需要时读取命中的协议或细节段落，不默认整读主计划和子文件。
- 未指定阶段、需要判断下一步：读 `status.md`「当前事项 / 下一步」，再读对应阶段。
- 只有跨阶段规划、维护编号体系或全局审查才整读 `plan.md`；历史仅在追溯证据时读取。
  用 `rg -n` 定位标题，再按行段读取；按需查询表是导航，不是逐文件通读清单。

| 任务 | 查询入口 |
|---|---|
| 确认当前进度、下一步或已知问题 | [当前状态](docs/status.md) |
| 引用或维护阶段任务、编号与验收门 | [阶段计划](docs/plan.md) |
| 定位模块、新增或移动文件、拆分目录 | [架构：目录、结构拆分与目录归类、调用链](docs/architecture.md) |
| 按标题读取文档、拆分文档并记录、使用模块搬迁工具 | [文件整理脚本](scripts/file_organization/README.md) |
| 安装或同步依赖 | [D2：uv 环境](docs/decisions/d2.md) |
| 验证模型连通性 | [D5：模型接入](docs/decisions/d5.md) |
| 在已有授权和权限内修改配置 | [D7：配置文件保护与修改步骤](docs/decisions/d7.md) |
| 启动或维护数据库、规范化数据、查询表结构 | [数据说明](docs/data.md) |
| 修改生成或评测、运行评测 | [评测协议与命令](docs/evaluation.md) |
| 修改裁决层或数据集闸门 | [D14：变异检查使用速查](docs/decisions/d14.md) |
| 设计实验、判断噪声与回滚 | [实验执行协议](docs/experiment_protocol.md) |
| 新增或维护评测样本 | [数据集契约与编号](docs/evaluations/dataset-contract.md)、[填表手册](docs/dataset_authoring_guide.md) |
| 新增抽查或走查记录 | [抽查编号与记录约定](docs/spotchecks.md) |
| 查询选型原因、新增或维护 ADR | [决策索引与编号约定](docs/decisions.md) |
