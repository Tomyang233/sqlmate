# 数据集契约与校验

[返回评测协议](../evaluation.md)

## 样本编号

样本 ID 使用 `{category}_{NNN}`（如 `clear_001`）；只追加、不重排、不复用。

## 样本字段

人工维护的样本统一放在 `data/eval/dev.json`（公开仓库只含 dev 140 条）。
封存的 test 67 条由 `scripts/export_public_dataset.py` 导出为仓库外只读副本，不入库、
不参与 few-shot 与调参；两边内容哈希由导出脚本输出，用于跨版本配对校验。字段规范：

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 全局唯一，格式 `{category}_{序号}` |
| `question` | 是 | 中文问题 |
| `gold_sql` | 是 | 标准答案 SQL，必须可执行 |
| `category` | 是 | `clear` / `ambiguous` / `edge` |
| `difficulty` | 否 | `simple` / `medium` / `hard` |
| `tables` | 是 | gold SQL 实际引用的表（排除 CTE 别名），必须在白名单内，且与 `gold_sql` 精确一致 |
| `operators` | 是 | 算子标签，见「标签字典 · 算子标签」；加载时与 `gold_sql` 反推集合精确一致 |
| `split` | 否 | `dev` / `test`，切分前留空 |
| `scope` | 否 | `global` / `customer`，默认 `global`；`customer` 表示绑定当前登录用户 |
| `customer_unique_id` | `scope=customer` 必填 | 绑定的真实客户标识；gold 与全部候选 SQL 都必须包含该身份谓词 |
| `ambiguity` | ambiguous 必填 | `{slot, user_intent, candidate_sqls}`，候选 SQL ≥ 2 且 `gold_sql` 必须是其中之一 |
| `expected_error` | edge 必填 | 必须是沙箱可返回的错误码 |
| `semantics` | 是 | gold SQL 的隐含口径，见下节；每条样本至少 1 条 |
| `notes` | 否 | 易错点等人工备注，不承担口径定义 |

### 本人数据样本契约（`scope=customer`）

`scope=customer` 的样本用于测试“登录后查看自己的订单/支付/评价”类问题，约定：

1. `customer_unique_id` 必须非空，gold SQL 必须包含该身份谓词；
2. ambiguous 样本的每条候选 SQL 也必须包含该身份谓词，否则不构成合法候选；
3. 身份由系统注入，不允许模型自行选择或猜测用户；
4. `scope=global` 的样本不得设置 `customer_unique_id`。

用户口吻但查询全平台数据的问题（如“我想买 X，哪个卖家卖得最好？”）仍用
`scope=global`，不注入身份；`scope` 描述数据范围，不描述提问者身份。

样本契约与 prompt 级身份注入已接入评测链路：`scope=customer` 时 `runner` 会把
`customer_unique_id` 注入模型 prompt，并约束只查询该用户自己的数据。登录页、会话身份与
demo 账号仍在后续阶段实现；生产环境不能只依赖 prompt，需在 SQL 执行层强制租户过滤（如 RLS）。

demo 客户池已筛选完成，落在 `data/eval/demo_customers.json`，共 10 个账号：

- 筛选条件：订单数 ≥ 2、至少 1 个 delivered、至少 1 个带评价、至少 1 个分期订单；
- 按州、订单数、评分、未签收/取消单分布挑选，覆盖 SP / RJ / PE / MG / PB / SC / PR；
- 字段 `account` 仅作 demo 展示用别名，绑定与评测一律使用 `customer_unique_id`。

扩充后的评测绑定池在 `data/eval/customer_pool.json`，共 50 个账号（含上述 10 个 demo）：

- 候选总体为满足相同条件的 1,919 个客户；
- 10 个 demo 强制保留；其余 40 个按州分层、州内按平均评分分层随机抽取（seed=42），
  并对 canceled / unavailable / open_order / repeat_product / comment 做保底；
- 新增 40 个客户中 2 单 36 个、3 单 2 个、5 单以上 2 个（为补重复购买/不可用场景），
  与合格总体接近；demo 的多单/异常场景不计入分布匹配；
- 每账号带 `tags`，用于把问题绑定到有对应数据的客户（如取消单、未签收、重复购买）。

### gold 口径备注

`semantics` 是结构化数组，每条记录 `dimension` 与 `assumption`：

```json
[
  {"dimension": "amount_basis", "assumption": "销售额取 order_items.price，不含运费"},
  {"dimension": "time_basis", "assumption": "按下单时间统计自然月"}
]
```

固定维度：

| dimension | 记录内容 |
|---|---|
| `amount_basis` | 金额字段、是否含运费、多支付行是否累加 |
| `time_basis` | 时间字段、自然月/滚动窗口、区间边界 |
| `customer_grain` | `customer_id` 与 `customer_unique_id`、按人还是按单 |
| `order_status` | 有效订单定义、是否排除取消/不可用 |
| `row_grain` | 订单、订单行、支付行、评价行及去重口径 |
| `null_policy` | NULL 是计入、排除还是单独成组 |

约束：

1. `data/eval/dev.json` 的每条样本都必须有 `semantics`，由单测强制；
2. 口径描述必须能落到 gold SQL 的具体写法，不能只写“注意字段拼写”；
3. ambiguous 样本只写 gold 选中解释的口径，其他候选由 `ambiguity` 记录；
4. edge 样本的 `notes` 保留易错点，`semantics` 写正确口径；
5. `semantics` 会写入 `items.jsonl` 的 `sample` 块，并在 `failures.md` 中展示，
   校准失败样本时不需要回查数据集文件。

## gold 校验

每条 gold 入库前必须通过：

```bash
uv run python -m sqlmate.evaluation.dataset.validate
uv run python -m sqlmate.evaluation.dataset.validate --file data/eval/dev.json
```

校验项：

1. gold SQL 在沙箱执行成功；
2. 结果未被行数上限截断；
3. 连续两次执行结果集等价；
4. ambiguous 样本的候选 SQL 均可执行，且至少两条结果不同（否则不构成歧义）。

## 当前 smoke 集

- 位置：`data/eval/smoke.json`，10 条自拟问题
- 覆盖：计数、分组、时间过滤、聚合、join
- 最近结果：EX 10/10，执行通过率 100%
- 局限：题目偏简单，不能作为 baseline；延迟存在网关侧尖峰
  （单题曾出现 28s / 116s，错误码仍为 ok）
- 定位：保留为快速回归集，不并入正式 207 条

## 阶段 1 样例集（已切分）

- 位置：公开仓库为 `data/eval/dev.json`（140 条）；封存的 test 67 条在仓库外只读副本
- 切分前规模：207 条（Clear 127 / Ambiguous 50 / Edge 30）
- 校验结果：207/207 通过（可执行、稳定、未截断、歧义候选有分歧）
- 切分：`scripts/split_eval.py`，seed=42 分层切分，dev 140 / test 67；test 已封存
- 导出：`scripts/export_public_dataset.py` 同时输出 dev / test 内容哈希，
  用于与拆分前 run 的配对校验（见 `docs/evaluation.md` 运行协议）

## 后续评测集规划

| 子集 | 总数 | dev | test | 内容 |
|---|---|---|---|---|
| Clear | 127 | 83 | 44 | 无歧义、唯一解 |
| Ambiguous | 50 | 35 | 15 | 歧义槽位 + 多候选 |
| Edge | 30 | 22 | 8 | 预期错误类型 |
| 合计 | 207 | 140 | 67 | |
