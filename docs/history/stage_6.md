# 阶段 6 · M4 可视化 + 解释（lite）

[返回当前状态](../status.md) · [阶段计划](../plan.md) · [能力证据页设计 D17](../decisions/d17.md)

阶段 6 已完成（2026-12-14），6.0 会话页、6.1 解释与溯源、6.2 能力证据页均已落地，
验收门 G6 通过：浏览器可完成「问 → 流式 → SQL → 表 → 图」，证据页可只读追溯
澄清、自修复与实验对比。test 继续封存；跨请求会话恢复与图编排留到阶段 7（[D16](../decisions/d16.md)）。

本页为**补录**（2026-12-16）：阶段收尾时结论散记在 [当前状态](../status.md) 与 D16/D17，
未单独归档。以下内容按状态页、`docs/architecture.md`、D16/D17、提交记录与现有代码回填；
除「验收与验证记录」中注明当次结果的条目外，未重新运行模型、数据库或浏览器。

## 6.0 会话 UI 与图表

**后端 `sqlmate/web/`**（提交 `05c8c7b`，2026-12-14）：
- `app.py` 是在线会话入口，只暴露 API：`GET /`、`/api/health`、`/api/evidence/runs`、
  `/api/evidence`，`POST /api/ask`、`/api/answer`。复用评测同一套运行内核
  `run_clarification`，自身只做 SSE 转码、按 `ClarifyResult.to_dict` 下发轮次结果、
  把最终结果集转图表，不接 runner、不恢复已废弃的 pipeline。
- SSE 事件统一以 `session_id` 为首字段：`session` / `phase` / `turn` / `result` /
  `explain` / `chart` / `clarification` / `done` / `error`；15s 心跳注释帧保活，
  Decimal / datetime 在 `stream.py` 转 JSON 可序列化值。
- `session.py` 是进程内会话表：TTL 2 小时、最多 100 个会话、每个会话保留 10 轮历史，
  同一把锁内读写；待答澄清缓存 `detection`，供第二轮请求复用同一检测结论。
- 澄清跨请求续跑：首问 `/api/ask` 的回调始终弃权（不在同一请求内作答）；
  页面选择后由 `/api/answer` 携带 `session_id` / `slot` / `option_id` 进入第二轮，
  槽位或选项不匹配即返回结构化错误。硬边界[已验]：状态不落盘，刷新、重启或多 worker
  后不可恢复，跨请求持久化归阶段 7。
- `charts.py` 固定柱 / 折 / 饼 / 表 4 类图，规则优先：时间列且 ≥2 点走折线；
  单个类别且数值列唯一、去重值 2–6 走饼图，否则走柱图；两个类别 + 单数值列
  且 ≤30 行走分组柱图；其余回到表格。只有「纯数值宽表」才在 ≤50 行内问一次模型
  在柱 / 折 / 表间选择，模型不可用或输出非法即保持表格，避免选图成为不可复现来源。
  [已验] 选图决策可用 `reason` 追溯（如 `temporal_series`、`llm_fallback`、`unresolved_shape`）。
- `settings.py` / `.env.example` 增加 Web 相关配置（沙箱行数上限、超时等）；
  本阶段尚未做限流、预算、CORS 白名单与请求体限制，那些归阶段 7.0。

**前端 `../sqlmate_frontend`**（提交 `c4a8311`，2026-12-14）：
- React 18 + TS 5.6 + Vite 5 + ECharts 5，独立仓库；开发期由 Vite 代理 `/api` 到后端，
  构建后由 `VITE_API_BASE_URL` 指向部署地址。后端不内置静态页。
- 组件按职责拆为 `AssistantMessage`（阶段进度与消息编排）、`ChartView`（ECharts 渲染与
  自适应 resize）、`ClarifyCard`（固定选项按钮，选中后锁定）、`ResultTable`（前 50 行预览、
  行数 / 耗时 / 截断提示）、`Explanation`（结论与表列溯源）；`session_id` 存
  `localStorage`，刷新页面仍可复用同一会话 id（服务端仍有 TTL 与重启边界）。
- 页面用 hash 在 `#/chat` 与 `#/evidence` 之间切换，不引入路由库；`/api/meta`
  的演示裁剪横幅属阶段 7.1，不在本阶段范围。
- [已验] 浏览器闭环当次实测通过：提问后阶段事件流式出现，随后依次展示 SQL 结果表、
  图表与一句话结论；澄清样本可点选选项并续跑。前端 `tsc --noEmit && vite build` 通过。

## 6.1 解释与溯源

`explain.py` 的两部分都不调用模型，保证可复现、可核对[已验]：

- **一句话结论**：只读最终结果集的列名与行值，按固定模板压到 ≤2 句。
  单行输出前 4 个「列 = 值」；多行取首个数值列，输出最高 / 最低对应的类别；
  无匹配行、无数值列、执行失败各有固定文案；结果被截断时追加一句
  「结论仅基于已返回部分」。不读用户问题、gold 或评测标注。
- **表列溯源**：用 sqlglot 解析**实际执行过的 SQL**，排除 CTE 名，按别名映射回表名，
  与 `execution/schema.TABLES` 白名单对齐；schema 中不存在的表或列单独收进 `unknown`，
  前端据此提示「模型写出了不存在的表 / 列」；解析失败返回 `parse_ok=false`，
  不臆造表列。

[妥协] 结论措辞偏机械（模板拼接、不做自由改写），换来零幻觉与可复现；
这是当时明确的取舍，已登记为已知问题，不在阶段 6 内继续优化。

## 6.2 能力证据页

`evidence.py` 只读 `artifacts/runs/`，不调模型、不重跑沙箱、不读 test 样本[已验]：

- **可展示 run 的闸门**：目录名需匹配 `RUN_ID_PATTERN`；`run.json` 与 `summary.json`
  齐全、状态为已完成、split 为 dev 且样本数为 140、`items.jsonl` 存在；否则不进入列表。
  默认选最新 dev140 run，可切换基线；路径与 run_id 均做越界 / 注入校验。
- **首屏边界声明**：吸顶、不可折叠的 slim Banner，一句摘要覆盖「test 封存 / 仅 dev 140」
  「A2 未触发、A3 未启用」「歧义仅 v1 六槽位」「EX = 结果集一致 ≠ 业务正确」
  「只读 artifacts/runs/」；run_id / 模型 / seed / 温度 / 数据集 hash 放在单行横向滚动的
  meta chip 中；5 条完整声明固定在页底，始终可见（[D17](../decisions/d17.md)）。
- **默认 3 块**：我理解的问题（类别、难度、scope、表、算子、口径）、需要你确认
  （仅歧义样本：追问槽位、gold 槽位、模拟用户 outcome 与固定选项）、答案
  （行数 / 是否截断 / 耗时 / EX / 错误码 / 折叠 SQL）。**4 个折叠组**默认收起：
  A 为什么追问（检测版本、候选 SQL、分歧选项对）、B SQL 来源（prompt / schema / 业务口径 hash）、
  C 执行与修复（attempts、错误码转移、停止原因、token 与延迟）、D 判定依据（归因、gold 与结果哈希）。
- **指标口径**：指标卡都带 run_id 与样本量；误追问率固定附样本条件、判定规则与检测空间，
  0/N 时补 rule-of-three 上界（`3/N`）；修复率分母为首轮执行失败数，n<10 标
  `insufficient_sample` 且零分母比率输出 `null`。
- **配对比较**：先校验数据集 hash、模型、seed、温度、数据库快照与代码 hash（prompt /
  schema）一致，stage 允许不同（stage 即实验变量）；只报逐题翻转与净变化，
  `llm_error` 单列，bootstrap 固定 1000 次 / seed 42；不可配对时只返回原因，不静默出数。
- **演示样本**：固定 3 条 dev 样本（普通清晰 / 歧义追问 / 触发修复各一），
  不展示 test、`candidate_sqls` 或结果行；测评产物不落盘结果行，答案块只保留行数与哈希。
- 前端 `EvidencePage` 按可比配置优先选同数据集 / 模型 / seed / 温度的 m2 run 作基线；
  run 与 baseline 仅通过下拉切换，页面没有任何写操作。

## 决策与边界

- [D16](../decisions/d16.md)：阶段 6 只预留会话契约——`session_id` 贯穿请求与 SSE，
  轮次结果沿用 `ClarifyResult.to_dict`，不引入图编排；LangGraph / checkpointer /
  `interrupt()` 归阶段 7 服务层，评测 `runner` 永不经过 graph。
- [D17](../decisions/d17.md)：能力证据页用吸顶 slim Banner 承载边界声明，完整声明固定页底，
  交互保持纯只读；Banner 若改成可关闭 / 可折叠 / 一次性 toast 即违反 G6，须新开 ADR。
- 架构同步：`docs/architecture.md` 增加 `sqlmate/web/` 包与前端边界说明；
  `docs/architecture/contracts.md`、`docs/architecture/agent-flow.md` 补充在线入口
  不接 runner、不做跨请求恢复的边界。

## 验收与验证记录

- G6[已验]：会话页完成「问 → 流式 → SQL → 表 → 图」；结论限 1–2 句且图型正确；
  证据页首屏有吸顶、不可折叠边界声明，指标可追 run_id 与样本量，内部 trace 默认折叠，
  演示只用 dev 样本。
- 代码质量[已验]：阶段 6 收尾时 `uv run pytest` 689 条通过、`uv run pyright` 0 errors；
  前端 `tsc --noEmit` 与 `vite build` 通过；浏览器实测会话页与证据页正常，
  证据页 Banner 高度调整后复测符合预期。
- 本阶段**没有新增评测 run**：`artifacts/runs/` 无 `m4` 目录。证据页消费既有
  m1 / m2 / m3 的 dev140 落盘产物；当时最新 dev140 为
  `20261213T210107_m2m3_dev140_deepseek-v4-flash-0731-w8a8_6873fa`（90.71%），
  对照基线为 `20261213T203836_m2_dev140_...`（91.43%）。
- 文档与提交：`05c8c7b`（后端 web 包与单测）、`c4a8311`（前端会话页与证据页）、
  `242e32e`（阶段 6 文档、D16/D17、架构拆分与阶段 0–5 历史归档）。

## 归档时的问题与验证限制

1. 结论按结果集模板生成，不做自由改写；措辞偏机械是已知取舍，换来可复现与零幻觉。
2. 评测产物不落盘结果行：证据页「答案」块只展示行数 / 是否截断 / 耗时与折叠 SQL，
   D 组只比较行数与结果哈希，列 / 行级差异不可还原；不回改历史 run。
3. 证据页配对允许 stage 不同（如 M2 → M2+M3），但数据集 hash、模型、seed、温度、
   数据库快照与代码 hash 必须一致，否则只报不可配对原因。
4. 会话状态仅在进程内存；刷新页面可复用同 id 但服务重启 / 多 worker 后失效。
   澄清续跑复用首次检测结论，却仍会重跑基线生成（多一次模型调用），阶段 7 接入
   checkpointer 后由 `interrupt()` / `Command(resume=...)` 消除。
5. 6.0 未做限流、每日 token 预算、请求体上限与 CORS 精确白名单，公网暴露前必须
   由阶段 7.0 补齐；证据页虽只读，也需随 7.0 一并纳入入口防护。
6. 前端开发与构建需要 Node 20+，本机默认 Node 为 12，需先用 nvm 切换；
   启动命令见 [AGENTS.md](../../AGENTS.md)。
7. 本页为事后补录，除「验收与验证记录」中标注当次结果外，未重新执行测试、
   评测或浏览器验证；各数字对应各自检查时点。

## 原阶段清单与验收门（补录）

清单与 G6 原文来自 `plan.md` 阶段 6 段与同期状态页；执行结果见上。

#### 6.0 图表与会话 UI

- 固定柱 / 折 / 饼 / 表 4 类图，ECharts + React / TS + SSE
- 后端只暴露 `/api/*`，`session_id` 贯穿前端、事件与后端调用；会话状态暂存进程内存
- 图编排归阶段 7，不引入 LangGraph，不改动评测链路

#### 6.1 解释与溯源

- 结论只读结果集并按固定模板生成，不调用模型
- 解析实际执行 SQL 并对齐 schema，展示所用表 / 列且标出异常引用

#### 6.2 能力证据页

- 默认展示问题理解、澄清确认与答案，检测 / 生成 / 修复 / 判定细节归入 4 个折叠组
- 指标附 run_id、样本量与判定口径；配对比较校验配置并固定 bootstrap、`llm_error`
  与小样本规则
- 页面不调模型、不重跑沙箱，不展示 test 或 `candidate_sqls`

**验收门 G6**
- 浏览器完成「问 → 流式 → SQL → 表 → 图」，断网或执行失败有明确提示，不静默空白
- 结论限 1–2 句且与结果集一致，图型与数据形状匹配
- 证据页首屏有吸顶、不可折叠的边界声明；指标可追溯 run_id 与样本量；
  内部 trace 默认折叠；演示样本只用 dev

**易错点**
- 让模型自由改写结论 → 幻觉与不可复现，违背 6.1 的确定性目标
- 证据页现场重算指标或重跑沙箱 → 数字漂移、变慢且无法复核
- 把 test 样本或 `candidate_sqls` 放进演示 → 破坏封存与防泄漏红线
- Banner 改成可关闭 / 可折叠 / toast → 直接违反 G6 与 D17
- 会话状态当持久化用 → 刷新、重启、多 worker 下悄悄丢上下文
