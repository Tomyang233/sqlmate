"""构建云端演示用的裁剪数据库（阶段 7.1）。

演示库只服务公网 Demo，**不得用于 dev / test 的 EX 结论**。裁剪规则：

1. ``orders`` 只保留 ``[--since, --until)`` 时间窗内的订单；``customers`` /
   ``order_items`` / ``order_payments`` / ``order_reviews`` 只保留被这些订单引用
   的行；``products`` / ``sellers`` 只保留被保留下来的明细引用到的行。
2. ``geolocation`` 按邮编前缀聚合去重（经纬度取均值、城市取字典序最小），
   并且只保留 customers / sellers 实际用到的邮编——原始 100 万行的多对多关系
   是演示库体积与 join 膨胀的主要来源。
3. ``product_category_translation`` 全量保留（71 行）。

构建完成后写入单行 ``demo_snapshot`` 元信息表（快照标识、裁剪规则、行数、
来源 manifest 哈希），在线服务据此在页面明示「演示裁剪」，评测入口据此拒绝运行。

用法（目标库需先建空库，脚本只建表不建库）：

    uv run python scripts/build_demo_db.py --dry-run          # 只统计，不写库
    uv run python scripts/build_demo_db.py \\
        --target-dsn postgresql://postgres:***@127.0.0.1:5432/olist_demo

源库默认取 ``SQLMATE_DSN``（只读账号足够）；目标库需要建表权限。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import psycopg
from psycopg import sql
from typing_extensions import LiteralString, cast

from sqlmate.settings import PROJECT_ROOT, get_settings

BUSINESS_TABLES = (
    "customers",
    "orders",
    "order_items",
    "order_payments",
    "order_reviews",
    "products",
    "sellers",
    "geolocation",
    "product_category_translation",
)
INIT_DIR = PROJECT_ROOT / "db" / "init"
MANIFEST = PROJECT_ROOT / "data" / "manifest.md"
DEMO_TABLE = "demo_snapshot"

_SNAPSHOT_DDL = f"""
CREATE TABLE IF NOT EXISTS {DEMO_TABLE} (
    snapshot_id            text PRIMARY KEY,
    rules                  jsonb NOT NULL,
    row_counts             jsonb NOT NULL,
    source_manifest_sha256 text,
    created_at             timestamptz NOT NULL DEFAULT now()
);
"""


def _window(since: str, until: str) -> sql.Composable:
    return sql.SQL(
        "order_purchase_timestamp >= {since} AND order_purchase_timestamp < {until}"
    ).format(since=sql.Literal(since), until=sql.Literal(until))


def _order_ids(since: str, until: str) -> sql.Composable:
    return sql.SQL("SELECT order_id FROM orders WHERE {}").format(_window(since, until))


def copy_queries(since: str, until: str, dedup_geolocation: bool) -> list[tuple[str, sql.Composable]]:
    """按裁剪规则生成 (表名, 导出查询)；顺序满足外键依赖。"""
    orders = _order_ids(since, until)
    customers = sql.SQL(
        "SELECT * FROM customers WHERE customer_id IN "
        "(SELECT customer_id FROM orders WHERE {})"
    ).format(_window(since, until))
    items = sql.SQL("SELECT * FROM order_items WHERE order_id IN ({})").format(orders)
    products = sql.SQL(
        "SELECT * FROM products WHERE product_id IN "
        "(SELECT product_id FROM order_items WHERE order_id IN ({}))"
    ).format(orders)
    sellers = sql.SQL(
        "SELECT * FROM sellers WHERE seller_id IN "
        "(SELECT seller_id FROM order_items WHERE order_id IN ({}))"
    ).format(orders)
    if dedup_geolocation:
        geolocation = sql.SQL(
            "SELECT geolocation_zip_code_prefix, "
            "avg(geolocation_lat) AS geolocation_lat, "
            "avg(geolocation_lng) AS geolocation_lng, "
            "min(geolocation_city) AS geolocation_city, "
            "min(geolocation_state) AS geolocation_state "
            "FROM geolocation WHERE geolocation_zip_code_prefix IN ("
            "SELECT customer_zip_code_prefix FROM customers WHERE customer_id IN "
            "(SELECT customer_id FROM orders WHERE {window}) "
            "UNION "
            "SELECT seller_zip_code_prefix FROM sellers WHERE seller_id IN "
            "(SELECT seller_id FROM order_items WHERE order_id IN ({orders}))"
            ") GROUP BY 1"
        ).format(window=_window(since, until), orders=orders)
    else:
        geolocation = sql.SQL("SELECT * FROM geolocation")

    return [
        ("orders", sql.SQL("SELECT * FROM orders WHERE {}").format(_window(since, until))),
        ("customers", customers),
        ("order_items", items),
        ("order_payments", sql.SQL("SELECT * FROM order_payments WHERE order_id IN ({})").format(orders)),
        ("order_reviews", sql.SQL("SELECT * FROM order_reviews WHERE order_id IN ({})").format(orders)),
        ("products", products),
        ("sellers", sellers),
        ("geolocation", geolocation),
        ("product_category_translation", sql.SQL("SELECT * FROM product_category_translation")),
    ]


def _execute_script(conn: psycopg.Connection[Any], path: Path) -> None:
    """执行 db/init 下的 SQL；去掉 psql 专属元命令（\\set 等）后整段提交。"""
    lines = [
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("\\")
    ]
    with conn.cursor() as cur:
        # 脚本内容来自仓库内 db/init，不是外部输入
        cur.execute(sql.SQL(cast(LiteralString, "\n".join(lines))))


def _table_exists(conn: psycopg.Connection[Any], table: str) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass(%s) IS NOT NULL", (table,))
        row = cur.fetchone()
    return bool(row and row[0])


def _existing_tables(conn: psycopg.Connection[Any]) -> list[str]:
    return [table for table in BUSINESS_TABLES if _table_exists(conn, table)]


def _reset_target(conn: psycopg.Connection[Any]) -> None:
    with conn.cursor() as cur:
        for table in (*BUSINESS_TABLES, DEMO_TABLE):
            cur.execute(sql.SQL("DROP TABLE IF EXISTS {} CASCADE").format(sql.Identifier(table)))


def _copy_one(
    src: psycopg.Connection[Any],
    tgt: psycopg.Connection[Any],
    table: str,
    query: sql.Composable,
    tmpdir: Path,
) -> int:
    """把源库查询结果经临时文件搬进目标库，返回写入行数。"""
    path = tmpdir / f"{table}.csv"
    with src.cursor() as cur:
        copy_out = sql.SQL("COPY ({}) TO STDOUT WITH (FORMAT csv)").format(query)
        with cur.copy(copy_out) as out, path.open("wb") as fh:
            for chunk in out:
                fh.write(chunk)
    with tgt.cursor() as cur:
        with cur.copy(sql.SQL("COPY {} FROM STDIN WITH (FORMAT csv)").format(sql.Identifier(table))) as into:
            with path.open("rb") as fh:
                for chunk in _chunks(fh):
                    into.write(chunk)
    return _row_count(tgt, table)


def _chunks(fh: Any, size: int = 1 << 20) -> Iterator[bytes]:
    while True:
        chunk = fh.read(size)
        if not chunk:
            return
        yield chunk


def _row_count(conn: psycopg.Connection[Any], table: str) -> int:
    with conn.cursor() as cur:
        cur.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table)))
        row = cur.fetchone()
    return int(row[0]) if row else 0


def _manifest_sha256(path: Path = MANIFEST) -> str | None:
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _dry_run(src: psycopg.Connection[Any], since: str, until: str, dedup: bool) -> int:
    print(f"# dry-run：源库统计（{since} <= 下单时间 < {until}）")
    for table, query in copy_queries(since, until, dedup):
        with src.cursor() as cur:
            cur.execute(sql.SQL("SELECT count(*) FROM ({}) AS t").format(query))
            row = cur.fetchone()
        print(f"{table:32s} {int(row[0]) if row else 0:>9d}")
    print("未写入任何库；去掉 --dry-run 并给 --target-dsn 才会建库表。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建演示用裁剪数据库（不用于评测）")
    parser.add_argument("--source-dsn", default=None, help="源库 DSN，默认 SQLMATE_DSN（只读账号即可）")
    parser.add_argument("--target-dsn", default=None, help="目标空库 DSN，需要建表权限")
    parser.add_argument("--since", default="2018-01-01", help="订单时间窗起点（含）")
    parser.add_argument("--until", default="2019-01-01", help="订单时间窗终点（不含）")
    parser.add_argument(
        "--snapshot-id",
        default=None,
        help="快照标识，默认 demo-<since>-<until>",
    )
    parser.add_argument("--keep-geolocation", action="store_true", help="不做 geolocation 去重（体积会很大）")
    parser.add_argument("--reset", action="store_true", help="目标库已有业务表时先 DROP 再重建")
    parser.add_argument("--dry-run", action="store_true", help="只打印裁剪后行数，不写目标库")
    args = parser.parse_args(argv)

    source_dsn = args.source_dsn or get_settings().sqlmate_dsn
    snapshot_id = args.snapshot_id or f"demo-{args.since}-{args.until}"
    dedup = not args.keep_geolocation

    with psycopg.connect(source_dsn, autocommit=True, connect_timeout=10) as src:
        if args.dry_run:
            return _dry_run(src, args.since, args.until, dedup)
        if not args.target_dsn:
            parser.error("非 --dry-run 模式必须提供 --target-dsn")

        with psycopg.connect(args.target_dsn, autocommit=True, connect_timeout=10) as tgt:
            existing = _existing_tables(tgt)
            if existing and not args.reset:
                parser.error(
                    "目标库已有业务表：" + ", ".join(existing) + "；确认可覆盖后加 --reset"
                )
            if existing:
                _reset_target(tgt)

            _execute_script(tgt, INIT_DIR / "01_schema.sql")
            counts: dict[str, int] = {}
            with tempfile.TemporaryDirectory(prefix="sqlmate-demo-") as tmp:
                tmpdir = Path(tmp)
                for table, query in copy_queries(args.since, args.until, dedup):
                    counts[table] = _copy_one(src, tgt, table, query, tmpdir)
                    print(f"{table:32s} {counts[table]:>9d}")

            # 索引与外键在导入完成后创建，避免逐行维护
            _execute_script(tgt, INIT_DIR / "03_indexes.sql")

            rules = {
                "kind": "demo_trimmed",
                "order_purchase_timestamp": f">= {args.since} and < {args.until}",
                "scope": "只保留时间窗内订单与其引用行",
                "geolocation": "dedup_by_zip_prefix_avg_lat_lng" if dedup else "kept_raw",
                "note": "演示裁剪快照，不得用于 dev / test EX 结论",
            }
            with tgt.cursor() as cur:
                cur.execute(_SNAPSHOT_DDL)
                cur.execute(
                    sql.SQL(
                        "INSERT INTO {} (snapshot_id, rules, row_counts, source_manifest_sha256) "
                        "VALUES (%s, %s::jsonb, %s::jsonb, %s) "
                        "ON CONFLICT (snapshot_id) DO UPDATE SET "
                        "rules = EXCLUDED.rules, row_counts = EXCLUDED.row_counts, "
                        "source_manifest_sha256 = EXCLUDED.source_manifest_sha256, "
                        "created_at = now()"
                    ).format(sql.Identifier(DEMO_TABLE)),
                    (
                        snapshot_id,
                        json.dumps(rules, ensure_ascii=False),
                        json.dumps(counts),
                        _manifest_sha256(),
                    ),
                )

    total = sum(counts.values())
    print(f"\n完成：snapshot_id={snapshot_id}，共 {total} 行")
    print("该库为「演示裁剪」，证据页与 README 会明示；评测入口检测到它会拒绝运行。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
