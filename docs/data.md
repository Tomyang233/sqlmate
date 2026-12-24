# 数据说明

## 快照

- 原始文件：`data/raw/`，9 个 CSV，只读
- 校验清单：`data/manifest.md`（行数 + sha256）
- 数据库：PostgreSQL 16 + pgvector，库名 `olist`
- 只读账号：`olist_ro`，`statement_timeout=5s`，默认只读事务
- 全量约 155 万行

## 表与行数

| 表 | 行数 | 主键 |
|---|---|---|
| customers | 99,441 | customer_id |
| orders | 99,441 | order_id |
| order_items | 112,650 | (order_id, order_item_id) |
| order_payments | 103,886 | (order_id, payment_sequential) |
| order_reviews | 99,224 | (review_id, order_id) |
| products | 32,951 | product_id |
| sellers | 3,095 | seller_id |
| geolocation | 1,000,163 | 无 |
| product_category_translation | 71 | product_category_name |

## 数据质量问题与处理

1. **review_id 不唯一**：789 个 `review_id` 对应多个 `order_id`，
   主键必须用 `(review_id, order_id)`，否则导入失败。
2. **品类翻译缺失**：`pc_gamer`、`portateis_cozinha_e_preparadores_de_alimentos`
   不在翻译表中，因此 `products.product_category_name` 不建外键，用 LEFT JOIN。
3. **geolocation 一邮编多行**：19,015 个邮编前缀，平均约 53 行，
   最多 1,146 行；8,556 个邮编对应多个城市名。join 前必须按邮编聚合，
   否则结果行数会膨胀。
4. **customer_id 按订单生成**：统计“客户数”应使用 `customer_unique_id`。
5. **字段拼写**：`product_name_lenght`、`product_description_lenght` 是源数据拼写，
   schema 描述中已注明，避免模型改写。
6. **文件格式**：`order_reviews` 与 `product_category_translation` 是 CRLF，
   翻译表首行带 BOM；COPY 使用 `HEADER true` 可正常处理。

## 编码与城市名规范化

- 9 个原始 CSV 均可按 UTF-8 严格解码；数据库 `server_encoding=UTF8`，
  排序规则为 `en_US.utf8`。
- UTF-8 只保证编码正确，不保证值已标准化。城市列存在 NFC/NFD 混用、
  乱码（`sa£o paulo`）、HTML/URL 实体（`d%26apos%3b`）、州/国家后缀、
  邮箱误填等问题，同一城市会分裂成多个取值。
- 导入前由 `scripts/normalize_olist.py` 生成 `data/derived/` 下的城市列规范副本；
  `data/raw/` 不变。规范化目标：小写 ASCII、无重音，仅保留 `a-z0-9`、
  空格、撇号、连字符；州代码不在处理范围，保持大写两位。
- 规则顺序：URL/HTML 实体解码 → 兼容字符映射 → NFKD 去重音 →
  去州/国家后缀和括号 → 折叠空白 → 小写 → 少量精确别名。
  `U+00B4`（´）必须在 NFKD 之前映射，否则会分解成空格导致 `d´oeste`
  无法与 `d'oeste` 合并。
- 实测基数：customers 4,119 → 4,119；sellers 611 → 587（6 行置 NULL）；
  geolocation 8,011 → 5,945（4 行置 NULL）；`sao paulo` 合并后 160,721 行。
- 边界：这是字符级规范化，不是地理主数据标准化。归一化后仍有 539 个
  邮编前缀对应多个城市，join 前仍需按邮编聚合，不要假设一邮编一城市。

## 关联关系

```text
orders.customer_id           -> customers.customer_id
order_items.order_id         -> orders.order_id
order_items.product_id       -> products.product_id
order_items.seller_id        -> sellers.seller_id
order_payments.order_id      -> orders.order_id
order_reviews.order_id       -> orders.order_id
customers/sellers.zip_prefix -> geolocation.zip_prefix（多对多，先聚合）
products.category_name       -> translation.category_name（逻辑关联，无外键）
```

## 启动与检查数据库

在项目根目录执行：

```bash
docker compose up -d --build   # 一键启动 数据库 + 后端 + 前端（见 README）
docker compose ps
```

只调试数据库时仍可用 `cd db && docker compose up -d`（与根 compose 二选一）。
数据库端口只绑 `127.0.0.1:5432`，公网不可达；改 `POSTGRES_PORT` 可换端口。

城市列规范副本的生成命令见下方重建步骤；原始快照保持只读。

## 重建数据库

```bash
cd /home/yyy/apps/sqlmate
uv run python scripts/normalize_olist.py   # 生成 data/derived/ 城市列规范副本
cd db
docker compose down -v    # 仅在需要重新导入时使用
docker compose up -d
```

初始化脚本只在数据卷为空时执行；修改 `db/init/` 后必须重建数据卷才会生效。
`db/init/04_roles.sql` 用占位密码创建 `olist_ro`，重建后需把该账号密码同步为
`.env` 中 `SQLMATE_DSN` 的密码，否则 sandbox 会报 password authentication failed。

## 会话状态库（阶段 7）

在线会话恢复需要可写存储，必须与沙箱只读账号隔离（决策见 [D16](decisions/d16.md)）：

- checkpointer 建表脚本为 `db/init/07_session_state.sql`：独立 schema `session_state`，
  表结构对应 `langgraph-checkpoint-postgres` 3.2.x 的 MIGRATIONS v0..v9 并登记版本，
  运行时只校验版本、不建表；升级该依赖必须同步核对迁移并更新脚本。
- 会话账号固定为 `olist_session`，仅能使用 `session_state` 与获授权的会话表。四张 checkpointer 表及
  `demo_sessions` 可读写和删除，偏好表可读、插入和更新。`public` 业务表与 `rate_counters` 独立授权。
  占位密码与 `olist_ro` 同规则，重建数据卷后需同步为 `.env` 中 `SESSION_DSN` 的密码。
  见 [D20](decisions/d20.md)。
- [09_session_preferences.sql](../db/init/09_session_preferences.sql) 创建 `session_state.memory_preferences`。
  新数据卷自动执行。已有数据卷由维护者在 `07_session_state.sql` 已生效后幂等应用 `09`，无需重建数据卷。
- [10_demo_sessions.sql](../db/init/10_demo_sessions.sql) 创建 D22 Web 受控演示的会话表，保存归属、模板和当前交互。
  偏好迁移独立于 LangGraph 的 `checkpoint_migrations`。
  实跑验证使用 [隔离迁移验证库](../db/migration-test/README.md)：独立 compose project `sqlmate-mig-test`、
  端口 `127.0.0.1:55432`、独立数据卷，只装载 `01/04/05/07/09/10` 初始化脚本（不导入全量 CSV），
  与主库 `sqlmate-pg` 完全隔离，用于验证重复应用、`olist_session` 角色权限与偏好生命周期。
  凭据按 [D20](decisions/d20.md) 只存 `db/migration-test/.env`（gitignore、0600）。
- `SESSION_DSN` 必须带 `options=-csearch_path=session_state`（LangGraph 用未限定表名），
  留空则在线入口保持进程内存会话；`SESSION_TTL_S` 默认 7200 秒。
- 过期清理：`prune_expired_sessions` 以每个 thread 最新 checkpoint 的 `ts` 判定，整线程删除
  checkpoints / blobs / writes；已接在服务启动与请求侧节流（`PRUNE_MIN_INTERVAL_S`，默认
  10 分钟一次），清理失败只记日志、不影响请求。会话过期的单次恢复请求也会先删该线程并返回
  `session_not_found`，不静默新建会话。
- 会话表只服务在线入口，评测链路（`artifacts/` 与 `runner`）不读写会话库。

## 演示裁剪快照（阶段 7.1）

公网 Demo 可换更小的裁剪库，构建命令见 [部署手册](deployment.md#7-演示裁剪库)：

- 裁剪规则：订单限定时间窗、只保留被引用行、`geolocation` 按邮编前缀聚合去重；
- 裁剪库写入 `demo_snapshot` 单行元信息（快照标识、规则、行数、manifest 哈希），
  `/api/meta` 返回它，页面顶部横幅明示「演示裁剪」；
- 该表不在沙箱白名单内，模型 SQL 访问不到；评测入口检测到它会拒绝运行，
  所以裁剪库上的行数 / EX 不得写入任何评测结论。
