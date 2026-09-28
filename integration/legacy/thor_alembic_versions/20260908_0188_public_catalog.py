"""Catalog-only SELECT policies for approved public marketplace sellers.

Revision ID: 0188
Revises: 0187
"""
from integration.commerce.public_catalog import apply_upgrade, apply_downgrade

revision = '0188'
down_revision = '0187'
branch_labels = None
depends_on = None


def upgrade():
    from alembic import op
    apply_upgrade(op.get_bind())


def downgrade():
    from alembic import op
    apply_downgrade(op.get_bind())
