# AI 编程工具协作工作流

> 本文记录「人与 AI 编程工具（coding agent）如何协作完成本项目的开发与交付」，以及产出如何被验证和留痕。
> 它与 [AGENTS.md](../AGENTS.md) 分工：`AGENTS.md` 是每次任务都要遵守的稳定操作规则，本文是协作方法、人工把关关卡与过程证据的组织方式；规则正文只链接不重复维护。
> 项目本身的能力边界与验收结论见 [当前状态](status.md)，评测口径见 [评测协议](evaluation.md)。

## 定位与边界

本文记录的是**开发方式**：人与 AI 编程工具如何协作完成需求实现、验证与交付。它与产品运行时是否包含大模型是两回事——SQLMate 里的 LLM / RAG / Agent 是面向终端用户的运行时能力，选型与实验见 [决策索引](decisions.md) 与 [阶段历史](status.md#历史与协议入口)，不在本文范围。

边界与核验约定先说清：

- 本文只整理**真实发生过**的工具用法与产物，效率和质量只用可查的数字（提交数、测试数、验收门、产物），不编造「效率提升 X%」之类的推断值，不虚构 co-author 或工具署名。
- 据维护者说明，切换工具的主因是额度限制。各阶段主力工具、实际参与范围与核实状态见[第二节](#二阶段与工具分工)。
- 会话统计与第四节的人机分工来自本地记录。公开链接可核验代码变更、验收结果和决策，无法据此确认某次提交的具体编写者或所用模型；因此文中凡归属未核实处均显式标注，不把推断写成事实。

## 一、上下文供给：让 AI 在约束内工作

给 AI 的上下文不是整仓倾倒，而是按 [AGENTS.md 按需查询](../AGENTS.md#按需查询) 分层投喂，目标是「读得少、不越界」：

| 上下文层 | 来源 | 作用 |
|---|---|---|
| 每次任务必读 | `AGENTS.md` | 9 条硬约束、快速命令、修改流程、编号与归档纪律。[D8](decisions/d8.md) 的文档分层与 [D9](decisions/d9.md) 的评测先行、test 封存均于 2026-12-04 定档 |
| 当前状态 | [status.md](status.md)「当前事项 / 下一步」 | 未指定任务时的入口，避免基于过时结论行动 |
| 任务规格 | [plan.md](plan.md) / [v2-plan.md](v2-plan.md) 按 `阶段 N.x` / `v2.N.x` 定位 | 目标、验收门、易错点，用 `rg -n` 按段读取，不整读 |
| 协议与契约 | [评测协议](evaluation.md)、[架构](architecture.md)、[ADR 索引](decisions.md) | 只在实现需要时读取对应子文件 |
| 证据与历史 | `artifacts/runs/`、`docs/history/` | 追溯已有结论，不重复实验 |

关键约束通过 `AGENTS.md` 前置注入，而不是靠每次口头提醒：`data/raw/` 只读、`.env` 不读不打印不提交、所有 SQL 必须走沙箱、评测必须走裁决层比较、`test` 封存只跑一次、不建 `utils.py` 之类垃圾桶模块、换模型记录模型名/seed/温度。这些约束把「AI 可以改什么、不能碰什么」固定下来。

## 二、阶段与工具分工

时间含前期规划与后续复验，阶段划分见[阶段历史](status.md#历史与协议入口)。主力工具按维护者说明填写，核实状态只覆盖可定位的参与记录。跨阶段任务按主要目的归类，12 月 29 日的发布复验归入阶段 7。

| 阶段 | 时间 | 主力工具 | 代表产出 | 公开证据 | 核实状态 |
|---|---|---|---|---|---|
| 阶段 0–2 | 2026-12-03 ~ 12-08 | TRAE | 诊断骨架、评测集扩集与闸门、M0 基线 | [初始化](https://github.com/Tomyang233/sqlmate/commit/9d225e2309ad1b4ba79964f644768476122f97a7) · [评测集](https://github.com/Tomyang233/sqlmate/commit/69ed3b09b41dd375c80b1538d8ae72395be5610a) · [M0](https://github.com/Tomyang233/sqlmate/commit/9524cbb025c4bb53351ed888c04a92f28670401a) | 已核实 19 个相关会话，覆盖诊断骨架、扩集与 M0 基线 |
| 阶段 3–5 | 2026-12-09 ~ 12-14 | TRAE，Codex 参与 | M1 业务口径注入、M2 澄清编排、M3 自修复；时间边界讨论与文件整理工具 | [阶段 3](history/stage_3.md) · [阶段 4](history/stage_4.md) · [阶段 5](history/stage_5.md) | 已核实 10 个相关会话；Codex 参与已核实 |
| 阶段 6–8 | 2026-12-14 ~ 12-20，12-29 补验 | TRAE，Codex 参与 | 会话服务与能力证据页、工程化与公网交付、G8 清理与最终评测 | [阶段 6](history/stage_6.md) · [阶段 7](history/stage_7.md) · [阶段 8](history/stage_8.md) | 已核实 14 个相关会话；阶段 6 实现、阶段 7 工程化与阶段 8 G8 清理已核实，Codex 参与阶段 7 补验和阶段 8 交付复核 |
| v2.1 | 2026-12-20 ~ 12-21 | Codex | RAG 探针与配对复核 | [配对验收](history/v2_1.md) | 已核实 1 个 Codex 会话；另有 1 个 TRAE 会话处理限流续跑与报告口径 |
| v2.2 | 2026-12-21 ~ 12-28 | Codex，WorkBuddy 参与收口 | Planning 工具契约、限流诊断、配对与轨迹复核；语义口径校准与 v6 复验收口 | [规划工具与复验](history/v2_2.md) · [收口提交](https://github.com/Tomyang233/sqlmate/commit/68528618c0400dc6f9c9697e6e6663aafbd65dd7) | 已核实 12 个 Codex 会话；另有 3 个 TRAE 会话做诊断复验、日期规则收窄与收口复核，WorkBuddy 完成语义口径校准与 v6 复验收口（提交 `6852861`），见下方统计口径 |
| v2.3 | 2026-12-22 ~ 12-24 | Codex | Memory 授权、回退、轨迹与配对复核 | [偏好与授权验收](history/v2_3.md) | 已核实 5 个相关会话 |
| v2.4 | 2026-12-24 ~ 12-25 | Codex | 双端压测、显存补采与复验材料 | [实验归档](history/v2_4.md) | 已核实 2 个相关会话 |
| 收尾与文档固化 | 2026-12-19 ~ 12-29 | WorkBuddy | 隔离迁移测试脚手架、v2.2 语义口径校准与 v6 复验收口、v6 产物包、真实部署卷指标表补建与写入验证、协作工作流文档入库与 README 入口 | [6852861](https://github.com/Tomyang233/sqlmate/commit/68528618c0400dc6f9c9697e6e6663aafbd65dd7) · [7f36854](https://github.com/Tomyang233/sqlmate/commit/7f36854f160771b4dbf000e860b15bf09b6cb99e) · [248f8ac](https://github.com/Tomyang233/sqlmate/commit/248f8ac870481ddfe96f1c79eb18578ca0a3decb) · [1fba70e](https://github.com/Tomyang233/sqlmate/commit/1fba70ead4f2c551aae0ed95c5a10de7ba032df9) | 已核实 15 个分组会话，见下方统计口径；工作流文档初版另有 1 个 TRAE 会话 |

**Codex 会话统计口径**。2026-12-09 至 12-29 的本地 SQLMate 历史记录共 42 个会话（含 3 个已归档）。按主要任务每个会话只计一次，v2 四项合计 20 个，其余 22 个涉及 v1、跨阶段维护或咨询。会话数用于说明核查范围，包含方案讨论和复核，不能换算成提交数、工作量或工具贡献比例。

会话元数据中，`gpt-6-astra` 12 个、`gpt-6-luna` 3 个、`gpt-6.2-sol` 24 个、`gpt-6.3-astra` 3 个。推理强度 Low / Medium / High 分别为 14 / 22 / 6 个。未逐轮核实配置变化，未计入独立 ChatGPT 网页对话或其他工具用量。

**TRAE 会话统计口径**。2026-12-03 至 12-29 的本地 TRAE 记录共 48 个会话，按首次出现日期归类、每个会话只计一次：阶段 0–2 共 19 个，阶段 3–5 共 10 个，阶段 6–8 共 14 个，v2.1 共 1 个，v2.2 共 3 个，工作流文档初版 1 个。会话元数据中 44 个会话记录的选择模型为 `glm-5.3-flash`（solo agent，mode 1），4 个无模型记录；该字段只保留会话最后一次选择，无法逐轮还原实际调用，故不据此计算模型占比，也未计入其他工作区或临时目录的会话。

**WorkBuddy 会话统计口径**。2026-12-19 至 12-29 的本地分组会话记录共 15 个（不含子会话）。其中产生仓库文件写入或提交的会话集中在四类：隔离迁移测试脚手架（`db/migration-test/`，沙盒限制下实跑未成、脚手架落地）、v2.2 语义口径校准与 v6 复验收口（`probe_constraints.py`、`diagnose_planning_constraints.py`、`qualify_planning_smoke.py`、`planning-retest-v6-plan.md` / `planning-retest-v6.json`，提交 `6852861` 并打包 `artifacts-dev-v2.2-v6.tar.gz`）、真实部署卷指标表补建与写入验证（`scripts/verify_web_metrics_tables.py`，提交 `7f36854`、`248f8ac`）、协作工作流文档入库与 README 入口（`docs/ai-dev-workflow.md`，提交 `1fba70e`）。其余会话为校招 JD 对照、限流与超时诊断、Memory 授权边界、Planning 生效复核、发布资产核查等分析与答疑。会话元数据未记录逐轮模型，故不据此计算模型占比。

运行时模型与压测配置不属于本文范围，见 [数据说明](data.md)、[D5 模型接入](decisions/d5.md) 与[第四节压测案例](#四人工把关与协作案例)。更换编程助手本身不触发 dev 140 复验；生成逻辑、评测代码或运行时配置变化时，按 [评测协议](evaluation.md) 和对应阶段验收门确定复验范围，切换嵌入模型或维度须重建索引。

## 三、任务拆解与执行循环

每个任务按「定位 → 实现 → 验证 → 归档」闭环，避免一次性把大目标交给 AI 自由发挥：

1. **定位**：先读 `status.md` 当前事项，在对应计划里按编号定位验收门与易错点；跨天或换会话前若有未归档内容，先执行归档流程（见 [D18](decisions/d18.md)）。
2. **实现**：按职责放入现有包，结构搬迁与行为修改分开，前后都要测试全绿；不提前建目录。
3. **验证**：改代码后先 `uv run pytest`；涉及生成/评测再按 [评测协议](evaluation.md) 跑 smoke 确认 EX 未退化；改裁决层后按 [修改流程](../AGENTS.md#修改流程) 跑一次变异检查并补负向用例。
4. **归档**：实验记录写入 `artifacts/runs/`（模型、seed、逐题 SQL、EX、耗时），更新 `status.md` 进度与已知问题；阶段号变化时「先归档上一阶段，再补历史入口链接，最后更新当前事项」，结论标 `[已验]` / `[妥协]` / `[假设]`。

一次任务拆成可独立验证的小步，每一步都有明确的「通过条件」，AI 产出不满足就当场返工，不累积到收尾。

## 四、人工把关与协作案例

维护者负责业务边界、授权范围、实验有效性和停止条件。下表只对会话可确认的动作标注工具。仅有仓库证据的事项列出项目约束与验收结果，核验口径见[第八节](#八核验口径与剩余边界)。

| 任务 | 维护者提出的问题或约束 | 协作与验收结果 | 公开证据 |
|---|---|---|---|
| 阶段 0–2 · 诊断与基线 | 将诊断冒烟与正式基线分开。M0 固定 dev 140，出现 `gold_error` 则整轮作废。 | TRAE 完成诊断骨架、评测集扩集与 M0 基线；诊断阶段复核自动归因，详见[第五节](#护栏的出处6-个失效案例)。M0 总体 EX 107/140，执行通过率 97.86%，无 `gold_error` 或 `llm_error`。 | [诊断与归因](history/stage_1.md) · [基线报告](evaluations/m0-baseline.md) · [阶段 2](history/stage_2.md) |
| 阶段 3 · 时间边界 | 用“两分钟前下单”说明“最近一单”应包含已经发生的订单。 | Codex 协助讨论统一时间上界；TRAE 完成 A1.1 锚点实现，A0/A1/A1.1 配对为 119/140（85.00%）。A1.1 明确包含锚点，窗口长度与粒度留给 M2 澄清。 | [锚点修订](https://github.com/Tomyang233/sqlmate/commit/6fd05d7d2a63982704b3c000743a28fa5398c647) · [阶段 3](history/stage_3.md) |
| 阶段 4 · 文档维护 | 保留阶段契约，减少重复阅读，核查评测拆分后的入口。 | Codex 协助精简计划、整理按需查询入口，将裁决入口更新为 `summary.summarize`，并同步 D14 的变异检查说明。同阶段 M2 澄清编排由 TRAE 实现（dev EX 89.29%）。 | [文档维护记录](history/stage_4.md#文档维护2026-12-12) · [D14](decisions/d14.md) |
| 阶段 5 · 文件整理 | 要求集中管理标题读取、文档拆分与模块搬迁脚本。 | Codex 协助将工具集中到 `scripts/file_organization/`。该轮只建设工具，未实际拆分架构文档；同阶段 M3 自修复由 TRAE 实现（dev EX 87.86%）。 | [整理记录](history/stage_5.md#验收与配套整理记录) · [脚本说明](../scripts/file_organization/README.md) |
| 阶段 7.1 / 7.2 · 发布 | 要求 SSH 按需启用，避免部署脚本引用未构建的前端镜像，并标明未实测环节。 | TRAE 先修复 GHCR 路径大小写与 SSH 缺失时跳过部署；Codex 排查 12-29 的发布 Actions、整理验收记录。手动 CD 发布了 API 镜像，跳过 SSH，生产部署与回滚未实测。指标表脚本的类型修复另经 CI 验证。 | [CD 修订](https://github.com/Tomyang233/sqlmate/commit/fe22c2781e0813b1f43c09cb8b6af9440f73e4f0) · [类型修复](https://github.com/Tomyang233/sqlmate/commit/193678ca84678e7b47a670a60ad7e2713960a49d) · [远程验收](history/stage_7.md#发布工作流修复与远程验收) · [指标验收](history/stage_7.md#指标表补建与远程验收) |
| 阶段 8 · 交付复核 | 要求只用已有产物核对交付材料，封存的 test 不重跑。 | TRAE 完成 G8 硬伤清理：拆分公开 dev 与私有 test、用 `git filter-repo` 重写历史、重推新仓并补 Release 资产；Codex 协助核对报告与公开材料，区分本地检查和公网复验。后续 G8 五项通过的结论来自交付归档。 | [交付记录](history/stage_8.md) · [最终评测](evaluations/final-report.md) |
| v2.1 · RAG | 在宿主机先跑独立探针，再跑 dev 140，并要求回查原先转对的 3 题。 | TRAE 处理 `clear_033` 限流中断与 `--resume` 补齐，修正报告重试口径；Codex 离线核对阈值 0.55 和两臂结果。EX 125/140 → 132/140，7 题错转对、0 题对转错。原 3 题仅 `ambiguous_006` 保留，另两题两臂均错。 | [知识库提交](https://github.com/Tomyang233/sqlmate/commit/1439940087c7e83cbcd1f659da741818813a8eee) · [配对验收](history/v2_1.md) |
| v2.2 · Planning | 追问探查工具为何没被调用，要求对照提示词、提交逻辑与逐题轨迹。 | TRAE 完成诊断复验、超时归因修正与日期规则收窄，并聚合 v6 逐题轨迹的工具调用次数；Codex 区分工具触发来源；WorkBuddy 完成语义口径校准与 v6 复验收口（`probe_constraints.py`、`diagnose_planning_constraints.py`、`qualify_planning_smoke.py`、`planning-retest-v6-plan.md` / `planning-retest-v6.json`，随收口提交 `6852861` 落盘并打包 v6 产物）。v6 的 149 次 `try_sql` 来自 `submit`，25 次 `sample_values` 来自服务端必做探查，模型主动调用为 0。总体 EX、总 token 和端到端墙钟 P95 未过门，Planning 默认关闭，v7 暂缓。 | [收口提交](https://github.com/Tomyang233/sqlmate/commit/68528618c0400dc6f9c9697e6e6663aafbd65dd7) · [轨迹复核](history/v2_2.md#v6-残差与工具必要性复核2026-12-28-收口) · [v6 评测产物](https://github.com/Tomyang233/sqlmate/releases/tag/artifacts-dev-v2.2-v6) |
| v2.3 · Memory | 指定在隔离 PostgreSQL 验证偏好删除、旧待确认项失效和重放。 | Codex 补测并记录 [SC-012](spotchecks/sc-012.md)、[SC-013](spotchecks/sc-013.md)。正式 10 对样例平均澄清轮次 0.9 → 0.7，两臂 EX 均为 10/10。误追问 2/3 → 0/3，仅覆盖 3 个无需追问的样例。替身运行单列。 | [实现提交](https://github.com/Tomyang233/sqlmate/commit/54183d45e12d03745b2ae746f154b3c98ad2bc36) · [回退验证](history/v2_3.md) · [正式配对报告](evaluations/memory-pair.md#正式-postgresql-结果) |
| v2.4 · 推理压测 | 要求分并发档报告，列明模型、量化、网络与网关限额差异。 | Codex 整理实验和复验材料。三档本地首 token 延迟 P95 均较低，并发 2 时网关端到端 P95 更低（1.400 秒，本地 1.918 秒）。网关并发 1 超时一次。另行补采的 GPU 1 三档峰值均为 9536 MiB。结论限于两套服务配置。 | [压测历史](history/v2_4.md) · [双端对照报告](../experiments/v2_vllm/v2-vllm-report.md) |
| 收尾与文档固化 · 证据边界 | 只写有依据的开发分工，去掉内部会话编号，保留可公开核验的链接。 | TRAE 完成工作流文档初版；Codex 按阶段回查本地会话，与提交、阶段历史和报告交叉核对。会话统计与公开验收结果分别标明来源。 | [归档与初版提交](#二阶段与工具分工) · [验收与产物入口](status.md#历史与协议入口) |
| 阶段 7.2 · 指标表验证与收尾归档 | 在真实部署卷补建两张指标表并验证写入权限，测试行清零；明确不长期公网部署。 | WorkBuddy 新增 `scripts/verify_web_metrics_tables.py`，两次运行 `ok: true`、幂等复验通过，提交 `7f36854` 并同步 `docs/status.md` 为 `248f8ac`；另核查 Release 资产与文档入口，提交 `1fba70e` 将协作工作流文档与 README 入口入库。 | [指标表验证脚本](https://github.com/Tomyang233/sqlmate/commit/7f36854f160771b4dbf000e860b15bf09b6cb99e) · [状态同步](https://github.com/Tomyang233/sqlmate/commit/248f8ac870481ddfe96f1c79eb18578ca0a3decb) · [工作流文档](https://github.com/Tomyang233/sqlmate/commit/1fba70ead4f2c551aae0ed95c5a10de7ba032df9) · [指标验收](history/stage_7.md#指标表补建与远程验收) |

跨任务的人工复核还包括按 D9 封存 test、使用真实 gold 核对[语义归因](evaluations/attribution.md)、按 [D14](decisions/d14.md) 甄别等价变异，以及确认[凭据与只读沙箱边界](../README.md#安全基线)，具体失效案例见第五节。

## 五、验证护栏：分层拦住 AI 产出的常见通病

AI 生成的代码与测试有几类通病：镜像实现而非 spec、只走 happy path、不碰边界值（`>=` 不试等值）、只断言「有东西返回」。行覆盖率 100% 也可能没测到真实语义。本项目用分层验证逐层兜住：

| 层级 | 命令 / 机制 | 拦住什么 |
|---|---|---|
| 单元测试 | `uv run pytest` | 行为回归、边界与异常分支 |
| 静态类型 | `uv run pyright`（strict） | 类型注解、行工厂等静态错误 |
| 冒烟评测 | `uv run python -m sqlmate.evaluation.cli` | 生成/评测改动后 EX 未退化 |
| 冻结配对与验收门 | dev 140 双臂配对、置信区间、九门门槛 | 把「感觉变好」变成可证伪的统计判断，避免靠抽样幻觉收口 |
| 变异测试 | `uv run testteeth`（仅裁决层改动后触发） | 用「注入假 bug 后测试是否失败」暴露真实测试缺口，`suggest` 的 brief 再喂给 coding agent 补测 |
| CI | [ci.yml](../.github/workflows/ci.yml)：`uv sync --frozen` + pytest + pyright + 前端 vitest/build | 提交与 PR 的自动回归，锁文件与依赖一致 |

这套护栏的意义在于：AI 可以快速产出，但**是否能合入由确定性验证决定**，而不是由 AI 自己的解释决定。

### 护栏的出处：6 个失效案例

下面 6 条都是真实发生过的失效，按「发生了什么 / 触发了哪条约束 / 为什么这条约束能挡住」记。约束是先有过这些事故才写成硬约束的，不是凭空设计的清单。

| 时间 | 当时发生了什么 | 触发的约束 | 为什么能挡住 |
|---|---|---|---|
| 2026-12-20 | 公开发布前发现 `data/eval/gold.json` 里混着 test 67 条，会随历史一起公开；TRAE 完成历史过滤与复核 | test 封存 + 公开历史不含 test 内容 | 不靠「我记得没提交」，用 `git filter-repo` 过滤 23 个提交后做全历史检索，test 题干 0/67 命中，再用镜像克隆复核 |
| 2026-12-05 | 自动归因把 3 条判为 `wrong_table`，人工复核发现模型没选错表 | 归因单主标签 + 人工复核 | 若按自动分布决策，阶段 3 会先做 Schema 检索；改判后转向业务口径，A2 最终未触发 |
| 2026-12-22 | 网关抖动让复验轮出现 12/140 `time_budget`、16 道语义回归，看起来像方案退化 | 九门里的「无外部故障污染 + 用量完整」 | 整轮判无效并保留为证据、只补跑故障题，避免把网关抖动写成方案退化 |
| 2026-12-29 | 收口后合入的代码被 CI 拦下，`pyright` strict 报 266 个错误；TRAE 在收口会话中完成修复 | CI 必过（pytest + pyright + 前端构建） | 类型错误在合并门变红，修复提交 `3e91d1b` 后才恢复绿灯，不靠人工 review 兜类型 |
| 未记录 | 配置单测继承本地 `SQLMATE_DSN`，默认值断言随机器而变，本地绿、换机不绿 | 单测不读 `.env`、只用默认值（[AGENTS.md](../AGENTS.md) 第 2 条） | 断言与环境解耦，结论不随谁在哪台机器上跑而变 |
| 2026-12-24 | 变异检查的 285 个变异体检出 283 个，剩 2 个存活，复核后均在冻结契约下等价 | [D14](decisions/d14.md)：只在裁决层改动后跑，不设 CI 硬门槛 | 人工甄别等价变异，既不为追分写冗余测试，也不让假阳性把门刷红 |

## 六、过程留痕：让协作可被核验

重要决策或阶段交接时，在对应阶段历史记录维护者的要求、AI 实际完成的工作、纠正过程和仍未验证的范围。附提交与报告链接，可确认的工具配置同步到第二节。未记录的字段留空，不公开私人对话、会话标识或凭据。

- **提交信息**：沿用 Conventional Commits + 中文主题/正文，说清改了什么、为什么；AI 参与范围与人工复核点按实际在 PR 描述中标注，不虚构 co-author 或工具署名。
- **实验产物**：每次评测落盘 `artifacts/runs/<run_id>/`（模型、seed、逐题 SQL、EX、耗时），报告可离线重建；公开产物以 Release 资产分发并附 sha256。
- **状态与决策**：进度、`[已验]` / `[妥协]` / `[假设]` 结论写进 `status.md`；选型与取舍写进 `decisions/dN.md`（元信息 → 背景 → 决策 → 后果），避免同一问题反复讨论。
- **补测闭环**：裁决层改动后保留变异检查分数与新增负向用例，作为「AI 产出被验证过」的直接证据。

## 七、可核验的交付事实

以下统计按对应验收时点记录。Git 提交数与第二节的会话数分别统计。

- 提交跨度：从 2026-12-05 至 [2026-12-29 的验收归档](https://github.com/Tomyang233/sqlmate/commit/21f9367244d16dd4c321b1dd2ad53129f1c67974)，主线第一父链共 42 条提交。
- 测试与类型：v2.2 收口提交的宿主机全量 pytest 为 1172 passed；阶段 7.2 为 pytest 1156 passed、28 skipped、1 条弃用告警，pyright strict 0 错误；集成测试在独立环境 29 passed、0 skipped。
- 变异检查：增量采样 50 个变异体得 70.0%（35 killed / 12 survived / 3 not covered / 1 timeout），据此补 15 个缺口用例后逐个复验 15/15 killed。
- 最终评测：冻结的 67 条 test 只运行一次并封存。v2 各项结论与限制见第四节。

## 八、核验口径与剩余边界

本地 Codex（42 个会话）、TRAE（48 个会话）与 WorkBuddy（15 个分组会话）记录已按[阶段分工](#二阶段与工具分工)和[协作案例](#四人工把关与协作案例)填写，并与对应提交、阶段历史和报告交叉核对。

剩余边界不在本文补写范围：会话元数据无法逐轮还原实际调用模型，故不据此计算模型占比或工具贡献比例；未统计独立网页对话与其他临时目录会话；公开链接可核验代码与产物，不能反推某次提交的具体编写者。
