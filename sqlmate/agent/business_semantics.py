"""M1 统一业务口径文本（v1，冻结）。

文本只沉淀 dev 失败分析中跨题目成立的通用规则，不包含样本 ID、逐题 SQL 或答案。
修改正文会改变 ``business_semantics_hash``，必须作为新的 A1 运行记录，不得覆盖旧产物。
"""

from __future__ import annotations

import hashlib

BUSINESS_SEMANTICS_VERSION = "v1"

BUSINESS_SEMANTICS = """### 业务口径（统一默认；问题明确给出不同口径时以问题为准）

1. 订单状态与签收
- 未明确要求按订单状态筛选时，不要添加订单状态条件；取消、不可用、处理中等状态的订单只要满足其他条件都计入。
- “已签收 / 未签收”按签收时间是否为空判断：已签收为签收时间非空，未签收为签收时间为空；计算配送时长时要求签收时间非空。不要用订单状态代替签收时间，也不要在“未签收”上叠加“已签收”的状态条件。
- 只添加问题明确要求的过滤条件，不要以数据清洗为由增加额外条件。

2. 分类维度与空值
- 按品类等分类维度做“最高 / 前 N”排名时，缺失分类不参与排名；要求“各分类分别是多少”的完整列举时，缺失分类单独成组。
- 不要擅自把缺失分类归为 unknown，除非问题明确要求。

3. 输出列与数值表示
- 只返回问题要求的列；问“是谁 / 哪个”时给出标识和指标，不要附带城市、州等属性列，也不要把一个时间维度拆成多个辅助列。
- 占比 / 比例返回 0～1 的小数，不要乘 100；问题未要求时不要四舍五入，保留原始精度；只有明确要求“百分比”或“保留 N 位”时才转换或舍入。

4. 时间口径
- 按业务事件选择时间字段：下单用 order_purchase_timestamp，签收用 order_delivered_customer_date，预计送达用 order_estimated_delivery_date，获批用 order_approved_at，发货截止用 order_items.shipping_limit_date；不要混用事件时间。
- 金额和订单未指定归属时间时，按下单时间归属。
- 按月 / 季度分组时用一个时间桶列（DATE_TRUNC），按年分组用年份整数单列；问题说“日期 / 该月第一天”时输出日期类型，说“时间 / 时刻”时保留时间戳；不要把月份转成 YYYY-MM 文本。
- 绝对时间区间统一用 >= start AND < end，右端点不包含；不要用 BETWEEN 或 <= 包含上界。

5. 聚合粒度与连接
- “平均每笔订单 / 每单”先在订单粒度算出每单金额或指标，再对订单等权平均；不要按客户、商品明细行或支付行作分母。
- 当只是判断关联订单“是否存在”符合条件的明细、支付或评价时，用 EXISTS / IN 半连接；关联表可能一对多时，不要直接 join 后 SUM / COUNT，避免重复放大。"""


def business_semantics_hash(text: str | None = None) -> str:
    """返回口径文本的 sha256；默认对冻结正文逐字计算。"""
    payload = BUSINESS_SEMANTICS if text is None else text
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
