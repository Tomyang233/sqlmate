"""Ground protocol options in compatible, actually injected business definitions."""

from dataclasses import replace
from typing import Any

from .protocol import ClarificationQuestion

_OPTION_ENTRIES = {
    "amount_basis": {
        "item_price": ("metric.merchandise-amount",),
        "payment_value": ("metric.payment-amount",),
    },
    "sales_amount": {
        "goods_only": ("metric.merchandise-amount",),
        "with_freight": ("metric.merchandise-amount", "metric.freight-amount"),
    },
}


def ground_options(
    question: ClarificationQuestion, knowledge: dict[str, Any] | None
) -> ClarificationQuestion:
    entries = _OPTION_ENTRIES.get(question.slot)
    if not entries or not knowledge:
        return question

    injected = {ref.rsplit("@", 1)[0]: ref for ref in knowledge["injected"]}
    options = []
    for option in question.options:
        required = entries[option.id]
        if not all(entry in injected for entry in required):
            return question
        options.append(replace(option, sources=tuple(injected[entry] for entry in required)))
    return replace(question, options=tuple(options))
