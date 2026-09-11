"""ERP-owned marketing control-plane models.

Marketing owns orchestration and audit; delivery adapters are deliberately
separate and the built-in adapter is a no-send dry run.
"""
from datetime import datetime
from sqlalchemy import DateTime, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from thor_platform.db_base import Base, now, uid


class MarketingSegment(Base):
    __tablename__ = "erp_marketing_segments"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="")
    rules: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class MarketingTemplate(Base):
    __tablename__ = "erp_marketing_templates"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name"),
        Index("ix_erp_marketing_templates_current_revision",
              "tenant_id", "current_revision"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(160))
    channel: Mapped[str] = mapped_column(String(24), default="email")
    subject: Mapped[str] = mapped_column(String(255), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    current_revision: Mapped[int] = mapped_column(Integer, default=1,
                                                  index=False)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class MarketingTemplateRevision(Base):
    """Immutable, tenant-scoped content snapshot for a reusable template."""
    __tablename__ = "erp_marketing_template_revisions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "template_id", "version"),
        Index("ix_erp_mkt_template_revisions_tenant_template_version",
              "tenant_id", "template_id", "version"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    template_id: Mapped[str] = mapped_column(String(36), index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    channel: Mapped[str] = mapped_column(String(24), default="email")
    subject: Mapped[str] = mapped_column(String(255), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(32), default="")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class MarketingCampaign(Base):
    __tablename__ = "erp_marketing_campaigns"
    __table_args__ = (
        Index("ix_erp_mkt_campaign_tenant_status", "tenant_id", "status"),
        Index("ix_erp_marketing_campaigns_template_revision_id",
              "tenant_id", "template_revision_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(160))
    goal: Mapped[str] = mapped_column(String(32), default="conversion")
    channel: Mapped[str] = mapped_column(String(24), default="email")
    budget_cents: Mapped[int] = mapped_column(Integer, default=0)
    audience_version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    segment_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    exclude_segment_ids: Mapped[list] = mapped_column(JSON, default=list)
    template_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    template_revision_id: Mapped[str] = mapped_column(String(36), default="",
                                                      index=False)
    variants: Mapped[list] = mapped_column(JSON, default=list)
    holdout_bps: Mapped[int] = mapped_column(Integer, default=0)
    frequency_cap_hours: Mapped[int] = mapped_column(Integer, default=0)
    coupon_code: Mapped[str] = mapped_column(String(80), default="")
    utm: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class MarketingFlow(Base):
    __tablename__ = "erp_marketing_flows"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name"),
        Index("ix_erp_mkt_flow_tenant_trigger", "tenant_id", "trigger"),
        Index("ix_erp_mkt_flow_include_segment", "tenant_id",
              "include_segment_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(160))
    trigger: Mapped[str] = mapped_column(String(32), default="welcome", index=True)
    steps: Mapped[list] = mapped_column(JSON, default=list)
    profile_rules: Mapped[dict] = mapped_column(JSON, default=dict)
    include_segment_id: Mapped[str] = mapped_column(String(36), default="")
    exclude_segment_ids: Mapped[list] = mapped_column(JSON, default=list)
    reentry_policy: Mapped[str] = mapped_column(String(20), default="always")
    reentry_after_hours: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    retry_backoff_seconds: Mapped[int] = mapped_column(Integer, default=60)
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class FlowEnrollment(Base):
    __tablename__ = "erp_marketing_flow_enrollments"
    # One contact may enter a flow again for a different order/event. The
    # source event-derived key, not the contact, is the idempotency boundary.
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key",
                         name="uq_mkt_enrollment_key"),
        Index("ix_erp_mkt_enrollment_tenant_status_due",
              "tenant_id", "status", "next_run_at"),
        Index("ix_erp_mkt_enrollment_tenant_flow_contact_created",
              "tenant_id", "flow_id", "contact_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    flow_id: Mapped[str] = mapped_column(String(36), index=True)
    contact_id: Mapped[str] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    current_step: Mapped[int] = mapped_column(Integer, default=0)
    next_run_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(160), default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    failed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class MarketingDelivery(Base):
    __tablename__ = "erp_marketing_deliveries"
    __table_args__ = (UniqueConstraint("tenant_id", "idempotency_key", name="uq_mkt_delivery_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    campaign_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    flow_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    enrollment_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    contact_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(24), default="email")
    action: Mapped[str] = mapped_column(String(24), default="send")
    status: Mapped[str] = mapped_column(String(24), default="dry_run", index=True)
    idempotency_key: Mapped[str] = mapped_column(String(160))
    provider: Mapped[str] = mapped_column(String(32), default="internal_no_send")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    consent_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class MarketingEvent(Base):
    __tablename__ = "erp_marketing_events"
    __table_args__ = (
        Index("ix_erp_mkt_event_tenant_type", "tenant_id", "event_type"),
        Index("ix_erp_mkt_event_campaign_type", "tenant_id", "campaign_id",
              "event_type"),
        UniqueConstraint("tenant_id", "event_key", name="uq_erp_mkt_event_key"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    event_type: Mapped[str] = mapped_column(String(48), index=True)
    customer_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    contact_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    session_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    order_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    campaign_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    event_key: Mapped[str] = mapped_column(String(160))
    properties: Mapped[dict] = mapped_column(JSON, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    occurred_at_supplied: Mapped[bool | None] = mapped_column(
        default=None, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class MarketingProviderFeedbackReceipt(Base):
    """Immutable tenant-scoped provider callback receipt.

    Provider callbacks are delivered at-least-once and may race across
    workers.  Keep the provider and local event keys in database-enforced
    unique constraints so the receipt, rather than a best-effort JSON event
    lookup, is the idempotency authority.
    """
    __tablename__ = "erp_marketing_provider_feedback_receipts"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "provider", "provider_receipt",
            name="uq_mkt_provider_feedback_provider_receipt"),
        UniqueConstraint(
            "tenant_id", "event_key",
            name="uq_mkt_provider_feedback_event_key"),
        Index(
            "ix_erp_mkt_provider_feedback_receipts_tenant_delivery",
            "tenant_id", "delivery_id", "occurred_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_receipt: Mapped[str] = mapped_column(String(255), nullable=False)
    event_key: Mapped[str] = mapped_column(String(160), nullable=False)
    delivery_id: Mapped[str] = mapped_column(String(36), nullable=False)
    contact_id: Mapped[str] = mapped_column(String(36), nullable=False)
    channel: Mapped[str] = mapped_column(String(24), nullable=False)
    feedback_type: Mapped[str] = mapped_column(String(24), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    occurred_at_supplied: Mapped[bool] = mapped_column(default=False,
                                                        nullable=False)
    details: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  nullable=False)


class MarketingConsent(Base):
    """Latest authoritative channel consent; history is append-only below."""
    __tablename__ = "erp_marketing_consents"
    __table_args__ = (UniqueConstraint("tenant_id", "contact_id", "channel"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    contact_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(24), default="email")
    status: Mapped[str] = mapped_column(String(20), default="subscribed", index=True)
    source: Mapped[str] = mapped_column(String(80), default="")
    changed_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class MarketingConsentHistory(Base):
    __tablename__ = "erp_marketing_consent_history"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    contact_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(24), default="email")
    status: Mapped[str] = mapped_column(String(20))
    source: Mapped[str] = mapped_column(String(80), default="")
    changed_at: Mapped[datetime] = mapped_column(DateTime, default=now)
