"""OLIST schema 描述与 prompt 渲染。

字段名保持与数据库一致；少量易错点（如 lenght 拼写、customer_id 语义）
直接写进注释，减少模型猜错。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    description: str = ""


@dataclass(frozen=True)
class Table:
    name: str
    description: str
    columns: tuple[Column, ...]
    primary_key: str
    foreign_keys: tuple[str, ...] = ()


TABLES: tuple[Table, ...] = (
    Table(
        name="customers",
        description="客户表，customer_id 按订单生成，customer_unique_id 才是真实客户",
        primary_key="customer_id",
        columns=(
            Column("customer_id", "text", "订单级客户标识"),
            Column("customer_unique_id", "text", "真实客户标识，可用于复购分析"),
            Column("customer_zip_code_prefix", "varchar(5)", "邮编前缀"),
            Column("customer_city", "text", "城市，已归一化为小写 ASCII、无重音（如 sao paulo）"),
            Column("customer_state", "varchar(2)", "州缩写"),
        ),
    ),
    Table(
        name="orders",
        description="订单主表，一行一个订单",
        primary_key="order_id",
        foreign_keys=("customer_id -> customers.customer_id",),
        columns=(
            Column("order_id", "text", "订单标识"),
            Column("customer_id", "text", "关联 customers.customer_id"),
            Column("order_status", "text", "canceled/invoiced/processing/shipped/delivered 等"),
            Column("order_purchase_timestamp", "timestamp", "下单时间"),
            Column("order_approved_at", "timestamp", "审核通过时间，可能为空"),
            Column("order_delivered_carrier_date", "timestamp", "交付物流时间，可能为空"),
            Column("order_delivered_customer_date", "timestamp", "客户签收时间，可能为空"),
            Column("order_estimated_delivery_date", "timestamp", "预计送达时间"),
        ),
    ),
    Table(
        name="order_items",
        description="订单明细，一行一个商品；一个订单可有多行、多个卖家",
        primary_key="(order_id, order_item_id)",
        foreign_keys=(
            "order_id -> orders.order_id",
            "product_id -> products.product_id",
            "seller_id -> sellers.seller_id",
        ),
        columns=(
            Column("order_id", "text", "关联 orders.order_id"),
            Column("order_item_id", "integer", "订单内商品序号"),
            Column("product_id", "text", "关联 products.product_id"),
            Column("seller_id", "text", "关联 sellers.seller_id"),
            Column("shipping_limit_date", "timestamp", "卖家发货截止时间"),
            Column("price", "numeric(10,2)", "商品单价"),
            Column("freight_value", "numeric(10,2)", "运费"),
        ),
    ),
    Table(
        name="order_payments",
        description="支付表，一个订单可有多笔支付",
        primary_key="(order_id, payment_sequential)",
        foreign_keys=("order_id -> orders.order_id",),
        columns=(
            Column("order_id", "text", "关联 orders.order_id"),
            Column("payment_sequential", "integer", "同一订单内的支付序号"),
            Column("payment_type", "text", "credit_card/boleto/voucher/debit_card 等"),
            Column("payment_installments", "integer", "分期数"),
            Column("payment_value", "numeric(10,2)", "该笔支付金额"),
        ),
    ),
    Table(
        name="order_reviews",
        description="评价表；review_id 不唯一，主键为 (review_id, order_id)",
        primary_key="(review_id, order_id)",
        foreign_keys=("order_id -> orders.order_id",),
        columns=(
            Column("review_id", "text", "评价标识，可能重复"),
            Column("order_id", "text", "关联 orders.order_id"),
            Column("review_score", "integer", "评分 1-5"),
            Column("review_comment_title", "text", "评论标题，可能为空"),
            Column("review_comment_message", "text", "评论正文，可能为空"),
            Column("review_creation_date", "timestamp", "评价创建时间"),
            Column("review_answer_timestamp", "timestamp", "评价回复时间"),
        ),
    ),
    Table(
        name="products",
        description="商品表；product_name_lenght / product_description_lenght 是源数据拼写，不是 length",
        primary_key="product_id",
        columns=(
            Column("product_id", "text", "商品标识"),
            Column("product_category_name", "text", "品类名（葡萄牙语），可能为空"),
            Column("product_name_lenght", "integer", "商品名称长度（源数据拼写 lenght）"),
            Column("product_description_lenght", "integer", "描述长度（源数据拼写 lenght）"),
            Column("product_photos_qty", "integer", "图片数量"),
            Column("product_weight_g", "integer", "重量（克）"),
            Column("product_length_cm", "integer", "长度（厘米）"),
            Column("product_height_cm", "integer", "高度（厘米）"),
            Column("product_width_cm", "integer", "宽度（厘米）"),
        ),
    ),
    Table(
        name="sellers",
        description="卖家表",
        primary_key="seller_id",
        columns=(
            Column("seller_id", "text", "卖家标识"),
            Column("seller_zip_code_prefix", "varchar(5)", "邮编前缀"),
            Column("seller_city", "text", "城市，已归一化为小写 ASCII、无重音（如 sao paulo）"),
            Column("seller_state", "varchar(2)", "州缩写"),
        ),
    ),
    Table(
        name="geolocation",
        description="邮编前缀到经纬度的映射；同一邮编前缀有多行，统计前需先去重/聚合",
        primary_key="无",
        columns=(
            Column("geolocation_zip_code_prefix", "varchar(5)", "邮编前缀"),
            Column("geolocation_lat", "double precision", "纬度"),
            Column("geolocation_lng", "double precision", "经度"),
            Column("geolocation_city", "text", "城市，已归一化为小写 ASCII、无重音（如 sao paulo）"),
            Column("geolocation_state", "varchar(2)", "州缩写"),
        ),
    ),
    Table(
        name="product_category_translation",
        description="品类葡语到英语的翻译字典；有 2 个品类在商品表中缺失翻译",
        primary_key="product_category_name",
        columns=(
            Column("product_category_name", "text", "葡语品类名"),
            Column("product_category_name_english", "text", "英语品类名"),
        ),
    ),
)

SCHEMA_NOTES = """\
补充说明：
- orders.customer_id 关联 customers.customer_id；统计"客户数"时注意 customer_id 按订单生成，真实客户应使用 customer_unique_id。
- 金额相关：order_items.price 是商品单价，order_items.freight_value 是运费，order_payments.payment_value 是支付金额。
- order_reviews 的 review_id 可能对应多个 order_id，统计评价数时按行计数即可。
- 城市字段已归一化为小写 ASCII、无重音（如 sao paulo）；州缩写保持大写两位（如 SP）。
  筛选城市时请使用该形式。
- geolocation 一邮编多行，按邮编聚合后再 join，避免行数膨胀。
- 时间字段均为 timestamp，可按年/月/日过滤或 date_trunc 聚合。
"""


def render_schema() -> str:
    """渲染成适合放进 prompt 的 schema 文本。"""
    lines: list[str] = []
    for table in TABLES:
        lines.append(f"TABLE {table.name} -- {table.description}")
        for column in table.columns:
            desc = f"  -- {column.description}" if column.description else ""
            lines.append(f"  {column.name} {column.type}{desc}")
        lines.append(f"  PRIMARY KEY: {table.primary_key}")
        for fk in table.foreign_keys:
            lines.append(f"  FOREIGN KEY: {fk}")
        lines.append("")
    lines.append(SCHEMA_NOTES.strip())
    return "\n".join(lines)
