"""Two-phase external product import preview/apply state."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0181"
down_revision: Union[str, None] = "0180"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("data_import_batches"):
        return
    columns = {c["name"] for c in inspect(bind).get_columns("data_import_batches")}
    additions = [
        ("preview_token_hash", sa.String(64), "''"),
        ("preview_expires_at", sa.DateTime(), None),
        ("input_digest", sa.String(64), "''"),
        ("normalized_rows", sa.JSON(), "'[]'"),
        ("operation_key", sa.String(128), "''"),
        ("apply_operation_key", sa.String(128), "''"),
        ("update_existing", sa.Boolean(), "false"),
    ]
    for name, typ, default in additions:
        if name in columns:
            continue
        kwargs = {"nullable": False} if name != "preview_expires_at" else {"nullable": True}
        if default is not None:
            kwargs["server_default"] = sa.text(default)
        op.add_column("data_import_batches", sa.Column(name, typ, **kwargs))
    indexes = {i["name"] for i in inspect(bind).get_indexes("data_import_batches")}
    for name, column in (("ix_data_import_batches_input_digest", "input_digest"),
                         ("ix_data_import_batches_operation_key", "operation_key")):
        if name not in indexes:
            op.create_index(name, "data_import_batches", [column])
    # Empty legacy keys are deliberately excluded from uniqueness.
    if "uq_data_import_batches_tenant_operation_key" not in indexes:
        op.create_index("uq_data_import_batches_tenant_operation_key",
                        "data_import_batches", ["tenant_id", "operation_key"],
                        unique=True, sqlite_where=sa.text("operation_key <> ''"),
                        postgresql_where=sa.text("operation_key <> ''"))
    if "uq_data_import_batches_tenant_apply_operation_key" not in indexes:
        op.create_index("uq_data_import_batches_tenant_apply_operation_key",
                        "data_import_batches",
                        ["tenant_id", "apply_operation_key"], unique=True,
                        sqlite_where=sa.text("apply_operation_key <> ''"),
                        postgresql_where=sa.text("apply_operation_key <> ''"))


def downgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("data_import_batches"):
        return
    indexes = {i["name"] for i in inspect(bind).get_indexes("data_import_batches")}
    for name in ("uq_data_import_batches_tenant_apply_operation_key",
                 "uq_data_import_batches_tenant_operation_key",
                 "ix_data_import_batches_apply_operation_key",
                 "ix_data_import_batches_operation_key",
                 "ix_data_import_batches_input_digest"):
        if name in indexes:
            op.drop_index(name, table_name="data_import_batches")
    columns = {c["name"] for c in inspect(bind).get_columns("data_import_batches")}
    for name in ("update_existing", "apply_operation_key", "operation_key",
                 "normalized_rows", "input_digest", "preview_expires_at",
                 "preview_token_hash"):
        if name in columns:
            op.drop_column("data_import_batches", name)
