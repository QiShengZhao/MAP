"""Add ordered fallback carrier references to fulfillment rules."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from thor_platform.db import RLS_SQL


revision: str = "0178"
down_revision: Union[str, None] = "0177"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0178"
RULES = "erp_fulfillment_rules"
COLUMN = "fallback_carrier_ids"


def _owned():
    return sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )


def _ensure_ownership() -> None:
    if not sa.inspect(op.get_bind()).has_table(OWNERSHIP_TABLE):
        op.create_table(
            OWNERSHIP_TABLE,
            sa.Column("revision", sa.String(16), nullable=False),
            sa.Column("object_type", sa.String(16), nullable=False),
            sa.Column("object_name", sa.String(128), nullable=False),
            sa.PrimaryKeyConstraint("revision", "object_type", "object_name"),
        )


def _record(object_type: str, object_name: str) -> None:
    op.get_bind().execute(_owned().insert().values(
        revision=revision, object_type=object_type, object_name=object_name))


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_ownership()
    inspector = sa.inspect(bind)
    if inspector.has_table(RULES) and COLUMN not in {
            row["name"] for row in inspector.get_columns(RULES)}:
        op.add_column(RULES, sa.Column(
            COLUMN, sa.JSON(), nullable=False, server_default=sa.text("'[]'")))
        _record("column", f"{RULES}.{COLUMN}")
    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(OWNERSHIP_TABLE):
        return
    owned_table = _owned()
    owned = set(bind.execute(sa.select(
        owned_table.c.object_type, owned_table.c.object_name).where(
            owned_table.c.revision == revision)).all())
    inspector = sa.inspect(bind)
    if (inspector.has_table(RULES)
            and ("column", f"{RULES}.{COLUMN}") in owned
            and COLUMN in {row["name"] for row in inspector.get_columns(RULES)}):
        with op.batch_alter_table(RULES) as batch:
            batch.drop_column(COLUMN)
    bind.execute(owned_table.delete().where(owned_table.c.revision == revision))
    if not list(bind.execute(sa.select(owned_table.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
