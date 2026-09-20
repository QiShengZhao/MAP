"""Add the database idempotency gate for storefront publication schedules."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text


revision = "0205"
down_revision = "0204"
branch_labels = None
depends_on = None

TABLE = "erp_storefront_publication_schedules"
CONSTRAINT = "uq_erp_storefront_schedule_operation_key"


def upgrade():
    bind = op.get_bind()
    inspector = inspect(bind)
    if TABLE not in inspector.get_table_names():
        return
    column_info = {item["name"]: item for item in inspector.get_columns(TABLE)}
    columns = set(column_info)
    if "operation_key" not in columns:
        op.add_column(TABLE, sa.Column("operation_key", sa.String(64), nullable=True))
    # Legacy rows have no request identity. Their primary key is the only
    # stable fact we can safely use; this does not infer semantic equivalence.
    bind.execute(text(
        f"UPDATE {TABLE} SET operation_key = 'legacy:' || id "
        "WHERE operation_key IS NULL"))
    inspector = inspect(bind)
    operation_column = next(item for item in inspector.get_columns(TABLE)
                            if item["name"] == "operation_key")
    unique_names = {item.get("name") for item in inspector.get_unique_constraints(TABLE)}
    index_names = {item.get("name") for item in inspector.get_indexes(TABLE)}
    needs_unique = CONSTRAINT not in unique_names and CONSTRAINT not in index_names
    needs_not_null = bool(operation_column.get("nullable"))
    if bind.dialect.name == "sqlite":
        if needs_not_null or needs_unique:
            with op.batch_alter_table(TABLE) as batch:
                if needs_not_null:
                    batch.alter_column("operation_key", existing_type=sa.String(64),
                                       nullable=False)
                if needs_unique:
                    batch.create_unique_constraint(CONSTRAINT, ["operation_key"])
    else:
        if needs_not_null:
            op.alter_column(TABLE, "operation_key", existing_type=sa.String(64),
                            nullable=False)
        if needs_unique:
            op.create_unique_constraint(CONSTRAINT, TABLE, ["operation_key"])


def downgrade():
    raise RuntimeError("Preserve schedule idempotency history; roll back application code only")
