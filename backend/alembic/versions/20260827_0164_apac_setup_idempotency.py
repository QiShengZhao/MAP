"""Persist APAC setup request fingerprints and replay receipts."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from thor_platform.db import RLS_SQL


revision: str = "0164"
down_revision: Union[str, None] = "0163"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("apac_setup_requests"):
        op.create_table(
            "apac_setup_requests",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("request_id", sa.String(128), nullable=False),
            sa.Column("request_hash", sa.String(64), nullable=False),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="pending"),
            sa.Column("claim_token", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
            sa.Column("result", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "tenant_id", "request_id",
                name="uq_apac_setup_requests_tenant_request"),
        )
    indexes = {item["name"] for item in
               sa.inspect(bind).get_indexes("apac_setup_requests")}
    if "ix_apac_setup_requests_tenant_id" not in indexes:
        op.create_index("ix_apac_setup_requests_tenant_id",
                        "apac_setup_requests", ["tenant_id"])
    columns = {column["name"] for column in
               sa.inspect(bind).get_columns("apac_setup_requests")}
    if "claim_token" not in columns:
        op.add_column("apac_setup_requests", sa.Column(
            "claim_token", sa.String(64), nullable=False, server_default=""))
    if "lease_expires_at" not in columns:
        op.add_column("apac_setup_requests", sa.Column(
            "lease_expires_at", sa.DateTime(), nullable=True))
    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table("apac_setup_requests"):
        op.drop_table("apac_setup_requests")
