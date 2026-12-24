"""偏好管理服务。待确认项留在可信的会话上下文。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

import psycopg

from sqlmate.agent.clarify.protocol import ClarificationSlot, option_ids
from sqlmate.orchestration.preference_store import PostgresPreferenceStore, PreferenceOwner

from .demo_identity import DemoCustomerBinding, DemoIdentity
from .session_authorization import AuthorizedQuery, ProtectedSession, QueryPolicy

_PREFERENCE_SLOTS: dict[str, ClarificationSlot] = {
    "time_range": "time_range",
    "amount_basis": "amount_basis",
    "sales_amount": "sales_amount",
}
_PREFERRED_CUSTOMER = "preferred_customer"


@dataclass(frozen=True)
class QueryPreferences:
    values: dict[str, str]
    invalid_keys: frozenset[str] = frozenset()
    failure: Literal["binding_changed", "read_error"] | None = None

    @classmethod
    def from_values(
        cls, values: dict[str, str], binding: DemoCustomerBinding, secondary: str | None = None,
    ) -> "QueryPreferences":
        valid = {key: value for key, value in values.items() if _allowed_value(binding, key, value, secondary)}
        return cls(valid, frozenset(values.keys() - valid.keys()))


@dataclass(frozen=True)
class PendingPreference:
    confirmation_id: str
    session_id: str
    session: ProtectedSession
    key: str
    value: str
    revision: int


class MemoryPreferences:
    def __init__(
        self, identity: DemoIdentity, store: PostgresPreferenceStore,
        *, secondary_for: Callable[[ProtectedSession], str | None] | None = None,
    ) -> None:
        self._identity = identity
        self._store = store
        self._secondary_for = secondary_for

    def propose(
        self,
        token: str | None,
        session_id: str,
        session: ProtectedSession | None,
        key: str,
        value: str,
    ) -> PendingPreference | None:
        """为当前交互生成待确认项。此处只读取偏好版本。"""
        binding = self._identity.verify(token)
        if binding is None or session is None or not session.matches(binding):
            return None
        if not _allowed_value(binding, key, value, self._secondary(session)):
            return None
        revision = self._store.revision(_owner(binding), key)
        return PendingPreference(uuid4().hex, session_id, session, key, value, revision)

    def confirm(
        self,
        token: str | None,
        session_id: str,
        session: ProtectedSession | None,
        pending: PendingPreference | None,
        confirmation_id: str,
    ) -> bool:
        """接受当前会话中仍有效的待确认项及用户确认回传的 ID。"""
        binding = self._identity.verify(token)
        if binding is None or session is None or not session.matches(binding) or pending is None:
            return False
        if (
            pending.session_id != session_id
            or pending.session != session
            or pending.confirmation_id != confirmation_id
            or not _allowed_value(binding, pending.key, pending.value, self._secondary(session))
        ):
            return False
        return self._store.confirm(
            _owner(binding), pending.key, pending.value, pending.confirmation_id, pending.revision
        )

    def view(self, token: str | None) -> dict[str, str] | None:
        binding = self._identity.verify(token)
        if binding is None:
            return None
        principal = ProtectedSession(
            binding.account, binding.owner_id, binding.binding_version, QueryPolicy("customer", False),
        )
        return self._read_binding(binding, self._secondary(principal)).values

    def for_query(self, token: str | None, query: AuthorizedQuery) -> QueryPreferences:
        """每次获准的客户查询读取当前绑定的已确认偏好。"""
        binding = self._identity.verify(token)
        session = query.protected_session
        if (
            query.memory_owner_id is None or binding is None or session is None
            or not session.matches(binding) or query.customer_unique_id != binding.customer_unique_id
        ):
            return QueryPreferences({}, failure="binding_changed")
        try:
            return self._read_binding(binding, self._secondary(session))
        except psycopg.Error:
            return QueryPreferences({}, failure="read_error")

    def _secondary(self, session: ProtectedSession) -> str | None:
        return self._secondary_for(session) if self._secondary_for is not None else None

    def _read_binding(
        self, binding: DemoCustomerBinding, secondary: str | None = None,
    ) -> QueryPreferences:
        return QueryPreferences.from_values(self._store.view(_owner(binding)), binding, secondary)

    def delete(self, token: str | None, key: str) -> bool:
        binding = self._identity.verify(token)
        if binding is None or (key not in _PREFERENCE_SLOTS and key != _PREFERRED_CUSTOMER):
            return False
        self._store.delete(_owner(binding), key)
        return True


def _owner(binding: DemoCustomerBinding) -> PreferenceOwner:
    return binding.owner_id, binding.account, binding.binding_version


def _allowed_value(
    binding: DemoCustomerBinding, key: str, value: str, secondary: str | None = None,
) -> bool:
    if key == _PREFERRED_CUSTOMER:
        return value in (binding.customer_unique_id, secondary)
    slot = _PREFERENCE_SLOTS.get(key)
    return slot is not None and value in option_ids(slot)
