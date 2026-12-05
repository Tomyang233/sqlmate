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

## 重建数据库

```bash
cd db
docker compose down -v    # 仅在需要重新导入时使用
docker compose up -d
```

初始化脚本只在数据卷为空时执行；修改 `db/init/` 后必须重建数据卷才会生效。
