"""Metric Registry 表与指标管理入口（3I0-1）

Revision ID: 0121
Revises: 0124
Create Date: 2026-08-18 00:00:00.000000
"""
from typing import Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

# revision identifiers, used by Alembic.
revision: str = "0121"
down_revision: Union[str, None] = "0124"
branch_labels = None
depends_on = None


def _has(table_name: str) -> bool:
    """0001 builds current ORM metadata before later revisions run.

    Keep this revision safe for both a genuinely empty database and that
    create_all-backed bootstrap path.  This mirrors the guards used by the
    adjacent 0125 revision and is intentionally evaluated against the active
    Alembic bind on every call.
    """
    return inspect(op.get_bind()).has_table(table_name)


def upgrade():
    # ``0001`` calls Base.metadata.create_all(), which includes these models
    # when the application imports the domain package.  Do not recreate them
    # when upgrading such a bootstrap database.
    if not _has('metric_specs'):
        op.create_table(
            'metric_specs',
            sa.Column('id', sa.String(36), nullable=False),
            sa.Column('name', sa.String(64), nullable=False, unique=True),
            sa.Column('display_name', sa.String(128), nullable=False),
            sa.Column('business_definition', sa.Text, nullable=False),
            sa.Column('calc_sql', sa.Text, nullable=False),
            sa.Column('dimensions', sa.JSON, server_default=sa.text("'[]'")),
            sa.Column('depends_on_tables', sa.JSON, server_default=sa.text("'[]'")),
            sa.Column('owner', sa.String(64), server_default=''),
            sa.Column('current_version', sa.Integer, server_default='1'),
            sa.Column('status', sa.String(16), server_default='active'),
            sa.Column('created_at', sa.DateTime, nullable=False,
                      server_default=sa.text('CURRENT_TIMESTAMP')),
            sa.Column('updated_at', sa.DateTime, nullable=False,
                      server_default=sa.text('CURRENT_TIMESTAMP')),
            sa.PrimaryKeyConstraint('id'),
            sa.Index('ix_metric_specs_name', 'name'),
            sa.Index('ix_metric_specs_status', 'status'),
        )

    if not _has('metric_versions'):
        op.create_table(
            'metric_versions',
            sa.Column('id', sa.String(36), nullable=False),
            sa.Column('spec_id', sa.String(36), nullable=False),
            sa.Column('version', sa.Integer, nullable=False),
            sa.Column('calc_sql', sa.Text, nullable=False),
            sa.Column('business_definition', sa.Text, nullable=False),
            sa.Column('dimensions', sa.JSON, server_default=sa.text("'[]'")),
            sa.Column('depends_on_tables', sa.JSON, server_default=sa.text("'[]'")),
            sa.Column('change_reason', sa.Text, nullable=False),
            sa.Column('created_by', sa.String(64), server_default=''),
            sa.Column('created_at', sa.DateTime, nullable=False,
                      server_default=sa.text('CURRENT_TIMESTAMP')),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('spec_id', 'version', name='uq_metric_version_spec_ver'),
            sa.Index('ix_metric_versions_spec_id', 'spec_id'),
        )


def downgrade():
    if _has('metric_versions'):
        op.drop_table('metric_versions')
    if _has('metric_specs'):
        op.drop_table('metric_specs')
