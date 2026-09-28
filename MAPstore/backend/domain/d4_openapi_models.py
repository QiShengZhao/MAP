"""二期批次 D · D4 开放 API + Webhook 扩展模型。

这三张表跟随 catalog 库，访问方是 shop_erp。与 c4/c5/c6 一样不建外键，
只存弱引用 id；tenant_id 列保证 RLS 隔离。
"""
from datetime import datetime

from sqlalchemy import (Boolean, DateTime, Integer, JSON, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from MAPstore.core.db_base import Base, now, uid


class MerchantApiKey(Base):
    """商户对外业务 API Key（区别于 new-api 调用密钥 ApiKey）。

    只存 SHA-256 哈希：明文只在创建响应里返回一次，之后永远只能看到掩码。
    """
    __tablename__ = "merchant_api_keys"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name",
                         name="uq_merchant_api_keys_tenant_name"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(64))
    key_hash: Mapped[str] = mapped_column(String(64))      # SHA-256 hex
    key_prefix: Mapped[str] = mapped_column(String(16), default="")
    secret_masked: Mapped[str] = mapped_column(String(32), default="")
    scopes: Mapped[list] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)


class WebhookSubscription(Base):
    """商户 Webhook 订阅。secret 用 SecretBox 加密存储，只有投递时解密。"""
    __tablename__ = "webhook_subscriptions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "url",
                         name="uq_webhook_subscriptions_tenant_url"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    url: Mapped[str] = mapped_column(String(512))
    events: Mapped[list] = mapped_column(JSON, default=list)
    secret_ciphertext: Mapped[str] = mapped_column(String(512), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class WebhookDelivery(Base):
    """Webhook 投递记录：重试、死信、幂等全落在这一张表上。"""
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        UniqueConstraint("tenant_id", "event_id",
                         name="uq_webhook_deliveries_tenant_event"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    subscription_id: Mapped[str] = mapped_column(String(36), index=True)
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    event_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending",
                                        index=True)
    # pending / success / failed / dead
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(Text, default="")
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
