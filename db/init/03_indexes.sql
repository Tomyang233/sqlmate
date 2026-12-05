-- 导入完成后再建索引和外键（先建外键再导入会非常慢）
\set ON_ERROR_STOP on

CREATE INDEX idx_orders_customer_id        ON orders (customer_id);
CREATE INDEX idx_orders_purchase_ts        ON orders (order_purchase_timestamp);
CREATE INDEX idx_items_order_id            ON order_items (order_id);
CREATE INDEX idx_items_product_id          ON order_items (product_id);
CREATE INDEX idx_items_seller_id           ON order_items (seller_id);
CREATE INDEX idx_payments_order_id         ON order_payments (order_id);
CREATE INDEX idx_reviews_order_id          ON order_reviews (order_id);
CREATE INDEX idx_products_category         ON products (product_category_name);
CREATE INDEX idx_customers_zip             ON customers (customer_zip_code_prefix);
CREATE INDEX idx_sellers_zip               ON sellers (seller_zip_code_prefix);
CREATE INDEX idx_geolocation_zip           ON geolocation (geolocation_zip_code_prefix);

ALTER TABLE orders
    ADD CONSTRAINT fk_orders_customer
    FOREIGN KEY (customer_id) REFERENCES customers (customer_id);

ALTER TABLE order_items
    ADD CONSTRAINT fk_items_order
    FOREIGN KEY (order_id) REFERENCES orders (order_id);

ALTER TABLE order_items
    ADD CONSTRAINT fk_items_product
    FOREIGN KEY (product_id) REFERENCES products (product_id);

ALTER TABLE order_items
    ADD CONSTRAINT fk_items_seller
    FOREIGN KEY (seller_id) REFERENCES sellers (seller_id);

ALTER TABLE order_payments
    ADD CONSTRAINT fk_payments_order
    FOREIGN KEY (order_id) REFERENCES orders (order_id);

ALTER TABLE order_reviews
    ADD CONSTRAINT fk_reviews_order
    FOREIGN KEY (order_id) REFERENCES orders (order_id);

-- 注意：products.product_category_name -> product_category_translation 不建外键。
-- 源数据有 2 个品类不在翻译表中（pc_gamer、portateis_cozinha_e_preparadores_de_alimentos），
-- 建外键会直接失败。品类关联用 LEFT JOIN 处理。

ANALYZE;
