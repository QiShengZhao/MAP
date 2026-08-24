"""3H5 durable, secret-free deletion-request coordination ledger."""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0150"
down_revision: Union[str, None] = "0149"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    if not _has("deletion_request_ledger"):
        op.create_table(
            "deletion_request_ledger",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("request_id", sa.String(128), nullable=False),
            sa.Column("tenant_id", sa.String(128), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("scope", sa.String(16), nullable=False),
            sa.Column("approval_ref", sa.String(256), nullable=False),
            sa.Column("fingerprint", sa.String(64), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint("request_id", name="uq_deletion_request_ledger_request_id"),
            sa.CheckConstraint("length(trim(request_id)) > 0",
                               name="ck_deletion_ledger_request_required"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_deletion_ledger_tenant_required"),
            sa.CheckConstraint("env IN ('sim','prod')", name="ck_deletion_ledger_env"),
            sa.CheckConstraint("scope = 'full'", name="ck_deletion_ledger_scope"),
            sa.CheckConstraint("length(fingerprint) = 64", name="ck_deletion_ledger_fingerprint"),
            sa.CheckConstraint("status IN ('pending','partial','failed','completed')",
                               name="ck_deletion_ledger_status"),
        )
        op.create_index("ix_deletion_request_ledger_tenant_id",
                        "deletion_request_ledger", ["tenant_id"])
        op.create_index("ix_deletion_request_ledger_env",
                        "deletion_request_ledger", ["env"])
        op.create_index("ix_deletion_ledger_tenant_env_status",
                        "deletion_request_ledger", ["tenant_id", "env", "status"])

    if not _has("deletion_layer_ledger"):
        op.create_table(
            "deletion_layer_ledger",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("request_record_id", sa.String(36), nullable=False),
            sa.Column("layer", sa.String(16), nullable=False),
            sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("receipt_id", sa.String(128), nullable=False, server_default="pending"),
            sa.Column("summary_sha256", sa.String(64), nullable=False,
                      server_default="0000000000000000000000000000000000000000000000000000000000000000"),
            sa.Column("recorded_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(["request_record_id"], ["deletion_request_ledger.id"],
                                    ondelete="CASCADE"),
            sa.UniqueConstraint("request_record_id", "layer",
                                name="uq_deletion_layer_ledger_request_layer"),
            sa.CheckConstraint("layer IN ('pg','lake','doris','dataset')",
                               name="ck_deletion_layer_ledger_layer"),
            sa.CheckConstraint("state IN ('pending','completed','failed')",
                               name="ck_deletion_layer_ledger_state"),
            sa.CheckConstraint("length(trim(receipt_id)) > 0",
                               name="ck_deletion_layer_receipt_required"),
            sa.CheckConstraint("length(summary_sha256) = 64",
                               name="ck_deletion_layer_summary_hash"),
        )
        op.create_index("ix_deletion_layer_ledger_request",
                        "deletion_layer_ledger", ["request_record_id"])


def downgrade() -> None:
    if _has("deletion_layer_ledger"):
        op.drop_table("deletion_layer_ledger")
    if _has("deletion_request_ledger"):
        op.drop_table("deletion_request_ledger")
