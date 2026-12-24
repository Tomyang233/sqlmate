"""D22 的受保护会话与查询授权决策，供服务端入口调用。"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Literal

from .demo_identity import DemoCustomerBinding, DemoIdentity

QueryScope = Literal["global", "customer"]


@dataclass(frozen=True)
class QueryPolicy:
    """服务端判定的查询范围和敏感性。"""

    scope: str | None
    sensitive: bool | None


@dataclass(frozen=True)
class ProtectedSession:
    """与待恢复会话一起保存在服务端的归属及查询策略。"""

    account: str
    owner_id: str
    binding_version: int
    policy: QueryPolicy

    def matches(self, binding: DemoCustomerBinding) -> bool:
        return (
            self.account == binding.account
            and self.owner_id == binding.owner_id
            and self.binding_version == binding.binding_version
        )


@dataclass(frozen=True)
class DelegatedOrderGrant:
    """仅由隔离验收调用方注入，授权一组固定的合成客户。"""

    principal: ProtectedSession
    secondary_customer_id: str | None

    def __post_init__(self) -> None:
        if self.principal.policy != QueryPolicy("customer", False):
            raise ValueError("隔离订单授权须使用非敏感客户查询策略")
        secondary = self.secondary_customer_id
        if secondary is not None and (
            not re.fullmatch(r"[0-9a-f]{32}", secondary) or secondary == self.principal.owner_id
        ):
            raise ValueError("隔离订单授权缺少合法的第二客户")

    def secondary_for(self, session: ProtectedSession) -> str | None:
        if session == self.principal:
            return self.secondary_customer_id
        return None


@dataclass(frozen=True)
class AuthorizedQuery:
    scope: QueryScope
    customer_unique_id: str | None
    protected_session: ProtectedSession | None
    sensitive: bool

    def same_session_owner(self, current: AuthorizedQuery) -> bool:
        owner = self.protected_session
        current_owner = current.protected_session
        if owner is None:
            return current_owner is None and not self.sensitive and not current.sensitive
        return current_owner is not None and current_owner == replace(owner, policy=current_owner.policy)

    @property
    def memory_owner_id(self) -> str | None:
        if self.scope == "customer" and self.protected_session is not None:
            return self.protected_session.owner_id
        return None


class SessionAuthorization:
    def __init__(self, identity: DemoIdentity) -> None:
        self._identity = identity

    def authorize_query(
        self,
        token: str | None,
        policy: QueryPolicy | None,
        *,
        requested_customer_id: str | None = None,
        sensitive_access_granted: bool = False,
    ) -> AuthorizedQuery | None:
        """新查询。范围、敏感性和独立授权结果均由服务端提供。"""
        binding = self._identity.verify(token)
        return _authorize(
            policy,
            binding,
            requested_customer_id=requested_customer_id,
            sensitive_access_granted=sensitive_access_granted,
        )

    def authorize_resume(
        self,
        token: str | None,
        stored_session: ProtectedSession | None,
        *,
        sensitive_access_granted: bool = False,
    ) -> AuthorizedQuery | None:
        """恢复前重验当前归属，并用服务端存下的策略重新授权。"""
        binding = self._identity.verify(token)
        if stored_session is None or binding is None or not stored_session.matches(binding):
            return None
        return _authorize(
            stored_session.policy, binding, sensitive_access_granted=sensitive_access_granted
        )

    def owns_session(self, token: str | None, stored_session: ProtectedSession | None) -> bool:
        binding = self._identity.verify(token)
        return stored_session is not None and binding is not None and stored_session.matches(binding)


def _authorize(
    policy: QueryPolicy | None,
    binding: DemoCustomerBinding | None,
    *,
    sensitive_access_granted: bool,
    requested_customer_id: str | None = None,
) -> AuthorizedQuery | None:
    if policy is None or not isinstance(policy.sensitive, bool):
        return None
    if policy.sensitive and sensitive_access_granted is not True:
        return None

    customer_id = None
    scope = policy.scope
    if scope == "customer":
        if binding is None:
            return None
        customer_id = binding.customer_unique_id
    elif scope != "global":
        return None
    if requested_customer_id is not None and requested_customer_id != customer_id:
        return None

    session = None
    if binding is not None:
        session = ProtectedSession(binding.account, binding.owner_id, binding.binding_version, policy)
    return AuthorizedQuery(scope, customer_id, session, policy.sensitive)
