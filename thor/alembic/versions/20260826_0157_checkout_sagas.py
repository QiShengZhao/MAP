"""Add durable checkout saga coordination state."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

from thor_platform.db import RLS_SQL


revision: str = "0157"
down_revision: Union[str, None] = "0156"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("checkout_sagas"):
        return
    op.create_table(
        "checkout_sagas",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("checkout_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("order_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("order_no", sa.String(32), nullable=False,
                  server_default=""),
        sa.Column("stock_operation_key", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("stock_lines", sa.JSON(), nullable=False,
                  server_default=sa.text("'[]'")),
        sa.Column("payment_provider", sa.String(16), nullable=False,
                  server_default=""),
        sa.Column("checkout_payload", sa.JSON(), nullable=False,
                  server_default=sa.text("'{}'")),
        sa.Column("provider_ref", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("checkout_url", sa.String(2048), nullable=False,
                  server_default=""),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="started"),
        sa.Column("attempts", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("available_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("last_error", sa.Text(), nullable=False,
                  server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("checkout_key", name="uq_checkout_saga_key"),
    )
    op.create_index("ix_checkout_saga_status_available", "checkout_sagas",
                    ["status", "available_at"])
    op.create_index("ix_checkout_sagas_tenant_id", "checkout_sagas",
                    ["tenant_id"])
    op.create_index("ix_checkout_sagas_order_id", "checkout_sagas",
                    ["order_id"])
    op.create_index("ix_checkout_sagas_order_no", "checkout_sagas",
                    ["order_no"])
    op.create_index("ix_checkout_sagas_available_at", "checkout_sagas",
                    ["available_at"])
    op.create_index("ix_checkout_sagas_status", "checkout_sagas",
                    ["status"])
    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    if inspect(op.get_bind()).has_table("checkout_sagas"):
        op.drop_table("checkout_sagas")
