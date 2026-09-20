"""二期批次 D · D5 细粒度权限与 agent 服务账号。

本文件只放身份/权限域的模型与常量，跟随 platform 库（身份鉴权在平台域）。
角色是 ``TenantMember.role`` 上的字符串枚举；agent 服务账号是独立账号，
审计时必须能通过 ``actor_kind`` 区分人 / agent，不允许混在同一个 actor 空间。
"""
from datetime import datetime

from sqlalchemy import (Boolean, DateTime, JSON, String, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid


#: 租户内合法角色。owner/admin 是既有管理员角色；operations/support/finance/
#: warehouse 是 D5-1 新增的运营/客服/财务/仓管角色，最小权限、互不越界。
ROLE_OWNER = "owner"
ROLE_ADMIN = "admin"
ROLE_OPERATOR = "operator"
ROLE_MANAGER = "manager"
ROLE_MEMBER = "member"
ROLE_OPERATIONS = "operations"
ROLE_SUPPORT = "support"
ROLE_FINANCE = "finance"
ROLE_WAREHOUSE = "warehouse"

TENANT_ROLES: frozenset[str] = frozenset({
    ROLE_OWNER, ROLE_ADMIN, ROLE_OPERATOR, ROLE_MANAGER, ROLE_MEMBER,
    ROLE_OPERATIONS, ROLE_SUPPORT, ROLE_FINANCE, ROLE_WAREHOUSE,
})


class AgentServiceAccount(Base):
    """商户 agent 服务账号：独立于人类用户，权限可被收窄为 scope 白名单。

    只存 token 的 SHA-256 哈希：明文 token 只在创建响应里返回一次，之后
    只能看到掩码。 ``role`` 是账号的租户角色，``scopes`` 是更细的能力白名单。
    """
    __tablename__ = "agent_service_accounts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name",
                         name="uq_agent_service_accounts_tenant_name"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128))
    token_hash: Mapped[str] = mapped_column(String(64))   # SHA-256 hex
    token_masked: Mapped[str] = mapped_column(String(32), default="")
    role: Mapped[str] = mapped_column(String(32), default=ROLE_MEMBER)
    scopes: Mapped[list] = mapped_column(JSON, default=list)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  onupdate=now)
