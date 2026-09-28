"""Bounded public facts for Commerce's identity owner HTTP boundary."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class OwnerDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PlatformTenantDTO(OwnerDTO):
    tenant_id: str = Field(min_length=1, max_length=36)


class TenantBriefDTO(OwnerDTO):
    id: str = Field(max_length=36)
    name: str
    slug: str
    commerce_kind: Literal["", "merchant", "self_operated"]
    exists: bool

    @model_validator(mode="after")
    def valid_existence(self):
        if self.exists != bool(self.id and self.name and self.slug and self.commerce_kind):
            raise ValueError("invalid tenant existence facts")
        return self


class UserBriefDTO(OwnerDTO):
    id: str = Field(max_length=36)
    email: str
    display_name: str
    is_commerce_admin: bool
    exists: bool
    disabled: bool

    @model_validator(mode="after")
    def valid_existence(self):
        if (self.exists and not self.id) or (not self.exists and (
                self.is_commerce_admin or self.disabled or self.email or self.display_name)):
            raise ValueError("invalid user existence facts")
        return self


class TenantChoiceDTO(OwnerDTO):
    id: str = Field(min_length=1, max_length=36)
    name: str
    role: str = Field(min_length=1, max_length=32)
    commerce_kind: Literal["merchant", "self_operated"]


class ErpIdentityDTO(OwnerDTO):
    user_id: str = Field(min_length=1, max_length=36)
    email: str | None
    display_name: str
    account_type: Literal["merchant", "self_operated", "platform_manager"]
    tenant_id: str = Field(min_length=1, max_length=36)
    role: str = Field(min_length=1, max_length=32)
    store_access: bool
    tenants: list[TenantChoiceDTO]
    is_commerce_admin: bool
    actor_kind: Literal["user"]

    @model_validator(mode="after")
    def valid_scope(self):
        manager = self.account_type == "platform_manager"
        if self.is_commerce_admin != manager:
            raise ValueError("invalid Commerce management facts")
        if manager and (self.store_access or self.tenants):
            raise ValueError("Commerce managers have no operating tenant scope")
        if not manager:
            if (any(tenant.commerce_kind != self.account_type for tenant in self.tenants)
                    or len({tenant.id for tenant in self.tenants}) != len(self.tenants)):
                raise ValueError("invalid Commerce operating tenant scope")
            active = next((tenant for tenant in self.tenants if tenant.id == self.tenant_id), None)
            if self.store_access != bool(active) or (active and self.role != active.role):
                raise ValueError("invalid Commerce active membership facts")
        return self


class MemberFactsDTO(OwnerDTO):
    id: str
    tenant_id: str
    user_id: str
    role: str
    commerce_kind: Literal["", "merchant", "self_operated"]
    exists: bool
    disabled: bool
    is_commerce_admin: bool
