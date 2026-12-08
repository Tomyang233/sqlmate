-- OLIST 9 张表结构
-- 说明：字段名保持与原始 CSV 一致（产品表沿用源数据的 lenght 拼写）
-- 本文件只建表，不建外键；外键和索引在 03_indexes.sql 中导入完成后创建
-- 城市列由 scripts/normalize_olist.py 归一化为小写 ASCII，并用 COLLATE "C" 固定排序

CREATE TABLE customers (
    customer_id              text PRIMARY KEY,
    customer_unique_id       text NOT NULL,
    customer_zip_code_prefix varchar(5),
    customer_city            text COLLATE "C"
        CONSTRAINT customers_city_ascii CHECK (
            customer_city IS NULL OR customer_city ~ '^[a-z0-9'' -]+$'
        ),
    customer_state           varchar(2)
);

CREATE TABLE orders (
    order_id                       text PRIMARY KEY,
    customer_id                    text NOT NULL,
    order_status                   text,
    order_purchase_timestamp       timestamp,
    order_approved_at              timestamp,
    order_delivered_carrier_date   timestamp,
    order_delivered_customer_date  timestamp,
    order_estimated_delivery_date  timestamp
);

CREATE TABLE order_items (
    order_id            text NOT NULL,
    order_item_id       integer NOT NULL,
    product_id          text NOT NULL,
    seller_id           text NOT NULL,
    shipping_limit_date timestamp,
    price               numeric(10, 2),
    freight_value       numeric(10, 2),
    PRIMARY KEY (order_id, order_item_id)
);

CREATE TABLE order_payments (
    order_id             text NOT NULL,
    payment_sequential   integer NOT NULL,
    payment_type         text,
    payment_installments integer,
    payment_value        numeric(10, 2),
    PRIMARY KEY (order_id, payment_sequential)
);

-- review_id 在源数据中不唯一（同一 review_id 可对应多个 order_id），
-- 因此主键使用 (review_id, order_id)
CREATE TABLE order_reviews (
    review_id              text NOT NULL,
    order_id               text NOT NULL,
    review_score           integer,
    review_comment_title   text,
    review_comment_message text,
    review_creation_date   timestamp,
    review_answer_timestamp timestamp,
    PRIMARY KEY (review_id, order_id)
);

CREATE TABLE products (
    product_id                 text PRIMARY KEY,
    product_category_name      text,
    product_name_lenght        integer,
    product_description_lenght integer,
    product_photos_qty         integer,
    product_weight_g           integer,
    product_length_cm          integer,
    product_height_cm          integer,
    product_width_cm           integer
);

CREATE TABLE sellers (
    seller_id              text PRIMARY KEY,
    seller_zip_code_prefix varchar(5),
    seller_city            text COLLATE "C"
        CONSTRAINT sellers_city_ascii CHECK (
            seller_city IS NULL OR seller_city ~ '^[a-z0-9'' -]+$'
        ),
    seller_state           varchar(2)
);

-- 同一个邮编前缀有多条经纬度记录，无自然主键
CREATE TABLE geolocation (
    geolocation_zip_code_prefix varchar(5),
    geolocation_lat             double precision,
    geolocation_lng             double precision,
    geolocation_city            text COLLATE "C"
        CONSTRAINT geolocation_city_ascii CHECK (
            geolocation_city IS NULL OR geolocation_city ~ '^[a-z0-9'' -]+$'
        ),
    geolocation_state           varchar(2)
);

CREATE TABLE product_category_translation (
    product_category_name         text PRIMARY KEY,
    product_category_name_english text
);
