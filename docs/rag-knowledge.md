# Olist RAG 知识条目与冻结记录

[返回 v2.1](v2-plan.md#v21--rag业务知识库)

## 条目规范

- 快照为 UTF-8 JSON，根字段为 `schema_version`、`snapshot_version` 和 `entries`。
- 每条包含稳定 `id`、正整数 `version`、`type`、适用条件 `applies_when`、独立可检索的规则 `body` 和来源 `source`。
- 类型为 `metric`（指标）、`relation`（关系）或 `pitfall`（易错点）。指标正文说明粒度与聚合，时间和过滤由适用条件或问题明确给定。关系说明连接键、基数及粒度风险。易错点说明触发场景、影响和处理方式。
- 来源记录仓库相对 `path`、章节或代码中的语义区 `section`、可在来源中唯一匹配的原文 `anchor` 和完整 Git `commit`。以 `git show <commit>:<path>` 定位原文。
- 条目含义保持稳定时沿用 ID。正文、适用条件或来源变更时递增条目版本。每个快照同一 ID 只选一个版本，冻结后通过新文件发布变更，同时登记新 SHA-256。

## 来源审核清单

来源提交统一为 `357916738957bf9f7f1409352ebb5414284c3b1f`（`v1.0-final`）。

| 允许来源 | 审核范围 | 用途 |
|---|---|---|
| [数据说明](data.md) | 表与行数、数据质量问题与处理、关联关系 | 实体键、连接基数和数据质量规则 |
| [schema 描述](../sqlmate/execution/schema.py) | 渲染后的金额字段提示与对应列说明 | 区分商品金额、运费与支付金额 |

入库条目仅从上表的结构和字段说明整理。审核逐条核对适用条件、正文和原文锚点。评测样本、gold SQL、运行产物、逐题错例与由其改写的规则均不作为来源。

## 冻结记录

- 快照 `2026-12-20.1`，共 11 条，指标 4、关系 4、易错点 3。
- 文件 [olist-2026-12-20.1.json](../data/knowledge/olist-2026-12-20.1.json)。
- SHA-256 `0a62a58925ada36e419b02b9ca765c6ef9a738214b48118c4ec86f959472fa4f`，可用 `sha256sum data/knowledge/olist-2026-12-20.1.json` 核验。

## 索引构建、切换与回滚

- 新数据卷自动执行 `db/init/08_knowledge_index.sql`。已有空库或既有数据卷可单独执行下面的 `migrate`，无需重建业务数据卷。
- 通过进程环境注入 `SQLMATE_KNOWLEDGE_DSN`、`EMBEDDING_MODEL`、`EMBEDDING_BASE_URL`、`EMBEDDING_API_KEY`。迁移连接需有创建扩展和 schema 的权限，构建连接需能写入 `knowledge`。脚本使用独立维护连接，只访问知识库元数据和向量。业务 SQL 继续经沙箱执行。
- `--model-version` 填实际模型版本或部署修订标识。同名模型的部署修订变化时也更新此值。构建校验冻结文件的 SHA-256 和向量维度，索引清单绑定快照、模型、版本、维度和 cosine。首版 11 条使用全精度 4096 维向量及精确距离计算，按 build ID 定位条目。[pgvector 的检索与维度说明](https://github.com/pgvector/pgvector#querying)


```bash
uv run python -m scripts.build_knowledge_index migrate
uv run python -m scripts.build_knowledge_index build data/knowledge/olist-2026-12-20.1.json \
  --sha256 0a62a58925ada36e419b02b9ca765c6ef9a738214b48118c4ec86f959472fa4f \
  --model-version "实际部署修订标识"
uv run python -m scripts.build_knowledge_index status
```

构建成功后，在同一事务中发布新版本并切换活动指针。相同 SHA-256 和 embedding 配置复用现有版本，构建失败时活动指针保持原值。清单保留历史版本，可用 `status` 查找构建 ID。回滚时先恢复目标版本的 embedding 配置，再执行：

```bash
uv run python -m scripts.build_knowledge_index activate 构建ID --model-version "实际部署修订标识"
```


## 索引验收

验收需要一个可创建扩展的隔离空库。推荐用一次性 pgvector 容器，跑完即销毁，不碰 `.env` 与业务库：

```bash
# 1. 起临时空库（口令只属于该一次性容器，不是项目凭据）
docker run -d --rm --name sqlmate-pg-accept \
  -e POSTGRES_PASSWORD=accept_only_pw -e POSTGRES_DB=knowledge_accept \
  -p 127.0.0.1:55433:5432 pgvector/pgvector:pg16

# 2. 注入测试 DSN 运行验收（未注入时用例自动跳过）
SQLMATE_KNOWLEDGE_TEST_DSN=postgresql://postgres:accept_only_pw@127.0.0.1:55433/knowledge_accept \
  uv run pytest tests/integration/test_knowledge_index.py

# 3. 销毁
docker stop sqlmate-pg-accept
```

容器内需有 `vector` 扩展（`pgvector/pgvector:pg16` 自带）；`postgres` 超级用户用于事务内 `CREATE EXTENSION`。
用例使用冻结快照和固定向量，覆盖迁移、重复构建、模型版本与维度不匹配、数据库写入失败后的原版本保留，以及手动回滚。所有测试数据在事务结束时回滚，同一空库可重复运行（复跑后 `knowledge` schema 与 `vector` 扩展均无残留）。真实 embedding 网关可用性需在具备授权配置的部署环境验证。

## 检索与回退

`sqlmate.agent.knowledge_retrieval.retrieve_knowledge` 接收问题与已确认的澄清条件，只读取活动构建的条目。运行时 embedding 模型、部署修订、维度和距离配置需要与该构建一致。默认参数冻结为 top-k 4、cosine 相似度阈值 0.55、上下文预算 1200。按分数降序、条目 ID 升序排序。预算按渲染后的 UTF-8 字节数为字节型 tokenizer 做保守估算，包含条目编号、版本及分隔符。

- `hit` 表示有条目进入返回的上下文。
- `miss` 表示候选未达阈值、无候选或预算未容纳条目。
- `fallback` 表示索引未配置、缺失、不兼容、不可用，或 embedding 请求失败、响应异常。返回稳定原因码与空上下文，调用方可沿用 v1 路径。

## 检索探针

六条独立问题固定在 `tests/integration/test_knowledge_retrieval_probes.py`，以快照 `2026-12-20.1` 和上述默认参数执行。通过标准为三条相关问题全部选入指定条目，三条无关问题全部返回 `miss`。故障回退不能计为拒收通过。先在一次性空库构建该快照，再注入同一模型配置与下列环境变量：

```bash
# SQLMATE_KNOWLEDGE_PROBE_DSN 指向已构建的隔离库
# SQLMATE_KNOWLEDGE_PROBE_MODEL_VERSION 与 build 的 --model-version 相同
uv run pytest tests/integration/test_knowledge_retrieval_probes.py
```

本地契约测试已覆盖确定性排序、预算边界、确认条件、阈值过滤、配置不匹配及索引故障。

### 探针运行结果

2026-12-20 在一次性 pgvector 空库真实运行（快照 `2026-12-20.1`，SHA-256 `0a62a589…72fa4f`，Qwen3-Embedding-8B，4096 维，构建修订标识 `probe-run-2026-12-20`，build_id=1；网关未提供模型修订号，标识为本次构建指定）。当时的参数 top_k=4、min_similarity=0.50、上下文上限 1200 字节。六条探针全部通过：3 条相关命中且指定条目被选入，3 条无关全部 `miss`。

| 类型 | 问题 | 期望条目 | 状态 | 最高分 | 选中条目（分数） |
|---|---|---|---|---|---|
| 相关 | 不同订单里出现同一位顾客，如何去重计数 | `metric.customer-count` | hit | 0.7095 | 指定条目第一，另选 3 条（0.6743 / 0.6366 / 0.6029） |
| 相关 | 一单多次付款，如何统计实际支付总额 | `metric.payment-amount` | hit | 0.7808 | 指定条目第一，另选 3 条（0.6858 / 0.6854 / 0.6068） |
| 相关 | 补地理信息时邮编前缀是否造成重复 | `pitfall.geolocation-fanout` | hit | 0.7012 | 指定条目第一，另选 1 条（0.5071） |
| 无关 | 月食形成原因 | — | miss | 0.2952 | 无（全部低于阈值） |
| 无关 | 钢琴练习计划 | — | miss | 0.2142 | 无 |
| 无关 | 海边日出五言绝句 | — | miss | 0.1963 | 无 |

真实库上的故障分支另验：修订标识不匹配 → `fallback/index_incompatible`（带 build_id，且不发起 embedding 请求）；空库无索引 → `fallback/index_missing`（build_id 为空）。与契约测试结论一致。

观察：第三条相关题的第二条注入条目仅高于阈值 0.0071，属阈值边缘；当前注入量 344 字节、不影响预算，后续换 embedding 模型或阈值时需复跑本组探针。

## 生成、澄清与来源追踪

- 在线会话通过 `KNOWLEDGE_ENABLED=true` 启用。评测通过 `--stage v2-rag` 启用，并拒绝使用封存 test。两者均通过环境提供 `SQLMATE_KNOWLEDGE_DSN`、`EMBEDDING_MODEL` 和 `EMBEDDING_MODEL_VERSION`，模型版本与索引构建时的 `--model-version` 一致。
- 命中时在 schema 和已确认口径之外注入知识正文。未命中或回退时发送原有模型消息。生成器接受 SQL 后的 `-- knowledge: 条目ID@版本`，移除尾部引用行后执行 SQL，只公布与本轮注入集合匹配的引用。
- 现有检测决定是否追问。冻结快照当前支持商品金额与支付金额、商品金额与含运费金额两类选项的来源绑定。所有选项都能从首轮注入条目中取得依据时，澄清事件带上每个选项的 `sources`。保留 v1 首轮基线和弃权语义，用户作答后用确认口径再次检索并生成采用的 SQL。
- `run.json.knowledge` 保存运行开始时的活动构建、快照、模型版本和检索参数。续跑时要求该记录一致，同一 run 内索引切换会触发回退。逐题 `attempts[].knowledge` 保存候选分数、注入项、已校验引用、选项引用、状态、原因、上下文预算上界、embedding 输入 token 和检索耗时。模型 token 仍在原有 `attempts[].tokens` 字段。
- [端到端样例](../tests/unit/test_knowledge_flow.py)使用替身 embedding 结果、模型和沙箱边界，验证来源校验、多口径澄清、检查点恢复、v1 消息兼容，以及 `run.json` 与逐题落盘。

smoke 保持现有命令和数据集。用 `--env-file` 提供业务库、模型与知识库配置：

```bash
uv run python -m sqlmate.evaluation.cli --stage v2-rag \
  --business-semantics --clarify --repair --no-save \
  --env-file .env --env-file .env.rag-pair
```

## v2.1.5 配对评测与收口

- **变量**　同批对照 `m2m3` 与实验组 `v2-rag` 只相差 RAG。以 v1 最终 M2+M3 的 `run.json` 核对模型、口径、schema、澄清与修复协议及数据库快照，使用 v1 标签冻结的 dev 140。
- **传输层豁免**　`max_retries` 只决定网关失败后的重发次数，不改变模型生成配置，因此不参与与 v1 参考的配对。差异写入 `pair-plan.json` 的 `transport_override`，并在报告首行显式声明（如 `3 → 6`）；两臂共享同一取值，臂间比较不受影响。其余模型字段仍须逐项等于 v1 参考，否则预检失败。
- **假设**　RAG 减少首轮口径类错误，终态 EX 不退。首轮口径类错误按已有归因中的 `ambiguous_intent`、`wrong_join_path`、`wrong_time_basis`、`wrong_aggregation_grain`、`wrong_filter` 统计。
- **预算**　总 token 增量上限 20%，每题墙钟 P95 增量上限 25%。总 token 包括检测、生成、修复与 embedding；观测缺失时 token 门不通过。墙钟从单题编排开始至评测轨迹产生，包含检索与沙箱执行。预算在调用模型前随共享配置写入 `pair-plan.json`。
- **判定**　同时要求终态 EX 不退、首轮口径类错误净减少、已记录的生成和选项引用均能追溯且至少有一条生成引用证据，以及两项成本门通过。每题任一轮发生故障回退即归入回退组，其余按是否有命中分组。报告保留 bootstrap 区间、组内四种对错转移和逐题回退原因。
- **污染闸门**　任一臂的轮次、终态或澄清检测出现网关瞬时错误（如 `OpenAIRateLimitError`）即判本轮无效：中止后续臂、写出 `invalid-run.json`、五项门不判定，并给出「干净子集」诊断。`--report-only` 对历史污染轮次同样重写为无效报告，不产出回滚结论。
- **收口**　先完成真实 embedding 探针及 smoke，再进行正式配对。未通过时保留 v1 路径并暂缓 v2.2；无效轮次先重跑，不用污染数据下结论。

配置按「可信本地运行器」注入，两种方式等价：进程环境变量，或 `--env-file` 显式指定配置文件。`--env-file` 可重复，后指定的文件覆盖先前的；脚本只读取、不回显内容，因此不需要 shell `source`，也不改动受保护的 `.env`。配置文件的键会注入进程环境（已有变量优先），预检与 runner 内部的 `get_settings()` 因此看到同一份配置。建议基础配置沿用 `.env`，知识库 DSN 与 embedding 修订放进本地增量文件（如 `.env.rag-pair`，已被 `.gitignore` 的 `.env.*` 覆盖，不提交）。模型配置按 v1 最终产物原值设置（`max_retries` 例外，见上），知识库构建以冻结快照为输入。脚本要求当前工作区可读取 v1 最终 M2+M3 的留存 `run.json`。

```bash
uv run python -m scripts.evaluate_rag_pair artifacts/runs/v2-rag-pair \
  --env-file .env --env-file .env.rag-pair
uv run python -m scripts.evaluate_rag_pair artifacts/runs/v2-rag-pair --report-only
```

2026-12-20 首轮 dev 140 因 32/140 条网关限流污染（v1 11、RAG 22，含澄清检测层）判为无效，见 `artifacts/runs/v2-rag-pair/invalid-run.json`。干净子集 108 题 v1 98 题、RAG 98 题，token +5.46%，仅作诊断，不作为验收依据；重跑使用新目录。

2026-12-21 重跑目录 `artifacts/runs/v2-rag-pair-rerun`：两臂完成后仅 v2-rag `clear_033` 一条澄清检测限流（终态 EX 未受影响），按「剔除失败记录后 `--resume`」补齐该题后为有效运行（0 条 `llm_error`）。五项门通过引用可追溯与 token +4.61%，未通过终态 EX（91.43% → 89.29%，净 −3 题，CI [−6.43, +2.14] pp）、首轮口径类错误（15 → 18）与 P95 墙钟（+26.27%，上限 25%）。结论未通过，保留 v1 路径，暂缓 v2.2。该轮 `max_retries` 为 6，按传输层豁免在 `pair-plan.json` 与报告首行声明（3 → 6）。

构建索引脚本同样支持该参数（放在子命令后）：

```bash
uv run python -m scripts.build_knowledge_index build data/knowledge/olist-2026-12-20.1.json \
  --sha256 0a62a58925ada36e419b02b9ca765c6ef9a738214b48118c4ec86f959472fa4f \
  --model-version "<与 EMBEDDING_MODEL_VERSION 一致>" \
  --env-file .env --env-file .env.rag-pair
```

第一条命令先冻结配置，再依次运行两组。相同配置重复执行可继续未完成的组。第二条只离线读取配对计划与已有产物。两组完成后，`rag-pair-report.md` 记录分层结果、逐题比较和验收状态。退出码 0 表示验收通过，2 表示报告已生成但存在未通过的验收门，1 表示运行或产物校验未完成。

## 阈值单变量实验

[独立探针 v2](../data/knowledge/retrieval-probes-v2.json) 冻结 SHA-256 为
`ceb17f5e6acea6b8bb006583d55b8dc650b4919da4fef098ec6eddd0e442c0cb`。召回与拒收各 5 条，拒收包含电商近邻问题和已确认时间条件。一次收集每题 top-k 4 候选，对固定网格重放选择逻辑。选择严格高于 0.50 且通过全部探针的最小阈值。没有合格阈值就停止，任何探针回退均不能计作拒收。六个已知退化题全程不参与阈值选择。

在可信本地运行器注入原始配对所用配置后执行：

```bash
uv run python -m scripts.evaluate_rag_pair artifacts/runs/v2-rag-threshold \
  --threshold-from artifacts/runs/v2-rag-pair-rerun
```

`threshold-probes.json` 固化候选、各阈值判定与选定阈值。新配对的模型、检索配置、冻结快照与共享评测配置会和原始计划比对，只允许调整 `min_similarity`。完成后，报告附原始 RAG 转对题在新两臂的逐题 EX。
