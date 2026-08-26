"""3H5 durable dataset-version deletion governance and object inventory."""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0151"
down_revision: Union[str, None] = "0150"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _object_inventory_checks() -> tuple[str, str]:
    """Return SQLite/PostgreSQL-compatible substring checks.

    ``instr`` is SQLite-only while PostgreSQL uses ``strpos``.  Migrations run
    against both engines in local verification and VPS production.
    """
    contains = "strpos" if op.get_bind().dialect.name == "postgresql" else "instr"
    return (
        "length(trim(bucket)) > 0 AND "
        f"{contains}(bucket, '://') = 0 AND {contains}(bucket, '@') = 0 "
        f"AND {contains}(bucket, '/') = 0",
        "length(trim(object_key)) > 0 AND substr(object_key, 1, 1) != '/' "
        "AND substr(object_key, -1, 1) != '/' AND "
        f"{contains}(object_key, '://') = 0 AND {contains}(object_key, '@') = 0 "
        f"AND {contains}(object_key, '\\') = 0 AND {contains}(object_key, '..') = 0",
    )


def upgrade() -> None:
    if not _has("dataset_version_deletion_governance"):
        op.create_table(
            "dataset_version_deletion_governance",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("dataset_version_id", sa.String(36), nullable=False),
            sa.Column("dataset_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("legal_hold", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("retention_until", sa.DateTime(), nullable=False),
            sa.Column("references_clear", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("authority", sa.String(128), nullable=False),
            sa.Column("authority_version", sa.String(64), nullable=False),
            sa.Column("assessed_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(["dataset_version_id"], ["dataset_versions.id"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="RESTRICT"),
            sa.UniqueConstraint("dataset_version_id", name="uq_dataset_deletion_governance_version"),
            sa.UniqueConstraint("tenant_id", "env", "dataset_id", "version",
                                name="uq_dataset_deletion_governance_scope"),
            sa.CheckConstraint("env IN ('sim','prod')", name="ck_dataset_deletion_governance_env"),
            sa.CheckConstraint("version >= 1", name="ck_dataset_deletion_governance_version_positive"),
            sa.CheckConstraint("length(trim(authority)) > 0", name="ck_dataset_deletion_governance_authority"),
            sa.CheckConstraint("length(trim(authority_version)) > 0",
                               name="ck_dataset_deletion_governance_authority_version"),
        )
        op.create_index("ix_dataset_deletion_governance_tenant_id",
                        "dataset_version_deletion_governance", ["tenant_id"])
        op.create_index("ix_dataset_deletion_governance_env",
                        "dataset_version_deletion_governance", ["env"])
        op.create_index("ix_dataset_deletion_governance_tenant_env",
                        "dataset_version_deletion_governance", ["tenant_id", "env"])

    if not _has("dataset_published_object_inventory"):
        bucket_check, key_check = _object_inventory_checks()
        op.create_table(
            "dataset_published_object_inventory",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("dataset_version_id", sa.String(36), nullable=False),
            sa.Column("dataset_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("bucket", sa.String(128), nullable=False),
            sa.Column("object_key", sa.String(512), nullable=False),
            sa.Column("content_sha256", sa.String(64), nullable=False),
            sa.Column("published_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(["dataset_version_id"], ["dataset_versions.id"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="RESTRICT"),
            sa.UniqueConstraint("dataset_version_id",
                                name="uq_dataset_published_object_inventory_version"),
            sa.CheckConstraint("version >= 1", name="ck_dataset_published_object_inventory_version"),
            sa.CheckConstraint(bucket_check,
                               name="ck_dataset_published_object_inventory_bucket"),
            sa.CheckConstraint(key_check,
                               name="ck_dataset_published_object_inventory_key"),
            sa.CheckConstraint("length(content_sha256) = 64",
                               name="ck_dataset_published_object_inventory_sha256"),
        )
        op.create_index("ix_dataset_published_object_inventory_scope",
                        "dataset_published_object_inventory", ["tenant_id", "env", "dataset_id"])


def downgrade() -> None:
    if _has("dataset_published_object_inventory"):
        op.drop_table("dataset_published_object_inventory")
    if _has("dataset_version_deletion_governance"):
        op.drop_table("dataset_version_deletion_governance")
