"""二期批次 C · C6 评价 UGC 扩展：Q&A 与评价邀请状态表。"""
from datetime import datetime

from sqlalchemy import (Boolean, DateTime, Integer, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from thor_platform.db_base import Base, now, uid


class ProductQuestion(Base):
    """商品提问。问题需审核公开；不要求已购。"""
    __tablename__ = "product_questions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    question: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="pending",
                                        index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ProductAnswer(Base):
    """商品回答，回答者可为商家或买家。"""
    __tablename__ = "product_answers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "question_id", "user_id",
                         name="uq_product_answers_question_user"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    question_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    body: Mapped[str] = mapped_column(Text, default="")
    role: Mapped[str] = mapped_column(String(16), default="merchant")
    # merchant / buyer
    status: Mapped[str] = mapped_column(String(16), default="pending",
                                        index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ReviewInviteOutbox(Base):
    """评价邀请幂等状态：妥投后每行最多邀请一次。"""
    __tablename__ = "review_invite_outbox"
    __table_args__ = (
        UniqueConstraint("tenant_id", "order_item_id",
                         name="uq_review_invite_outbox_tenant_item"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(String(36), index=True)
    order_item_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    # pending / sent / skipped
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
