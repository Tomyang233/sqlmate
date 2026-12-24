# 隔离迁移验证库（olist_session 偏好迁移）

供 `09_session_preferences.sql` 的 PostgreSQL 实跑验证使用：重复应用、角色权限、偏好生命周期。
与主库（`db/docker-compose.yml` / `sqlmate-pg` / `127.0.0.1:5432`）完全隔离——独立 compose project
（`sqlmate-mig-test`）、独立容器（`sqlmate-mig-test-pg`）、独立端口（默认 `127.0.0.1:55432`）、
独立数据卷，只绑本机回环，公网不可达。

## 与生产初始化脚本的一致性

空数据卷启动时按序执行 `db/init/` 的六个脚本（只读挂载，不复制 SQL）：

| 顺序 | 脚本 | 作用 |
|---|---|---|
| 01 | `01_schema.sql` | `public` 业务表结构（供角色越权验证） |
| 04 | `04_roles.sql` | `olist_ro` 只读账号与默认权限 |
| 05 | `05_rate_limit.sql` | `rate_counters` 与 `olist_state` |
| 07 | `07_session_state.sql` | `session_state` schema、checkpointer 表、`olist_session` 角色及授权 |
| 09 | `09_session_preferences.sql` | `session_state.memory_preferences` 与 `olist_session` 授权 |
| 10 | `10_demo_sessions.sql` | D22 Web 会话归属、当前交互和偏好候选 |

不执行 `02_load.sql`（全量 155 万行 CSV），因此空卷启动只需数秒；偏好与角色权限验证不依赖业务数据行。
`04` / `07` 中的 `CHANGE_ME_*` 口令遵循 [D20](../../docs/decisions/d20.md)，只在 `.env` 保存真实值。

## 使用

在本目录或项目根目录执行（口令只在 `.env`，不打印、不提交）：

```bash
./pg-test.sh start      # 启动或复用隔离库，等待 PostgreSQL 接受 TCP 连接
./pg-test.sh status     # 查看状态
./pg-test.sh apply09    # 对现有数据卷再次应用 09，验证幂等
./pg-test.sh reset      # down -v 后重建，回到干净初始态
./pg-test.sh psql -c "SELECT ..."   # 以管理员身份执行 SQL
./pg-test.sh clean      # 验证完成后销毁容器与数据卷
```

`DATABASE_URL` 在 `.env`（以及便于外部工具读取的 `.env.test`）中；两个文件均 0600 且被 gitignore。
首次配置：复制 `.env.example` 为 `.env`，把 `MIG_TEST_PG_PASSWORD` 和 `DATABASE_URL` 换成随机口令；
若改过端口需同步 `MIG_TEST_PG_PORT` 与 `DATABASE_URL`。

若要手工以 `olist_session`（或 `olist_ro`）登录验证权限，按 [D20](../../docs/decisions/d20.md)
在本隔离库内用管理员账号执行 `ALTER ROLE olist_session PASSWORD '...'` 同步口令，
该口令只进 `.env`、不写文档与对话；`reset` 会恢复占位符口令，需重新同步。

## 宿主机自动验收

在隔离库已启动、宿主机已导出 `DATABASE_URL` 且可访问本地 Docker socket 的终端，从仓库根目录运行。

```bash
.venv/bin/python db/migration-test/verify.py
```

脚本只从进程环境取得连接串，禁止连接宿主机 `5432`，并核对回环端口、容器所属 Compose 项目和专用数据卷。
测试角色使用隔离库内生成的临时口令。验证脚本不打印连接串和口令。
重复迁移、真实角色权限和偏好生命周期全部通过后，脚本运行 `./pg-test.sh clean`。
任一检查失败时保留隔离库以便排查。

## D22 Web 与实际 SQL 范围验证

宿主机从仓库根目录启动隔离库并运行验证。先按本页配置隔离目录的 `.env`。

```bash
(cd db/migration-test && ./pg-test.sh start) &&
(
  set +x
  set -a
  source db/migration-test/.env && .venv/bin/python db/migration-test/verify_web.py
)
```

验证脚本先核对同一隔离容器、回环端口和专用数据卷，再用 `DATABASE_URL` 连接并添加合成测试行。
管理员连接遇到短暂的启动错误会重试。若提示认证失败，请在本机核对 `DATABASE_URL` 中的口令与该卷初始化时的
`MIG_TEST_PG_PASSWORD` 是否一致。启动已初始化的数据卷时，修改 `.env` 不会重设数据库角色口令。
它重复应用 `10`，通过 Web 测试客户端验证跨请求恢复、并发作答、跨用户隔离、撤销、偏好归属、
默认拒绝敏感查询和独立测试授权。查询由 `olist_ro` 经沙箱实际执行，核对本人订单与全局热销返回的行和列。
脚本不调用模型、不打印凭据并保留隔离库。验证通过后可以在 `db/migration-test` 运行 `./pg-test.sh clean`。

完整验证还检查跨会话确认、未确认与拒绝后的偏好可见性、跨账号和匿名偏好操作，以及冲突绑定下本人查询和会话恢复的拒绝。
查询范围用例记录偏好读取次数和沙箱参数。已登录的公开热销查询应零次读取偏好且无客户参数。本人订单读到模拟的失效客户偏好时，沙箱参数和订单行仍须匹配当前绑定。常用客户的实际采纳与排序见[隔离授权模板验收](#常用客户偏好隔离验收)。

### Web 问答回退验收

上面的完整 Web 验证包含 v2.3.2 回退用例。它先确认可用偏好会让允许默认的问法直接返回该客户最近一笔订单，再分别验证开关关闭、键缺失、已确认的值不适用于模板、偏好表加锁导致读取超时，以及删除后在新会话和已打开会话提问。
可用偏好命中时也会核对显式「全部订单」优先，以及必答澄清的选项排序、原默认项和本轮作答优先级。
每种回退都核对原澄清项顺序与默认项，并作答「全部订单」，由查询沙箱返回绑定客户的全部两条合成订单。
表锁只作用于隔离库的偏好表，由测试事务持有，退出时释放。解锁后，同一会话应重新采用有效偏好。

### Web 偏好删除专项

复用已应用 `09` 和 `10` 的隔离库，从仓库根目录执行。

```bash
(
  set +x
  set -a
  source db/migration-test/.env &&
    .venv/bin/python db/migration-test/verify_web.py --preference-deletion-only
)
```

脚本为本次验证生成独立的合成所有者。先确认一个偏好，再从另一个会话提出同键候选并保持待确认。
删除接口须返回成功，查看接口随即省略该键。用原会话和确认 ID 重放旧候选须返回 `404`，再次查看仍应省略该键。
专项验收只走 Web 会话和偏好接口，使用已有隔离库的会话表。问答回退归入 v2.3.2。

## 验证清单

1. **重复应用**：首次启动后执行 `apply09` 两次，确认无报错、表/授权不重复、数据不丢失。
2. **角色权限**：以 `olist_session` 连接，`memory_preferences` 可 SELECT/INSERT/UPDATE，
   不可 DELETE；`public` 业务表与 `rate_counters` 不可访问；`olist_ro` 仍只读。
   `CREATE ROLE` 等全局操作只在本隔离实例内进行，不影响主库。
3. **偏好生命周期**：按 `docs/architecture/memory-preferences.md` 的取值与主键
   `(owner_id, account, binding_version, preference_key)`、`CHECK ((preference_value IS NULL) = (confirmation_id IS NULL))`
   验证确认、替换、删除与版本推进。

完整结论仍以实跑结果为准；离线用例见 `docs/architecture/memory-preferences.md`。

## 常用客户偏好隔离验收

使用同一隔离库的合成订单与临时角色。验收器给合成账号 A 注入客户 B 的订单访问授权，核对新会话默认采纳 B、必答澄清排序、本轮选择 A、撤权后拒绝旧选项、偏好表锁超时、删除后新旧会话的回退，以及全局聚合跳过偏好读取。订单查询使用业务只读角色，逐条检查沙箱返回的订单行。

在已启动验收容器、已导出 `DATABASE_URL` 的宿主机终端从仓库根目录执行。

```bash
SQLMATE_SKIP_DOTENV=1 uv run python db/migration-test/verify_web.py --delegated-orders-only
```
