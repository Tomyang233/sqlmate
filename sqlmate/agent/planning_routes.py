"""按在线问题和已确认口径选择生成前的必做探查。"""

import re
from collections.abc import Callable
from dataclasses import dataclass

PROBE_ROUTE_VERSION = "1"
MAX_REQUIRED_PROBES = 3


@dataclass(frozen=True)
class ProbeSpec:
    name: str
    table: str
    column: str
    limit: int


@dataclass(frozen=True)
class RouteRule:
    rule_id: str
    version: str
    match: Callable[[str, str], bool]
    probes: tuple[ProbeSpec, ...]
    rationale: str


@dataclass(frozen=True)
class ProbePlan:
    required: tuple[ProbeSpec, ...]
    rule_ids: tuple[str, ...]
    version: str


_PRODUCT_CATEGORY = r"(?:(?:商品)?品类|商品(?:类别|分类))"
_CATEGORY_GROUP = re.compile(
    rf"(?:按(?:照)?|(?:每|各)(?:个|种)?|不同|所有|列出|分组(?:为|按)?)\s*{_PRODUCT_CATEGORY}"
    rf"|{_PRODUCT_CATEGORY}(?:分别|分组|排行|排名|分布|汇总)"
)
_NULL_CATEGORY = (
    r"(?:空(?:白|值)?(?:商品)?(?:品类|类别|分类)"
    r"|(?:无|缺失|没有|未填写)(?:商品)?(?:品类|类别|分类)"
    r"|(?:品类|类别|分类)(?:为|是)?\s*(?:空(?:值|白)?|NULL))"
)
_NULL_POLICY = re.compile(
    r"(?<!是否)(?<!要不要)(?<!需不需要)"
    r"(?:包含|包括|保留|计入|纳入|排除|过滤(?:掉)?|去掉|剔除|不计(?:入|算)?|忽略|只统计)"
    rf"\s*{_NULL_CATEGORY}"
    rf"|{_NULL_CATEGORY}[^，。；！？\n]{{0,12}}(?:单列|单独|归(?:入|为)|算作|记为|参与统计|排除|忽略|保留|过滤|不计"
    r"|(?:按|作为)(?:未知|未分类|其他|unknown))"
    r"|(?:仅|只)(?:统计|保留|包含)?\s*(?:有(?:明确)?(?:商品)?(?:品类|类别|分类)|非空(?:品类|类别|分类))"
    r"|\bproduct_category_name\b[\"']?\s+IS\s+(?:NOT\s+)?NULL\b",
    re.I,
)
_CONFIRMED_NULL = re.compile(r"\b(?:exclude_null|include_unknown)\b|排除\s*NULL|归入\s*unknown", re.I)

_DATE_OUTPUT = re.compile(
    r"(?:按(?:照)?|逐|每(?:个)?)(?:天|日(?:期)?|周|月(?:份)?|季度|季|年(?:份)?)"
    r"|按(?:照)?(?:下单|购买|签收|送达|获批|发货)(?:的)?(?:天|日(?:期)?|周|月(?:份)?|季度|年(?:份)?)"
    r"|哪几?(?:天|日|周|月|季度|年)|(?:每日|每周|每月|每季|每年)"
    r"|(?:输出|展示|列出|返回|显示)[^，。；！？\n]{0,12}(?:日期|年月|时间戳)"
)
_DATE_FORMAT = re.compile(
    r"(?<![A-Za-z0-9])(?:YYYY[-/.年]?MM(?:[-/.月]?DD日?)?|DD[-/.]MM[-/.]YYYY|MM[-/.]DD[-/.]YYYY)(?![A-Za-z0-9])"
    r"|(?:格式(?:为|是|[:：])?|形如)\s*[「“\"']?\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}"
    r"|::\s*(?:date|timestamp)\b|\b(?:date|timestamp)\s*类型|PostgreSQL\s+(?:date|timestamp)\b"
    r"|(?:日期|时间)(?:输出|展示)?(?:格式|类型)(?:\s*(?:为|用|是|：|:|采用))\s*[^，。；！？\n]+"
    r"|(?:日期|时间)(?:列)?(?:输出|返回|转)?\s*(?:用|为|成|采用)\s*(?:date|timestamp)(?![a-zA-Z0-9_])"
    r"|(?:只|仅)(?:需要|保留|输出|展示|显示|返回)?\s*(?:年月日|日期)(?!范围)"
    r"|(?:输出|展示|返回|保留|使用|要求|转为|转换为)\s*(?:完整)?时间戳"
    r"|(?:不(?:要|含|带|保留)|无需)\s*(?:时分秒|时间戳|时间部分)",
    re.I,
)
_PURCHASE = re.compile(r"下单|购买|订单(?:创建|提交)|order_purchase_timestamp", re.I)
_ORDER_ACTIVITY = re.compile(r"订单|销售(?:额|量)?|销量|营收|成交")
_ESTIMATED_DELIVERY = re.compile(r"(?:预计|预估|承诺)(?:的)?(?:送达|到货|交付)|order_estimated_delivery_date", re.I)
_DELIVERY = re.compile(r"签收|送达|到货|order_delivered_customer_date", re.I)
_APPROVAL = re.compile(r"获批|审核通过|审批通过|订单批准|order_approved_at", re.I)
_SHIPPING = re.compile(r"交(?:付|给)物流|交给承运商|实际发货|order_delivered_carrier_date", re.I)
_SHIP_DEADLINE = re.compile(r"发货(?:截止|期限)|shipping_limit_date", re.I)


def _category_group(question: str, clarification: str) -> bool:
    text = f"{question}\n{clarification}"
    return bool(_CATEGORY_GROUP.search(text)) and not (
        _NULL_POLICY.search(text) or _CONFIRMED_NULL.search(clarification)
    )


def _date_output(event: re.Pattern[str], *, exclude: re.Pattern[str] | None = None) -> Callable[[str, str], bool]:
    def match(question: str, clarification: str) -> bool:
        text = f"{question}\n{clarification}"
        if not _DATE_OUTPUT.search(text) or _DATE_FORMAT.search(text):
            return False
        return bool(event.search(exclude.sub("", text) if exclude else text))

    return match


_DATE_EVENTS = (
    ("purchase_date", _PURCHASE, None, "orders", "order_purchase_timestamp"),
    ("delivery_date", _DELIVERY, _ESTIMATED_DELIVERY, "orders", "order_delivered_customer_date"),
    ("estimated_delivery_date", _ESTIMATED_DELIVERY, None, "orders", "order_estimated_delivery_date"),
    ("approval_date", _APPROVAL, None, "orders", "order_approved_at"),
    ("shipping_date", _SHIPPING, None, "orders", "order_delivered_carrier_date"),
    ("shipping_deadline", _SHIP_DEADLINE, None, "order_items", "shipping_limit_date"),
)
_EXPLICIT_EVENTS = re.compile("|".join(event.pattern for _, event, _, _, _ in _DATE_EVENTS), re.I)
_order_activity_output = _date_output(_ORDER_ACTIVITY)


def _order_activity_date(question: str, clarification: str) -> bool:
    return not _EXPLICIT_EVENTS.search(f"{question}\n{clarification}") and _order_activity_output(
        question, clarification,
    )

ROUTE_RULES = (
    RouteRule("category_null_policy", "1", _category_group,
              (ProbeSpec("sample_values", "products", "product_category_name", 10),),
              "按品类统计且空品类处理未明确时，观察品类列的存储值。"),
    *(RouteRule(rule_id, "1", _date_output(event, exclude=exclude),
                (ProbeSpec("sample_values", table, column, 10),),
                "按日期展示或聚合且输出格式未明确时，观察对应业务事件的时间列。")
      for rule_id, event, exclude, table, column in _DATE_EVENTS),
    RouteRule("order_activity_date", "1", _order_activity_date,
              (ProbeSpec("sample_values", "orders", "order_purchase_timestamp", 10),),
              "按日期统计订单或销售且未指定事件时，观察下单时间列。"),
)


def build_probe_plan(question: str, clarification: str | None = None) -> ProbePlan:
    """按规则顺序保留首个探查参数，记录实际贡献了探查的规则。"""
    required: dict[tuple[str, str, str], ProbeSpec] = {}
    rule_ids = []
    for rule in ROUTE_RULES:
        if not rule.match(question, clarification or ""):
            continue
        before = len(required)
        for probe in rule.probes:
            required.setdefault((probe.name, probe.table, probe.column), probe)
            if len(required) == MAX_REQUIRED_PROBES:
                break
        if len(required) > before:
            rule_ids.append(rule.rule_id)
        if len(required) == MAX_REQUIRED_PROBES:
            break
    return ProbePlan(tuple(required.values()), tuple(rule_ids), PROBE_ROUTE_VERSION)
