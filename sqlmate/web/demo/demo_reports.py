"""D22 演示查询白名单。HTTP 输入从不参与 SQL 拼接。"""

from __future__ import annotations

from dataclasses import dataclass, replace

from sqlmate.execution.sandbox import SandboxResult, execute_sql
from sqlmate.agent.memory_trace import MemoryDecision, PreferenceCategory
from sqlmate.settings import Settings

from ..sessions.session import PendingClarification
from .memory_preferences import QueryPreferences
from .session_authorization import AuthorizedQuery, DelegatedOrderGrant, QueryPolicy

_POPULAR_PRODUCTS_SQL = """
WITH anchor AS (
    SELECT max(order_purchase_timestamp) AS latest FROM public.orders
)
SELECT item.product_id, count(*) AS units_sold
FROM public.order_items AS item
JOIN public.orders AS orders ON orders.order_id = item.order_id
CROSS JOIN anchor
WHERE orders.order_purchase_timestamp >= anchor.latest - INTERVAL '30 days'
  AND orders.order_purchase_timestamp <= anchor.latest
GROUP BY item.product_id
ORDER BY units_sold DESC, item.product_id
LIMIT 10
"""

_OWN_ORDERS_SQL = """
WITH owned_orders AS (
    SELECT orders.order_id, orders.order_status, orders.order_purchase_timestamp
    FROM public.orders AS orders
    JOIN public.customers AS customer ON customer.customer_id = orders.customer_id
    WHERE customer.customer_unique_id = %(owner_id)s
)
SELECT order_id, order_status, order_purchase_timestamp
FROM owned_orders
WHERE NOT %(rolling)s OR order_purchase_timestamp >= (
    SELECT max(order_purchase_timestamp) - INTERVAL '30 days' FROM owned_orders
)
ORDER BY order_purchase_timestamp DESC NULLS LAST, order_id
"""

_ORDER_WINDOW = PendingClarification(
    "time_range", "要查看哪个范围的本人订单？",
    [
        {"id": "all", "label": "全部订单", "interpretation": "查看本人全部订单"},
        {"id": "rolling_30d", "label": "最近 30 天", "interpretation": "截至本人最近一笔订单"},
    ],
    "all", None,
)


@dataclass(frozen=True)
class DemoReport:
    id: str
    label: str
    policy: QueryPolicy
    sql: str
    clarification: PendingClarification | None = None
    preference_category: PreferenceCategory | None = None
    customer_choices: tuple[tuple[str, str], ...] = ()

    def candidate_ref(self, answer: str | None) -> int:
        if self.clarification is None and answer is None:
            return 1
        if self.clarification is not None:
            for ref, option in enumerate(self.clarification.options, start=1):
                if option["id"] == answer:
                    return ref
        raise ValueError("未选择有效的查询候选")

    def execute(self, settings: Settings, query: AuthorizedQuery, answer: str | None) -> SandboxResult:
        if self.policy != QueryPolicy(query.scope, query.sensitive):
            raise ValueError("查询模板与授权范围不一致")
        params = None
        if self.customer_choices:
            target = dict(self.customer_choices).get(answer) if answer is not None else None
            if target is None or query.memory_owner_id != self.customer_choices[0][1]:
                raise ValueError("隔离订单查询缺少获授权的客户选项")
            params = {"owner_id": target, "rolling": False}
        elif query.scope == "customer":
            if query.customer_unique_id is None or answer not in ("all", "rolling_30d"):
                raise ValueError("本人订单查询缺少受信身份或时间选项")
            params = {"owner_id": query.customer_unique_id, "rolling": answer == "rolling_30d"}
        return execute_sql(
            self.sql, dsn=settings.sqlmate_dsn, max_rows=settings.web_sandbox_max_rows,
            statement_timeout_ms=settings.web_sandbox_timeout_ms, params=params,
        )


_REPORTS = {
    "popular_products": DemoReport("popular_products", "近一月热销商品", QueryPolicy("global", False), _POPULAR_PRODUCTS_SQL),
    "own_orders": DemoReport(
        "own_orders", "本人订单", QueryPolicy("customer", False), _OWN_ORDERS_SQL,
        clarification=_ORDER_WINDOW, preference_category="time_range",
    ),
}


@dataclass(frozen=True)
class DemoRequest:
    report: DemoReport
    explicit_option_id: str | None = None
    allow_memory_default: bool = False

    def uses_preferences(self, *, enabled: bool, eligible: bool) -> bool:
        return (
            enabled and eligible and self.report.preference_category is not None
            and self.explicit_option_id is None
        )

    def resolve(
        self, preferences: QueryPreferences, *, enabled: bool, eligible: bool,
    ) -> tuple[str | None, PendingClarification | None, MemoryDecision]:
        pending = self.report.clarification
        category = self.report.preference_category
        fallback = pending if self.explicit_option_id is None else None
        if not enabled:
            return self.explicit_option_id, fallback, MemoryDecision(category, "skipped", "disabled", None)
        if not eligible or category is None or pending is None:
            return self.explicit_option_id, fallback, MemoryDecision(category, "skipped", "scope_ineligible", None)
        if self.explicit_option_id is not None:
            return self.explicit_option_id, None, MemoryDecision(category, "skipped", "explicit_option", None)
        if preferences.failure is not None:
            return None, pending, MemoryDecision(category, "fallback", preferences.failure, None)
        if category in preferences.invalid_keys:
            return None, pending, MemoryDecision(category, "fallback", "invalid_value", False)

        preferred = preferences.values.get(category)
        if preferred is None:
            return None, pending, MemoryDecision(category, "miss", "missing", False)
        if self.report.customer_choices:
            preferred = next((option for option, customer in self.report.customer_choices if customer == preferred), None)
        if not any(option["id"] == preferred for option in pending.options):
            return None, pending, MemoryDecision(category, "fallback", "option_unavailable", True)
        if self.allow_memory_default:
            return preferred, None, MemoryDecision(category, "adopted", "default_applied", True)
        options = sorted(pending.options, key=lambda option: option["id"] != preferred)
        return None, replace(pending, options=options), MemoryDecision(category, "ranked", "confirmation_required", True)


def find_request(question: str) -> DemoRequest | None:
    label = question.strip().rstrip("?？。")
    report = next((report for report in _REPORTS.values() if report.label == label), None)
    if report is not None:
        return DemoRequest(report)

    own_orders = _REPORTS["own_orders"]
    if label == "本人订单（可用默认时间范围）":
        return DemoRequest(own_orders, allow_memory_default=True)
    if label == "本人订单（全部订单）":
        return DemoRequest(own_orders, explicit_option_id="all")
    if label == "本人订单（最近30天）":
        return DemoRequest(own_orders, explicit_option_id="rolling_30d")
    return None


def stored_report(report_id: str) -> DemoReport | None:
    return _REPORTS.get(report_id)


_DELEGATED_LABEL = "隔离验收客户订单"
DELEGATED_ORDER_POLICY = QueryPolicy("customer", False)
_DELEGATED_REPORTS = ("delegated_orders_primary", "delegated_orders_pair")
_DELEGATED_FORMS = {
    _DELEGATED_LABEL: (False, None),
    f"{_DELEGATED_LABEL}（允许默认客户）": (True, None),
    f"{_DELEGATED_LABEL}（客户 A）": (False, "primary"),
    f"{_DELEGATED_LABEL}（客户 B）": (False, "secondary"),
}


def delegated_request(question: str) -> tuple[bool, str | None] | None:
    return _DELEGATED_FORMS.get(question.strip().rstrip("?？。"))


def is_delegated_report(report_id: str) -> bool:
    return report_id in _DELEGATED_REPORTS


def delegated_report(
    grant: DelegatedOrderGrant, query: AuthorizedQuery, *, stored_id: str | None = None,
) -> DemoReport | None:
    if query.protected_session != grant.principal or query.memory_owner_id != grant.principal.owner_id:
        return None
    pairs = [("primary", grant.principal.owner_id)]
    options = [{"id": "primary", "label": "客户 A", "interpretation": "查看客户 A 的订单"}]
    if stored_id != _DELEGATED_REPORTS[0] and grant.secondary_customer_id is not None:
        pairs.append(("secondary", grant.secondary_customer_id))
        options.append({"id": "secondary", "label": "客户 B", "interpretation": "查看客户 B 的订单"})
    pending = PendingClarification("customer", "要查看哪个客户的订单？", options, "primary", None)
    return DemoReport(
        _DELEGATED_REPORTS[len(pairs) - 1], _DELEGATED_LABEL, DELEGATED_ORDER_POLICY, _OWN_ORDERS_SQL,
        clarification=pending, preference_category="preferred_customer", customer_choices=tuple(pairs),
    )
