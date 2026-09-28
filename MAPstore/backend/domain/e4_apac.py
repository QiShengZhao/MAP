"""二期批次 E · E4 亚太支付/税务/物流注册表。"""
from datetime import datetime

from sqlalchemy import (Boolean, DateTime, Integer, JSON, String,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from MAPstore.core.db_base import Base, now, uid


PAYMENT_METHODS: frozenset[str] = frozenset({
    "card", "alipay", "wechat", "paypay", "konbini", "kakaopay", "paynow",
    "grabpay", "upi", "cod",
})

TAX_REGIMES: frozenset[str] = frozenset({
    "jct", "au_gst", "sg_gst", "kr_vat", "my_sst",
})


class PaymentMethod(Base):
    """亚太支付方式注册表：先注册通道与接口，不实现完整本地网关。"""
    __tablename__ = "payment_methods"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code",
                         name="uq_payment_methods_tenant_code"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    code: Mapped[str] = mapped_column(String(32))
    display_name: Mapped[str] = mapped_column(String(128), default="")
    kind: Mapped[str] = mapped_column(String(24), default="wallet")
    countries: Mapped[list] = mapped_column(JSON, default=list)
    currencies: Mapped[list] = mapped_column(JSON, default=list)
    cod: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ApacTaxRule(Base):
    """亚太税规扩展字段：与 TaxRule 互补，按国家 + 税制配置。"""
    __tablename__ = "apac_tax_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "country", "regime",
                         name="uq_apac_tax_rules_tenant_country_regime"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    country: Mapped[str] = mapped_column(String(2), index=True)
    regime: Mapped[str] = mapped_column(String(16), index=True)
    rate_bps: Mapped[int] = mapped_column(Integer, default=0)
    de_minimis_cents: Mapped[int] = mapped_column(Integer, default=0)
    registration_threshold_cents: Mapped[int] = mapped_column(
        Integer, default=0)
    reverse_charge: Mapped[bool] = mapped_column(Boolean, default=False)
    invoice_required: Mapped[bool] = mapped_column(Boolean, default=False)
    effective_from: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    effective_to: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    notes: Mapped[str] = mapped_column(String(255), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ApacCarrierRoute(Base):
    """亚太承运商路由：按目的国 / 服务等级 / 是否 COD 分派。"""
    __tablename__ = "apac_carrier_routes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "country", "carrier_code",
                         "service_level",
                         name="uq_apac_carrier_routes_tenant_route"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    country: Mapped[str] = mapped_column(String(2), index=True)
    carrier_code: Mapped[str] = mapped_column(String(32), index=True)
    service_level: Mapped[str] = mapped_column(String(32), default="standard")
    priority: Mapped[int] = mapped_column(Integer, default=100)
    cod_supported: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ApacSetupRequest(Base):
    """Durable tenant-scoped idempotency receipt for APAC setup applies.

    The setup operation spans ERP-owned sections and the ORDER RPC, so no
    single database transaction can cover it.  Persisting only the request
    fingerprint and result lets a retried request replay the exact result
    without claiming that the cross-database work was atomic.
    """
    __tablename__ = "apac_setup_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "request_id",
                         name="uq_apac_setup_requests_tenant_request"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    request_id: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    claim_token: Mapped[str] = mapped_column(String(64), default="")
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
