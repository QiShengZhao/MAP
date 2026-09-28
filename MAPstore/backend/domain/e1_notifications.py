"""二期批次 E · E1 通知中心多通道模型。

通知中心把「发什么、怎么发、发给谁、发没发出去」四件事拆成三张表：

- ``notification_providers``：通道级配置（email / LINE / WhatsApp 等），
  非敏感端点/模板变量在 ``config`` JSON 里；凭据只走 SecretBox 密文或
  settings secret reference，加通道不重新部署。
- ``notification_preferences``：按用户 × 通道的偏好开关与联系目标，
  同一条业务通知据此路由到用户愿意接收的通道。
- ``notification_messages``：发送 outbox，事务内落库、幂等去重、失败重试，
  重试耗尽进入 ``dead`` 终态（与 erp_outbox_events 同一套语义）。
"""
from datetime import datetime

from sqlalchemy import (Boolean, DateTime, Integer, JSON, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from MAPstore.core.db_base import Base, now, uid


# Only channels with a concrete delivery adapter are advertised here.  Keep
# unsupported channels out of setup/API validation: accepting one and then
# pretending that it was delivered is worse than rejecting configuration.
NOTIFICATION_CHANNELS: frozenset[str] = frozenset({
    "email", "line", "whatsapp",
})


class NotificationProvider(Base):
    """通知通道配置：一个租户一个通道一条配置。"""
    __tablename__ = "notification_providers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code",
                         name="uq_notification_providers_tenant_code"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    code: Mapped[str] = mapped_column(String(64))
    channel: Mapped[str] = mapped_column(String(24), index=True)
    display_name: Mapped[str] = mapped_column(String(128), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    secret_ciphertext: Mapped[str] = mapped_column(Text, default="")
    secret_masked: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class NotificationPreference(Base):
    """用户 × 通道的接收偏好：关闭即跳过该通道，contact 是该通道的送达地址。"""
    __tablename__ = "notification_preferences"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "channel",
                         name="uq_notification_prefs_tenant_user_channel"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(24))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    contact_id: Mapped[str] = mapped_column(String(36), default="")
    preferences: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class NotificationMessage(Base):
    """通知发送 outbox：幂等键去重，失败重试，耗尽进入 dead。"""
    __tablename__ = "notification_messages"
    __table_args__ = (
        # channel 必须在唯一键内：一次 enqueue 可能按用户偏好同时发多个
        # 通道，同一个 idempotency_key 会产生多行（每通道一行），不含
        # channel 的约束会在第二个通道 flush 时撞唯一键（B-E-1 修复）。
        UniqueConstraint("tenant_id", "idempotency_key", "channel",
                         name="uq_notification_messages_tenant_idem_channel"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    provider_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(24), index=True)
    recipient: Mapped[str] = mapped_column(String(255), default="")
    subject: Mapped[str] = mapped_column(String(255), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="pending",
                                        index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    last_error: Mapped[str] = mapped_column(Text, default="")
    # Native provider id returned by the transport (for example a WhatsApp
    # message id).  It is deliberately separate from ``idempotency_key``:
    # the former is an external receipt, the latter is our durable send key.
    provider_message_id: Mapped[str] = mapped_column(String(255), default="")
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
