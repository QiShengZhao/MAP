"""ORDER-owned transactional domain-event outbox."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

from thor_platform.db import RLS_SQL

revision: str = "0130"
down_revision: Union[str, None] = "0129"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if inspect(op.get_bind()).has_table("order_domain_events"):
        return
    op.create_table(
        "order_domain_events",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("event_type", sa.String(96), nullable=False),
        sa.Column("aggregate_type", sa.String(64), nullable=False,
                  server_default="order"),
        sa.Column("aggregate_id", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(255), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("trace_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False,
                  server_default="12"),
        sa.Column("available_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("locked_at", sa.DateTime(), nullable=True),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "idempotency_key",
                            name="uq_order_domain_events_tenant_key"),
    )
    op.create_index("ix_order_domain_events_pending", "order_domain_events",
                    ["status", "available_at", "created_at"])
    op.create_index("ix_order_domain_events_tenant_id", "order_domain_events",
                    ["tenant_id"])
    op.create_index("ix_order_domain_events_event_type", "order_domain_events",
                    ["event_type"])
    op.create_index("ix_order_domain_events_aggregate_id", "order_domain_events",
                    ["aggregate_id"])
    op.create_index("ix_order_domain_events_status", "order_domain_events",
                    ["status"])
    op.create_index("ix_order_domain_events_available_at", "order_domain_events",
                    ["available_at"])
    op.create_index("ix_order_domain_events_created_at", "order_domain_events",
                    ["created_at"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    if inspect(op.get_bind()).has_table("order_domain_events"):
        op.drop_table("order_domain_events")
