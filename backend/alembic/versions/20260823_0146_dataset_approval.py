"""3E0-3 dataset approval evidence required before freezing a version."""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0146"
down_revision: Union[str, None] = "0145"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("dataset_versions"):
        return
    existing = {column["name"] for column in inspector.get_columns(
        "dataset_versions")}
    # 0001 creates tables from the current Base, so these columns can already
    # exist before Alembic reaches 0146.  Add only the missing subset.  A
    # single batch block keeps SQLite's table-rebuild semantics safe while
    # remaining a normal ALTER on PostgreSQL.
    columns = {
        "approved_by": sa.Column(
            "approved_by", sa.String(128), nullable=False, server_default=""),
        "approved_at": sa.Column("approved_at", sa.DateTime(), nullable=True),
        "approval_reason": sa.Column(
            "approval_reason", sa.Text(), nullable=False, server_default=""),
        "proposal_ref": sa.Column(
            "proposal_ref", sa.String(256), nullable=False, server_default=""),
    }
    missing = [column for name, column in columns.items() if name not in existing]
    if missing:
        with op.batch_alter_table("dataset_versions") as batch:
            for column in missing:
                batch.add_column(column)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("dataset_versions"):
        return
    existing = {column["name"] for column in inspector.get_columns(
        "dataset_versions")}
    names = [name for name in (
        "proposal_ref", "approval_reason", "approved_at", "approved_by"
    ) if name in existing]
    if names:
        with op.batch_alter_table("dataset_versions") as batch:
            for name in names:
                batch.drop_column(name)
