-- 全量导入 OLIST 快照
-- 数据文件由 compose 以只读方式挂载到 /data/raw 与 /data/derived
-- 三个城市列来自 data/derived（scripts/normalize_olist.py 生成），其余来自原始快照
\set ON_ERROR_STOP on
\timing on

BEGIN;

COPY customers                      FROM '/data/derived/olist_customers_dataset.csv'          WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');
COPY orders                         FROM '/data/raw/olist_orders_dataset.csv'                 WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');
COPY order_items                    FROM '/data/raw/olist_order_items_dataset.csv'            WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');
COPY order_payments                 FROM '/data/raw/olist_order_payments_dataset.csv'         WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');
COPY order_reviews                  FROM '/data/raw/olist_order_reviews_dataset.csv'          WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');
COPY products                       FROM '/data/raw/olist_products_dataset.csv'               WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');
COPY sellers                        FROM '/data/derived/olist_sellers_dataset.csv'            WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');
COPY geolocation                    FROM '/data/derived/olist_geolocation_dataset.csv'        WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');
COPY product_category_translation   FROM '/data/raw/product_category_name_translation.csv'    WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');

COMMIT;

ANALYZE;
