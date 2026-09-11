"""二期批次 E · E2 客户与会员：主档 / 积分 / 储值 / 订阅。"""
from datetime import datetime

from sqlalchemy import (Boolean, DateTime, Index, Integer, JSON, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from thor_platform.db_base import Base, now, uid


TIER_BRONZE = "bronze"
TIER_SILVER = "silver"
TIER_GOLD = "gold"
TIER_PLATINUM = "platinum"

CUSTOMER_TIERS: frozenset[str] = frozenset({
    TIER_BRONZE, TIER_SILVER, TIER_GOLD, TIER_PLATINUM,
})


class CustomerProfile(Base):
    """会员主档：与 CrmContact 弱关联（contact_id），余额是流水求和后的缓存。"""
    __tablename__ = "customer_profiles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "contact_id",
                         name="uq_customer_profiles_tenant_contact"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    contact_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), default="")
    tier: Mapped[str] = mapped_column(String(16), default=TIER_BRONZE,
                                      index=True)
    points_balance: Mapped[int] = mapped_column(Integer, default=0)
    store_credit_cents: Mapped[int] = mapped_column(Integer, default=0)
    subscribed: Mapped[bool] = mapped_column(Boolean, default=False)
    preferences: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class CustomerPointsLedger(Base):
    """积分流水：只增不改，余额 = SUM(delta)。"""
    __tablename__ = "customer_points_ledgers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key",
                         name="uq_customer_points_tenant_key"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    profile_id: Mapped[str] = mapped_column(String(36), index=True)
    delta: Mapped[int] = mapped_column(Integer)
    balance_after: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(64), default="")
    ref_id: Mapped[str] = mapped_column(String(64), default="")
    idempotency_key: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)


class CustomerStoreCredit(Base):
    """储值流水：与积分分开，金额用分，负数为消费。"""
    __tablename__ = "customer_store_credits"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key",
                         name="uq_customer_credits_tenant_key"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    profile_id: Mapped[str] = mapped_column(String(36), index=True)
    amount_cents: Mapped[int] = mapped_column(Integer)
    balance_after_cents: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(64), default="")
    ref_id: Mapped[str] = mapped_column(String(64), default="")
    idempotency_key: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)


class CustomerSubscription(Base):
    """订阅复购：active / paused / cancelled / expired 单向状态机。"""
    __tablename__ = "customer_subscriptions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    profile_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    interval: Mapped[str] = mapped_column(String(16), default="month")
    status: Mapped[str] = mapped_column(String(16), default="active",
                                        index=True)
    next_billing_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    last_billed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  onupdate=now)


class SubscriptionBillingReceipt(Base):
    """ERP-owned durable receipt for one subscription billing period.

    ``billing_period_key`` is immutable and unique per subscription, while
    ``idempotency_key`` binds the caller's retry token to the same payload.
    The receipt is committed before the Order RPC and only becomes completed
    after Order acknowledges an unpaid invoice order.
    """
    __tablename__ = "subscription_billing_receipts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "subscription_id", "billing_period_key",
                         name="uq_subscription_billing_period"),
        UniqueConstraint("tenant_id", "idempotency_key",
                         name="uq_subscription_billing_tenant_key"),
        Index("ix_subscription_billing_status_updated", "status", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    subscription_id: Mapped[str] = mapped_column(String(36), index=True)
    billing_period_key: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64), default="")
    order_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(24), default="started")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  onupdate=now)
