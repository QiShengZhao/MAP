"""0152 durable Dataset publication request replay."""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0152"
down_revision: Union[str, None] = "0151"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    if _has("dataset_publication_requests"):
        return
    op.create_table(
        "dataset_publication_requests",
        sa.Column("request_id", sa.String(128), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("env", sa.String(8), nullable=False),
        sa.Column("dataset_id", sa.String(36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("receipt_json", sa.String(2048), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.CheckConstraint("env IN ('sim','prod')", name="ck_dataset_pub_request_env"),
        sa.CheckConstraint("version >= 1", name="ck_dataset_pub_request_version_positive"),
        sa.CheckConstraint("length(fingerprint) = 64",
                           name="ck_dataset_pub_request_fingerprint_length"),
        sa.CheckConstraint("status IN ('partial','completed')",
                           name="ck_dataset_pub_request_status"),
        sa.CheckConstraint(
            "(status = 'partial' AND receipt_json IS NULL AND completed_at IS NULL) OR "
            "(status = 'completed' AND receipt_json IS NOT NULL AND completed_at IS NOT NULL)",
            name="ck_dataset_pub_request_completion_shape"),
    )


def downgrade() -> None:
    if _has("dataset_publication_requests"):
        op.drop_table("dataset_publication_requests")
