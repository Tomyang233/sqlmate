# 选型原因（ADR）

记录已经做出的关键决策，避免后续反复讨论。

格式：**元信息 → 背景 → 决策 → 后果**。

- 日期：决策日期，不是最后修改日期
- 状态：`提议（proposed）` / `生效（accepted）` / `已被取代（superseded by Dx）` / `已废弃（deprecated）`
- 重审条件：出现可观测信号时重新评估；被取代时保留原文，不删除

> 编号说明：本文件的 `D1`～`D14` 是 ADR 序号，与 `docs/plan.md` 的阶段内编号
> `3.x` 不共用命名空间；任务步骤引用一律以 `plan.md` 的 `阶段 N.x` 为准。

---

## D1 主语言用 Python，不用 Java

- 日期：2026-12-04
- 状态：生效（accepted）
- 重审条件：目标岗位明确要求 Java 后端，或评测/检索链路出现 Python 无法解决的性能瓶颈
- 背景：项目核心是 LLM 编排、SQL 解析、结果集评测；作者可复用的 Agent 经验是
  Python 生态（安心保），目前没有 Java 微服务项目经验。
- 决策：Python 3.10 + FastAPI（后续），不引入 Spring Boot。
- 后果：`sqlglot`、`pandas`、`pytest`、各家 LLM SDK 可直接用；代价是 Web 工程化
  能力弱于 Java，但本项目并发要求低。

## D2 包管理用 uv 工程模式

- 日期：2026-12-04
- 状态：生效（accepted）
- 重审条件：需要发布为可安装包、切换构建后端，或 CI 环境无法使用 uv
- 背景：需要可复现的环境与锁文件，避免 conda 与系统 Python 混用。
- 决策：`pyproject.toml` + `uv.lock` + `.python-version`，不使用 requirements.txt。
- 后果：`uv sync` 可复现；pytest 需配置 `pythonpath = ["."]` 才能在
  `package=false` 下找到包。

## D3 数据库用 PostgreSQL + pgvector，不用现有 MySQL

- 日期：2026-12-04
- 状态：生效（accepted）
- 重审条件：必须与现有 MySQL 共享数据，或 pgvector 检索效果/性能不达标
- 背景：后续 schema 检索需要向量能力；已有 MySQL 属于其他课程环境。
- 决策：独立容器 `sqlmate-pg`，镜像 `pgvector/pgvector:pg16`，端口 5432。
- 后果：OLIST 数据与其他项目隔离；M1 可直接建向量索引。

## D4 Schema 忠实源数据

- 日期：2026-12-04
- 状态：生效（accepted）
- 重审条件：上游数据更新并重新导入，或需要对外提供经过清洗的语义层
- 背景：源数据存在 `review_id` 重复、品类翻译缺失、字段拼写错误。
- 决策：
  - `order_reviews` 主键用 `(review_id, order_id)`
  - 品类外键不建，用 LEFT JOIN
  - 保留 `lenght` 拼写，在 schema 描述中注明
- 后果：导入可成功、评测标准稳定；代价是 schema 不如“修正版”整洁。

## D5 模型接入与 thinking 传参

- 日期：2026-12-04
- 状态：生效（accepted）
- 重审条件：学校网关停用、协议变更，或连续一周不可用；百炼额度到期不触发重审（非主路径）
- 背景：学校网关长期可用；百炼免费额度 60 天到期；实测只有
  `extra_body.chat_template_kwargs` 能稳定开关 Qwen 系思考模式。
- 决策：学校网关为主，百炼只做临时备用；`LLM_THINKING_STYLE=chat_template`；
  评测时 `enable_thinking=False`。
- 后果：最终 test 不依赖短期额度；跨平台切换需手动改配置并记录。

## D6 模型角色划分

- 日期：2026-12-04
- 状态：生效（accepted）
- 重审条件：30/200 条评测显示 Qwen3-32B 在 EX 差距 <2pt 时成本显著更低，
  或平台模型下线/涨价
- 背景：平台提供 DeepSeek-V4-Flash、Qwen3-32B、Qwen3-8B、Qwen3-Embedding-8B。
- 决策：
  - SQL 生成：`DeepSeek-V4-Flash-0731-W8A8`
  - 廉价节点：`Qwen3-8B`
  - Embedding：`Qwen3-Embedding-8B`，4096 维
  - Rerank：不启用（9 表规模收益低）
- 后果：输出成本约为 Qwen3-32B 的 4 倍，自修复重试时需控制次数；
  embedding 换模型必须重建索引。

## D7 配置用 `.env` 并加文件锁

- 日期：2026-12-04
- 状态：生效（accepted）
- 重审条件：需要接入 CI/CD 或多环境自动注入，文件锁阻碍自动化
- 背景：需要本地统一加载，同时防止误改和误提交。
- 决策：`.env` + `.env.example`，`.env` 设 `400 + chattr +i`；测试只读环境变量。
- 后果：IDE/终端/uv 行为一致；修改前必须解锁，稍微麻烦但安全。

## D8 文档分层：AGENTS.md + docs

- 日期：2026-12-04
- 状态：生效（accepted）
- 重审条件：`AGENTS.md` 超过 150 行，或同一规则需要在多个文档重复维护
- 背景：项目规则、架构说明、进度快照混在一起会迅速过期；
  Agent 每次任务需要稳定入口。
- 决策：
  - 根目录 `AGENTS.md` 只放稳定、可操作的规则与命令（会被自动发现）
  - `docs/` 放架构、数据、评测、选型等长期知识
  - `docs/status.md` 放易变进度与下一步
  - 数据和产物放 `data/`、`artifacts/`
- 后果：规则不会因进度更新而失真；新 Agent 先读 `AGENTS.md`，再按链接查细节；
  代价是需要维护文档间的链接一致性。

## D9 评测先行、test 封存

- 日期：2026-12-04
- 状态：生效（accepted）
- 重审条件：评测集出现天花板效应，无法区分模型差异；或 dev 集不足以支撑迭代
- 背景：没有评测器就调 prompt 无法归因；test 泄漏会让数字失真。
- 决策：先完成沙箱和 EX 比较器，再生成/评测；test 集只跑一次，few-shot 只取 dev。
- 后果：前期投入大，但后续每个改动都有可量化基线。

## D10 语义错误归因用确定性规则，单主标签

- 日期：2026-12-05
- 状态：生效（accepted）
- 重审条件：`unknown_semantic` 占比长期超过 20%，或需要多标签统计与更细粒度归因
- 背景：阶段 1 需要先看到错误分布，再决定阶段 3 优先做 schema 检索还是业务口径层；
  归因若依赖 LLM 裁判，会出现结果不可复现、无法单测、每次评测额外消耗 token 的问题。
- 决策：
  - 用 `sqlglot` 提取 SQL 结构特征，按固定优先级规则给出标签；
  - 每题只记一个主标签，其余差异放入 `evidence`，保证分布可求和；
  - 无法可靠判断时记 `unknown_semantic`，不用 LLM 兜底；
  - 标签枚举与优先级以 `sqlmate/evaluation/attribution.py` 为唯一来源。
- 后果：归因完全可复现、可单测；代价是复杂样本会被归到表面标签或 `unknown_semantic`，
  需要人工走查校准规则，而不是靠模型“猜得更准”。

## D11 推荐/热销类问题用 `scope=global`，不绑定用户身份

- 日期：2026-12-08
- 状态：生效（accepted）
- 重审条件：推荐功能需要按用户历史做个性化召回/排序，或 `scope` 语义扩展为“角色 + 数据范围”
- 背景：Ambiguous 的 `sales_volume` 槽位会出“销量最好”这类题，用户也会为挑选商品而提问。
  此前文档把 `scope=customer` 称作“用户视角”，容易把“用户口吻”误当成“必须限定本人数据”。
- 决策：
  - `scope` 描述数据范围，不描述提问者身份；
  - 推荐/热销类问题查询全平台，用 `scope=global`，不设置 `customer_unique_id`；
  - 只有答案必须限定当前登录用户本人数据时才用 `scope=customer`，且 gold 与全部候选
    SQL 都必须包含身份谓词；
  - 禁止 `scope=global` 携带一个不起作用的 `customer_unique_id`，校验会直接报错；
  - 60 条 `scope=customer` 配额不包含推荐类 global 问题，后者走 Clear / Ambiguous 的
    global 配额。
- 后果：用户仍可提出推荐类问题，但不会被强行加上本人过滤；若要做个性化推荐，
  需另立 `scope=customer` 且同时聚合全平台销量的 hard 题，或放到后续 demo；
  商品召回/排序不进入 200 条 Text-to-SQL EX 评测集。

## D12 M0 基线冻结为零技巧单轮配置

- 日期：2026-12-08
- 状态：生效（accepted）
- 重审条件：需要引入外部零样本基线做横向对比，或阶段 3 的 ablation 需要额外一组
  few-shot 对照来区分“检索增益”与“示例增益”
- 背景：阶段 1 的 30 条诊断冒烟只用于验证诊断链路（落盘、归因、错误分布），
  不能当基线——样本量小，且其失败分布已被用于决定阶段 3 优先级。
  阶段 2 需要一份不含任何优化手段的参照：M1 口径与检索、M2 澄清、M3 自修复的增益
  都以它为分母，一旦基线混入 few-shot、口径提示或检索，后续“提升”就无法归因。
- 决策：
  - M0 只跑 dev 140，配置冻结为全量 9 表 schema、现有 `SYSTEM_PROMPT`、
    temperature=0、seed=42、thinking 关闭、单轮生成；不检索、不接 few-shot、
    不注入业务口径、不澄清、不自修复；Clear / Ambiguous / Edge 共用同一 prompt。
  - Ambiguous 严格按 `gold_sql` 判 EX，命中另一条合法候选只记为 `ambiguous_intent`
    观测项，不计为正确；任选候选计分从 M2 开始。
  - prompt / schema / manifest / gold 的冻结哈希记录在 `run.json`，
    任一变化即视为基线漂移，必须另起运行并改阶段标签，不得覆盖已登记产物。
  - 统计口径调整可基于 `items.jsonl` 重算；涉及 prompt / schema / 数据的改动必须重跑。
- 后果：M0 的 EX 会低估歧义处理能力，汇报必须按 Clear / Ambiguous / Edge 分层，
  不能只报总分；M0 产物成为阶段 3 的 base 组，任何“提升”都要与它同数据集、同模型、
  同 seed 比较。完整协议见 `docs/evaluation.md`「阶段 2 · M0 基线协议」。

## D13 M1 优先业务口径，检索与 few-shot 只做独立增量实验

- 日期：2026-12-09
- 状态：生效（accepted）
- 重审条件：A1 后仍有经人工复核、集中出现且可由检索解决的选表 / 选列 / join 路径错误，
  或全量 schema 的 token / 延迟成为明确瓶颈；需要 few-shot 时另开单变量对照。
- 背景：M0 dev 140 的 EX 为 107/140，口径类失败占语义失败 20/30，而 `wrong_table`
  仅 1 条。若把业务口径、Schema 检索和 few-shot 同时加入，将无法判断收益来自哪项改动；
  当前错误分布也不支持为凑三组实验而优先做检索。
- 决策：
  - A0 复用已冻结的 M0，A1 只增加统一业务口径，是必做主路径；A2 在 A1 上只增加
    Schema 检索，满足重审条件后才启动；A3 few-shot 为可选独立实验。
  - M1 保持模型、seed、温度、thinking、dev 140、单轮、身份注入和 M0 计分规则不变；
    不澄清、不自修复，A0～A2 均不使用 few-shot。
  - 业务口径只从 dev 的 `semantics` 与 M0 失败分析提炼跨题通用规则，不按类别或样本
    定制，不注入逐题 SQL / 答案；记录 `business_semantics_hash`。
  - few-shot 若启用，只能来自 dev，逐题排除当前样本并记录示例 ID。
  - G3 以 dev EX 净提升、目标失败减少、逐题退化可解释为验收口径；报告成对 bootstrap
    95% 置信区间，但不把“区间必须排除 0”设为额外硬门槛。
- 后果：A0 → A1 可清晰归因业务口径收益；检索未触发时，A0 / A1 两组即可收尾，不声称
  完成三组实验。A2 只代表检索在口径层上的增量收益，不能解释为独立检索收益；所有正式组
  继续封存 test。完整协议见 `docs/evaluation.md`「阶段 3 · M1 实验协议」。

## D14 用 testteeth 做变异测试，仅在裁决层改动后触发

- 日期：2026-12-09
- 状态：生效（accepted）
- 重审条件：testteeth 停止维护，或出现更贴合 Python AST 变异的替代品，
  或全量变异耗时成为日常瓶颈
- 背景：阶段 1 收尾后裁决层（`compare` / `attribution` / `runner.summarize` /
  数据集闸门）趋于稳定，需要防止后续改动退化。AI 生成的测试常见四类通病：
  镜像实现而非 spec（实现和期望一起错）、只走 happy path、不碰边界值
  （`>=` 不试等值）、只断言"有东西返回"。行覆盖率 100% 也可能没测到真实语义。
  testteeth（PyPI，2026-10 发布，MIT）在源码注入小 bug（变异体）并重跑测试，
  存活变异体就是可证明的测试缺口；纯 Python、无 LLM 调用、可复现。
  阶段 1 不启用的原因：gold 集与测试语义尚在定义中，变异信号会与"spec 未定稿"
  混淆；集成测试依赖 DB + LLM，非确定性让分数无意义。
- 决策：
  - 仅在裁决层或核心业务逻辑改动后跑，不对数据集构建阶段、不对格式化/报告
    代码全量跑；
  - 只跑 `tests/unit`，用 `--pytest-args` 精确限定，排除需要 DB/LLM 的集成测试；
  - 日常用 `--base <ref>` 只变异改动函数，或 `--max-mutants N` 采样控制耗时；
  - 存活变异体先人工判断是否**等价变异**（改了但行为不变，如格式化串、无依赖
    的魔法数字），等价的不补测试，避免分数被假阳性拉低；
  - `testteeth suggest` 输出的 brief 可直接喂给 coding agent 补测，循环到分数
    稳定；
  - 不设全量 CI 硬门槛（避免等价变异导致误红），裁决层改动时人工 review 分数
    与新增分支的负向用例。
- 后果：裁决层退化能被及时发现；代价是每次改动多花 1–5 分钟跑变异，且需人工
  甄别等价变异。完整命令与陷阱见下方「testteeth 使用速查」。

### testteeth 使用速查（自包含，供训练数据未覆盖此工具的模型会话直接使用）

> testteeth 发布于 2026-10，多数模型的训练数据不包含它。本速查覆盖日常所需，
> 无需联网即可使用；最新算子/参数以 `uv run testteeth --help` 为准。

**是什么**：变异测试工具。改你的源码（注入假 bug），看测试能否抓住；抓不住的
叫 survived，是真实测试缺口。不调 LLM，纯本地、确定性。

**安装**：已在 `pyproject.toml` 的 `[dependency-groups] dev` 中（`testteeth>=0.2.0`），
`uv sync` 后即用；入口 `uv run testteeth`。也可 `pip install "testteeth[mcp]"`
启用 MCP server（本项目暂未接入 MCP，见下）。

**三个子命令**：

| 命令 | 作用 |
| --- | --- |
| `testteeth run [paths...]` | 变异 + 打分，输出每函数分数与存活变异体 |
| `testteeth suggest [paths...]` | 把每个存活变异体转成 agent 可读的补测 brief（markdown/json） |
| `testteeth mcp` | 启动 MCP server（stdio），暴露 `grade_tests` / `list_surviving_mutants` / `suggest_missing_tests`；本项目暂未配置 |

**Python 变异算子（8 个，`--operators` 可子集）**：

| 算子 | 改什么 | 典型 bug 类 |
| --- | --- | --- |
| `comparison` | `==`↔`!=`、`>`↔`<=`、`in`↔`not in` | 边界值（`>=` 不试等值） |
| `boolean` | 条件整体取反 `not x`↔`x` | 逻辑反了 |
| `arithmetic` | `+`↔`-`、`*`↔`/`、`//`↔`%` | 公式错 |
| `constant` | `16`→`17`、`0`→`1`、`False`→`True` | off-by-one / 标志位 |
| `return-value` | 返回值硬改 `return True`→`return None` | 返回语义没断言 |
| `remove-raise` | 删掉 `raise ValueError(...)` | 错误分支没测 |
| `swallow-exception` | `except E:` 体改成 `pass` | 异常处理没断言 |
| `remove-call` | 删掉调用语句 `lines.append(x)`→`pass` | 副作用/重试/去重没测 |

**本项目常用命令**：

```bash
# 1. 裁决层改动后：只变异单个文件，跑对应单测（AGENTS.md 规定动作）
uv run testteeth run sqlmate/evaluation/compare.py \
  --pytest-args "tests/unit/test_evaluation_compare.py" --workers 4

# 2. 快速预览：全 sqlmate 源码采样 30 个变异体，只跑 unit
uv run testteeth run sqlmate/ --pytest-args "tests/unit" --max-mutants 30

# 3. 只测本轮改动的函数（diff-aware，最快）
uv run testteeth run sqlmate/ --base HEAD~1 --pytest-args "tests/unit"

# 4. 给存活变异体生成补测 brief
uv run testteeth suggest sqlmate/ --pytest-args "tests/unit" --format markdown --limit 10

# 5. 写 JSON 报告（供后续解析/CI）
uv run testteeth run sqlmate/ --pytest-args "tests/unit" --json artifacts/testteeth.json
```

**工作流**：

```
改代码 → uv run pytest（基线必须绿，红则变异无意义）
  ↓
testteeth run（限定到改动文件/函数 + tests/unit）
  ↓
看输出：
  - killed 多、survived 少 → 测试充分
  - 有 survived → 先判等价变异：
      · 格式化/字符串/无依赖魔法数字 → 等价，跳过，记录原因
      · 真漏洞 → testteeth suggest 拿 brief → 补负向用例 → 再跑
  - 有 failure-path gaps → 异常/超时/外部调用分支没测，按需补 mock
  ↓
分数稳定 + 无真漏洞 survived → 提交
```

**结果解读**：

- `killed`：变异后测试挂了 ✓
- `survived`：变异后测试仍绿 —— 要么测试没覆盖这个行为（真缺口），要么是等价变异
- `not covered`：这行没有任何测试执行到（行覆盖率盲区），直接标缺口
- `timeout`：变异导致死循环，算 killed
- `Failure-path gaps`（启发式，不计入分数但单列）：`try/except`、`raise`、
  超时、外部调用（DB/HTTP/文件）的错误分支没有任何测试走到 —— 本项目
  `sandbox.py`、`settings.py`、`llm.py` 这类多，因为异常分支需要 mock

**项目特定陷阱**：

1. **不要跑 `tests/integration/`**：依赖 PostgreSQL + LLM API，模型输出非确定，
   同一个变异体这次过下次挂，分数无意义。一律 `--pytest-args tests/unit`。
2. **格式化/报告代码等价变异多**：如 `runner._write_failures` 里删掉
   `lines.append("```sql")` 不影响正确性，是假阳性，别为它补测试。
3. **全量变异慢**：`sqlmate/` 约 939 个变异体，全量跑 5–10 分钟。日常用
   `--max-mutants 50` 或 `--base <ref>` 限定 diff 范围。
4. **红基线直接退出（exit 3）**：pytest 没通过时 testteeth 不会给分数，先修绿。
5. **`--fail-under` 慎用**：等价变异会拉低分数导致误红，本项目不设全量硬门槛，
   裁决层改动时人工 review。

**退出码**：`0` 正常；`1` 分数低于 `--fail-under`；`2` 配置错误（含未知 `--lang`）；
`3` 基线红、路径缺失、git ref 未知、原生引擎缺失/崩溃。

**可选：写入 pyproject.toml 的默认值**（未配置时不影响，按需加）：

```toml
[tool.testteeth]
paths = ["sqlmate"]
test_args = ["tests/unit"]
max_mutants = 50
```

## D15 相对时间默认锚定数据最晚事件并包含锚点（v2）

- 日期：2026-12-09
- 状态：生效（accepted，待 A1.1 结果复核）
- 重审条件：A1.1 的 dev EX 低于 A1，或出现无法解释的系统性退化；或后续业务确认
  “最近 / 最新”应按其他锚点解释
- 背景：A1（v1）在 `edge_023` 上把“绝对时间区间右端点不包含”的规则外推到
  “以数据最晚下单时间为锚点、此前 30 天”的相对窗口，生成了 `< max`，排除了最新
  订单，结果为 7 而非 gold 的 8。该问题不是表选择或连接错误，而是规则适用范围错误；
  若留给 M2，M2 会把“最近 / 最新是否包含最新一笔”当成澄清槽位，但项目实际需要的是
  统一默认：最近一单必须包含 2 分钟前刚下的那一单，静态数据集中的“最近”以数据内
  最晚事件为锚点。
- 决策：
  - 将“相对时间且题目未给出明确截止时点时，默认以数据中最晚的对应事件为锚点，并包含
    锚点事件”写入业务口径 v2；题目给出“截至 X 零点”等截止时点时以题目为准；绝对区间
    仍保留 `>= start AND < end`；只有题目明确要求排除锚点时才使用开区间上界。
  - 冻结 v2 新哈希并运行 A1.1（dev 140，`stage=m1`，仅业务口径一个变量），以 A1
    为主对照、A0 为参照；A1.1 EX 不得低于 A1，`edge_023` 必须修复，新增退化逐条解释，
    否则回退 v1 并保留 A1.1 作为负结果。
  - A1.1 通过后，M2 以 A1.1 为基线；“最近 / 最新是否包含锚点”不再作为 M2 澄清槽位，
    窗口起点（自然月 vs 滚动 30 天）等其他歧义仍归 M2。
  - A0 / A1（v1）/ A1.1（v2）产物全部保留，不覆盖；通过 `business_semantics_version`
    与 `business_semantics_hash` 区分。
- 后果：M1 在进入 M2 前固定一个跨题一致的相对时间默认，避免 M2 重新解释“最近一单”；
  代价是新增一次 A1.1 运行和一份配对报告，且 v2 仍可能带来新的边界退化，需要按
  配对结果复核。
