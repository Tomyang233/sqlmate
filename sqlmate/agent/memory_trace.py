"""可共享的 Memory 决策字段，只包含类型化的原因与引用。"""

from dataclasses import dataclass, replace
from typing import Literal

MEMORY_CONTRACT_VERSION = 1

PreferenceCategory = Literal["time_range", "amount_basis", "sales_amount", "preferred_customer"]
DecisionStatus = Literal["skipped", "miss", "fallback", "adopted", "ranked", "overridden"]
DecisionReason = Literal[
    "disabled", "scope_ineligible", "explicit_option", "missing", "read_error",
    "binding_changed", "invalid_value", "option_unavailable", "default_applied",
    "confirmation_required", "clarification_override",
]


@dataclass(frozen=True)
class MemoryDecision:
    category: PreferenceCategory | None
    status: DecisionStatus
    reason: DecisionReason
    hit: bool | None

    def after_clarification(
        self, suggested_ref: int | None, final_ref: int | None,
    ) -> "MemoryDecision":
        if (
            self.status == "ranked" and suggested_ref is not None
            and final_ref is not None and final_ref != suggested_ref
        ):
            return replace(self, status="overridden", reason="clarification_override")
        return self


def memory_run_config(*, enabled: bool = False, snapshot_version: int | None = None) -> dict[str, bool | int | None]:
    return {
        "enabled": enabled,
        "contract_version": MEMORY_CONTRACT_VERSION,
        "snapshot_version": snapshot_version,
    }
