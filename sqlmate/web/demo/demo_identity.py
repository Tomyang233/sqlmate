"""签发并验证受控演示身份，按当前维护者配置解析客户归属。"""

from __future__ import annotations

import hmac
from pathlib import Path
from time import time

from pydantic import BaseModel, ConfigDict, Field, PositiveInt

_TOKEN_CONTEXT = "sqlmate-demo-v1"
_TOKEN_TTL_SECONDS = 15 * 60


class DemoCustomerBinding(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    account: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    customer_unique_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    binding_version: PositiveInt = Field(le=2**63 - 1)
    enabled: bool

    @property
    def owner_id(self) -> str:
        return self.customer_unique_id


class _DemoCustomer(BaseModel):
    account: str
    customer_unique_id: str


class _DemoCustomerPool(BaseModel):
    customers: list[_DemoCustomer]


class _BindingConfig(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    schema_version: int
    bindings: list[DemoCustomerBinding]


def load_demo_bindings(
    path: Path, customer_pool_path: Path
) -> dict[str, DemoCustomerBinding]:
    """读取一份完整配置，拒绝未知账号、非池内客户及一对一冲突。"""
    config = _BindingConfig.model_validate_json(path.read_bytes())
    if config.schema_version != 1:
        raise ValueError("不支持的演示绑定配置版本")
    pool = _DemoCustomerPool.model_validate_json(customer_pool_path.read_bytes())
    known_accounts = {customer.account for customer in pool.customers}
    known_customers = {customer.customer_unique_id for customer in pool.customers}

    accounts: set[str] = set()
    active_customers: set[str] = set()
    active_bindings: dict[str, DemoCustomerBinding] = {}
    for binding in config.bindings:
        if binding.account not in known_accounts or binding.customer_unique_id not in known_customers:
            raise ValueError("演示绑定包含池外账号或客户")
        if binding.account in accounts:
            raise ValueError("演示绑定存在重复账号")
        accounts.add(binding.account)
        if binding.enabled:
            if binding.customer_unique_id in active_customers:
                raise ValueError("演示绑定存在重复启用的客户")
            active_customers.add(binding.customer_unique_id)
            active_bindings[binding.account] = binding
    return active_bindings


class DemoIdentity:
    """维护者签发端与服务端校验端共用的演示身份组件。"""

    def __init__(self, *, key: bytes, bindings_path: Path, customer_pool_path: Path) -> None:
        if not isinstance(key, bytes) or len(key) < 32:
            raise ValueError("演示身份需要至少 32 字节的随机密钥")
        self._key = key
        self._bindings_path = bindings_path
        self._customer_pool_path = customer_pool_path

    def issue(self, account: str) -> str:
        """仅供可信维护者调用。签发与当前启用绑定关联的短期凭据。"""
        binding = load_demo_bindings(self._bindings_path, self._customer_pool_path).get(account)
        if binding is None:
            raise ValueError("演示账号没有启用的客户绑定")
        payload = f"{_TOKEN_CONTEXT}.{binding.account}.{binding.binding_version}.{int(time())}"
        return f"{payload}.{self._signature(payload, binding)}"

    def verify(self, token: str | None) -> DemoCustomerBinding | None:
        """校验签名并返回当前可信归属。凭据或绑定不可用时拒绝。"""
        if not isinstance(token, str) or len(token) > 256 or not token.isascii():
            return None
        fields = token.split(".")
        if len(fields) != 5:
            return None
        context, account, version, issued_at, signature = fields
        if context != _TOKEN_CONTEXT or not issued_at.isdecimal() or len(signature) != 64:
            return None
        age = int(time()) - int(issued_at)
        if not 0 <= age < _TOKEN_TTL_SECONDS:
            return None

        try:
            binding = load_demo_bindings(self._bindings_path, self._customer_pool_path).get(account)
        except (OSError, ValueError):
            return None
        if binding is None or version != str(binding.binding_version):
            return None
        payload = token.rsplit(".", 1)[0]
        if not hmac.compare_digest(signature, self._signature(payload, binding)):
            return None
        return binding

    def _signature(self, payload: str, binding: DemoCustomerBinding) -> str:
        # 客户标识参与签名校验，凭据本身只携带账号和绑定版本。
        message = f"{payload}.{binding.customer_unique_id}".encode("ascii")
        return hmac.digest(self._key, message, "sha256").hex()
