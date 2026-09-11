from datetime import datetime

from sqlalchemy import (String, ForeignKey, JSON, Index, Integer, Boolean,
                        DateTime, UniqueConstraint, Text, BigInteger, Float,
                        LargeBinary)
from sqlalchemy.orm import Mapped, mapped_column

from thor_platform.db_base import Base, now, uid

class SupportTicket(Base):
    """客服工单。

    对话内容放在 support_messages 表而不是本表的 JSON 列：JSON 列每追加一条
    都要整体读改写，客户和客服同时回复时后写的会覆盖先写的，消息直接丢失。
    """
    __tablename__ = "support_tickets"
    __table_args__ = (
        Index("ix_support_tickets_tenant_status", "tenant_id", "status"),
        Index("ix_support_tickets_order", "order_id"),
        Index("ix_support_tickets_sla_due", "sla_due_at"),
        Index("ix_support_tickets_assignee", "assignee_id"),
        Index("ix_support_tickets_seller_status", "seller_tenant_id", "status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    seller_tenant_id: Mapped[str] = mapped_column(String(36), default="", server_default="", nullable=False)
    order_no: Mapped[str] = mapped_column(String(64), default="", server_default="", nullable=False)
    customer_name: Mapped[str] = mapped_column(String(128), default="", server_default="", nullable=False)
    buyer_context: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}", nullable=False)
    # 访客工单没有账号，凭订单令牌访问，因此可空
    user_id: Mapped[str | None] = mapped_column(String(36), index=True,
                                                nullable=True)
    order_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    guest_email: Mapped[str] = mapped_column(String(255), default="")
    subject: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(20), default="open", index=True)
    priority: Mapped[str] = mapped_column(String(16), default="normal")
    # 买家时区（IANA，如 Asia/Tokyo）：列表/详情按此时区展示，SLA 仍存 UTC
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    # 首响截止（UTC）；客服首次回复前若超时则 sla_breached=True
    sla_due_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    first_reply_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                            nullable=True)
    sla_breached: Mapped[bool] = mapped_column(Boolean, default=False,
                                               nullable=False)
    # 分派给具体客服（users.id）；空=未认领
    assignee_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 保留旧列：0026 已上线的历史数据在迁移里搬进 support_messages，
    # 但列本身留着以便回滚时不丢内容。
    messages: Mapped[list] = mapped_column(JSON, default=list)
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    last_reply_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
class SupportMessage(Base):
    """工单里的一条消息；一条一行，追加不需要读改写。"""
    __tablename__ = "support_messages"
    __table_args__ = (
        Index("ix_support_messages_ticket_created", "ticket_id", "created_at"),
        UniqueConstraint("ticket_id", "client_message_id", name="uq_support_message_client"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    ticket_id: Mapped[str] = mapped_column(String(36), index=True)
    client_message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # customer | agent | note (internal-only) —— 谁说的话决定前端气泡方向，也决定要不要发通知
    author_kind: Mapped[str] = mapped_column(String(16), default="customer")
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    author_name: Mapped[str] = mapped_column(String(128), default="")
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
class SupportReplyTemplate(Base):
    """跨境客服话术模板：按语言 + 场景归类，回复时可一键插入。"""
    __tablename__ = "support_reply_templates"
    __table_args__ = (
        Index("ix_support_reply_templates_locale_cat", "locale", "category"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    locale: Mapped[str] = mapped_column(String(16), default="en")  # en/ja/de/fr/es
    # shipping | returns | invoice | compliance
    category: Mapped[str] = mapped_column(String(32), default="shipping")
    title: Mapped[str] = mapped_column(String(128), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class SupportReadState(Base):
    """Per-operator read cursor; never presented as a buyer read receipt."""
    __tablename__ = "support_read_states"
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    ticket_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    read_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    message_id: Mapped[str] = mapped_column(String(36), nullable=False)
