"""Persist provider feedback receipts and event-time replay provenance."""
import json
from datetime import datetime, timezone
from typing import Sequence, Union
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

from thor_platform.db import RLS_SQL


revision: str = "0177"
down_revision: Union[str, None] = "0176"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0177"
RECEIPTS = "erp_marketing_provider_feedback_receipts"
EVENTS = "erp_marketing_events"
EVENT_OCCURRED_AT_SUPPLIED_COLUMN = (
    "erp_marketing_events.occurred_at_supplied"
)


def _as_datetime(value):
    if isinstance(value, datetime):
        if value.tzinfo is not None and value.utcoffset() is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
    if isinstance(value, str) and value.strip():
        try:
            return _as_datetime(datetime.fromisoformat(
                value.replace("Z", "+00:00")))
        except ValueError:
            pass
    return datetime.utcnow()


def _ownership(bind):
    return sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )


def _ensure_ownership(bind) -> None:
    if not sa.inspect(bind).has_table(OWNERSHIP_TABLE):
        op.create_table(
            OWNERSHIP_TABLE,
            sa.Column("revision", sa.String(16), nullable=False),
            sa.Column("object_type", sa.String(16), nullable=False),
            sa.Column("object_name", sa.String(128), nullable=False),
            sa.PrimaryKeyConstraint("revision", "object_type", "object_name"),
        )


def _record(bind, object_type: str, object_name: str) -> None:
    bind.execute(_ownership(bind).insert().values(
        revision=revision, object_type=object_type, object_name=object_name))


def _backfill_event_receipts(bind) -> None:
    """Make pre-0177 provider events visible to the new authority.

    The legacy event ledger did not enforce provider receipt uniqueness. Keep
    the first row for a duplicate key so migration remains deterministic and
    does not fail on historical bad data; all new callbacks are protected by
    the database constraints below.
    """
    if not sa.inspect(bind).has_table(EVENTS):
        return
    insert = sa.table(
        RECEIPTS,
        sa.column("id", sa.String(36)),
        sa.column("tenant_id", sa.String(36)),
        sa.column("provider", sa.String(32)),
        sa.column("provider_receipt", sa.String(255)),
        sa.column("event_key", sa.String(160)),
        sa.column("delivery_id", sa.String(36)),
        sa.column("contact_id", sa.String(36)),
        sa.column("channel", sa.String(24)),
        sa.column("feedback_type", sa.String(24)),
        sa.column("occurred_at", sa.DateTime),
        sa.column("occurred_at_supplied", sa.Boolean),
        sa.column("details", sa.JSON),
        sa.column("created_at", sa.DateTime),
    )
    rows = bind.execute(sa.text(
        "SELECT tenant_id, event_key, properties, occurred_at, created_at "
        "FROM erp_marketing_events WHERE event_type = 'provider_feedback' "
        "ORDER BY created_at ASC, event_key ASC"
    )).mappings()
    seen_event_keys: set[tuple[str, str]] = set()
    seen_provider_receipts: set[tuple[str, str, str]] = set()
    for row in rows:
        props = row.get("properties") or {}
        if isinstance(props, str):
            try:
                props = json.loads(props)
            except (TypeError, ValueError):
                props = {}
        if not isinstance(props, dict):
            props = {}
        tenant_id = str(row.get("tenant_id") or "")
        provider = str(props.get("provider") or "")
        provider_receipt = str(props.get("provider_receipt") or "")
        event_key = str(row.get("event_key") or "")
        delivery_id = str(props.get("delivery_id") or "")
        contact_id = str(props.get("contact_id") or "")
        channel = str(props.get("channel") or "")
        feedback_type = str(props.get("feedback_type") or "")
        if (not tenant_id or not event_key or not provider
                or not provider_receipt or not delivery_id or not contact_id
                or channel not in {"email", "sms", "whatsapp", "line", "kakao"}
                or feedback_type not in {
                    "hard_bounce", "soft_bounce", "complaint"}
                or len(provider) > 32 or len(provider_receipt) > 255
                or len(event_key) > 160 or len(delivery_id) > 36
                or len(contact_id) > 36):
            continue
        event_identity = (tenant_id, event_key)
        provider_identity = (tenant_id, provider, provider_receipt)
        if (event_identity in seen_event_keys
                or provider_identity in seen_provider_receipts):
            continue
        seen_event_keys.add(event_identity)
        seen_provider_receipts.add(provider_identity)
        occurred_at = _as_datetime(row.get("occurred_at"))
        created_at = _as_datetime(row.get("created_at") or occurred_at)
        details = props.get("details") or {}
        if not isinstance(details, dict):
            details = {}
        bind.execute(insert.insert().values(
            id=str(uuid4()), tenant_id=tenant_id, provider=provider,
            provider_receipt=provider_receipt, event_key=event_key,
            delivery_id=delivery_id, contact_id=contact_id,
            channel=channel, feedback_type=feedback_type,
            occurred_at=occurred_at, occurred_at_supplied=True, details=details,
            created_at=created_at))


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_ownership(bind)
    inspector = sa.inspect(bind)
    if (inspector.has_table(EVENTS)
            and "occurred_at_supplied" not in {
                item["name"] for item in inspector.get_columns(EVENTS)}):
        # Historical rows cannot reveal whether their stored timestamp came
        # from the caller, so NULL preserves the legacy comparison behavior;
        # every new event records true/false explicitly.
        op.add_column(EVENTS, sa.Column(
            "occurred_at_supplied", sa.Boolean, nullable=True))
        _record(bind, "column", EVENT_OCCURRED_AT_SUPPLIED_COLUMN)
    inspector = sa.inspect(bind)
    if not inspector.has_table(RECEIPTS):
        op.create_table(
            RECEIPTS,
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("provider", sa.String(32), nullable=False),
            sa.Column("provider_receipt", sa.String(255), nullable=False),
            sa.Column("event_key", sa.String(160), nullable=False),
            sa.Column("delivery_id", sa.String(36), nullable=False),
            sa.Column("contact_id", sa.String(36), nullable=False),
            sa.Column("channel", sa.String(24), nullable=False),
            sa.Column("feedback_type", sa.String(24), nullable=False),
            sa.Column("occurred_at", sa.DateTime, nullable=False),
            sa.Column("occurred_at_supplied", sa.Boolean, nullable=False,
                      server_default=sa.false()),
            sa.Column("details", sa.JSON, nullable=False,
                      server_default=sa.text("'{}'")),
            sa.Column("created_at", sa.DateTime, nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint(
                "tenant_id", "provider", "provider_receipt",
                name="uq_mkt_provider_feedback_provider_receipt"),
            sa.UniqueConstraint(
                "tenant_id", "event_key",
                name="uq_mkt_provider_feedback_event_key"),
        )
        _record(bind, "table", RECEIPTS)

    inspector = sa.inspect(bind)
    indexes = {item["name"] for item in inspector.get_indexes(RECEIPTS)}
    index_specs = (
        ("ix_erp_mkt_provider_feedback_receipts_tenant_id", ["tenant_id"]),
        ("ix_erp_mkt_provider_feedback_receipts_tenant_delivery",
         ["tenant_id", "delivery_id", "occurred_at"]),
    )
    for name, columns in index_specs:
        if name not in indexes:
            op.create_index(name, RECEIPTS, columns)
            _record(bind, "index", name)

    _backfill_event_receipts(bind)
    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(OWNERSHIP_TABLE):
        return
    owned = _ownership(bind)
    objects = set(bind.execute(sa.select(
        owned.c.object_type, owned.c.object_name).where(
            owned.c.revision == revision)).all())
    inspector = sa.inspect(bind)
    if inspector.has_table(RECEIPTS):
        indexes = {item["name"] for item in inspector.get_indexes(RECEIPTS)}
        for name, _ in (
            ("ix_erp_mkt_provider_feedback_receipts_tenant_id", None),
            ("ix_erp_mkt_provider_feedback_receipts_tenant_delivery", None),
        ):
            if ("index", name) in objects and name in indexes:
                op.drop_index(name, table_name=RECEIPTS)
    if ("table", RECEIPTS) in objects and sa.inspect(bind).has_table(RECEIPTS):
        op.drop_table(RECEIPTS)
    inspector = sa.inspect(bind)
    if (("column", EVENT_OCCURRED_AT_SUPPLIED_COLUMN) in objects
            and inspector.has_table(EVENTS)
            and "occurred_at_supplied" in {
                item["name"] for item in inspector.get_columns(EVENTS)}):
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table(EVENTS) as batch_op:
                batch_op.drop_column("occurred_at_supplied")
        else:
            op.drop_column(EVENTS, "occurred_at_supplied")
    bind.execute(owned.delete().where(owned.c.revision == revision))
    if not list(bind.execute(sa.select(owned.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
