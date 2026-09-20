"""Add durable PLATFORM subscription-billing webhook receipts."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from thor_platform.db import RLS_SQL


revision: str = "0174"
down_revision: Union[str, None] = "0173"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0174"
TABLE = "billing_webhook_receipts"


def _has(bind, table: str) -> bool:
    return sa.inspect(bind).has_table(table)


def upgrade() -> None:
    bind = op.get_bind()
    if not _has(bind, OWNERSHIP_TABLE):
        op.create_table(
            OWNERSHIP_TABLE,
            sa.Column("revision", sa.String(16), nullable=False),
            sa.Column("object_type", sa.String(16), nullable=False),
            sa.Column("object_name", sa.String(128), nullable=False),
            sa.PrimaryKeyConstraint("revision", "object_type", "object_name"),
        )
    if not _has(bind, TABLE):
        op.create_table(
            TABLE,
            sa.Column("provider", sa.String(32), nullable=False),
            sa.Column("event_id", sa.String(128), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("event_type", sa.String(64), nullable=False),
            sa.Column("payload_digest", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.PrimaryKeyConstraint("provider", "event_id"),
            sa.CheckConstraint(
                "length(trim(provider)) > 0",
                name="ck_billing_webhook_receipts_provider_required"),
            sa.CheckConstraint(
                "length(trim(event_id)) > 0",
                name="ck_billing_webhook_receipts_event_required"),
            sa.CheckConstraint(
                "length(trim(tenant_id)) > 0",
                name="ck_billing_webhook_receipts_tenant_required"),
            sa.CheckConstraint(
                "length(payload_digest) = 64",
                name="ck_billing_webhook_receipts_digest_sha256"),
        )
        op.create_index(
            "ix_billing_webhook_receipts_tenant_id", TABLE, ["tenant_id"])
        op.create_index(
            "ix_billing_webhook_receipts_tenant_created", TABLE,
            ["tenant_id", "created_at"])
        owned = sa.table(
            OWNERSHIP_TABLE,
            sa.column("revision", sa.String(16)),
            sa.column("object_type", sa.String(16)),
            sa.column("object_name", sa.String(128)),
        )
        bind.execute(owned.insert().values(
            revision=revision, object_type="table", object_name=TABLE))
    if bind.dialect.name == "postgresql":
        op.execute(sa.text("""
            CREATE OR REPLACE FUNCTION
              reject_billing_webhook_receipt_rewrite_0174()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'billing webhook receipts cannot be deleted';
              END IF;
              RAISE EXCEPTION 'billing webhook receipts are append-only';
            END;
            $$
        """))
        op.execute(sa.text(
            f"DROP TRIGGER IF EXISTS billing_webhook_receipt_immutable "
            f"ON {TABLE}"))
        op.execute(sa.text(
            f"CREATE TRIGGER billing_webhook_receipt_immutable "
            f"BEFORE UPDATE OR DELETE ON {TABLE} FOR EACH ROW "
            "EXECUTE FUNCTION reject_billing_webhook_receipt_rewrite_0174()"))
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql" and _has(bind, TABLE):
        op.execute(sa.text(
            f"DROP TRIGGER IF EXISTS billing_webhook_receipt_immutable "
            f"ON {TABLE}"))
        op.execute(sa.text(
            "DROP FUNCTION IF EXISTS "
            "reject_billing_webhook_receipt_rewrite_0174()"))
    if not _has(bind, OWNERSHIP_TABLE):
        return
    owned = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    created = bind.execute(sa.select(owned.c.object_name).where(
        owned.c.revision == revision,
        owned.c.object_type == "table",
        owned.c.object_name == TABLE,
    )).scalar_one_or_none()
    if created and _has(bind, TABLE):
        op.drop_table(TABLE)
    bind.execute(owned.delete().where(owned.c.revision == revision))
    if not list(bind.execute(sa.select(owned.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
