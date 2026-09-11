"""Add the PLATFORM-owned reliable outcome-event relay."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from thor_platform.db import RLS_SQL


revision: str = "0172"
down_revision: Union[str, None] = "0171"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0172"
TABLE = "decision_outcome_event_outbox"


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
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("decision_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("event_type", sa.String(64), nullable=False,
                      server_default="decision.settled"),
            sa.Column("aggregate_type", sa.String(64), nullable=False,
                      server_default="agent_decision"),
            sa.Column("aggregate_id", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("idempotency_key", sa.String(255), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False,
                      server_default=sa.text("'{}'")),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="pending"),
            sa.Column("attempts", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False,
                      server_default="12"),
            sa.Column("available_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("locked_at", sa.DateTime(), nullable=True),
            sa.Column("sent_at", sa.DateTime(), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint(
                "tenant_id", "idempotency_key",
                name="uq_decision_outcome_event_outbox_key"),
        )
        op.create_index(
            "ix_decision_outcome_event_outbox_decision_id", TABLE,
            ["decision_id"])
        op.create_index(
            "ix_decision_outcome_event_outbox_tenant_id", TABLE,
            ["tenant_id"])
        op.create_index(
            "ix_decision_outcome_event_outbox_status", TABLE, ["status"])
        op.create_index(
            "ix_decision_outcome_event_outbox_due", TABLE,
            ["status", "available_at", "created_at"])
        owned = sa.table(
            OWNERSHIP_TABLE,
            sa.column("revision", sa.String(16)),
            sa.column("object_type", sa.String(16)),
            sa.column("object_name", sa.String(128)),
        )
        bind.execute(owned.insert().values(
            revision=revision, object_type="table", object_name=TABLE))
    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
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
