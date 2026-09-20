"""Add platform-owned explicit mappings for merchant categories."""

from alembic import op

from MAPstore.backend.domain.catalog_models import PlatformCategoryMapping
from thor.platform.infra.platform_category_mapping_security import (
    apply_platform_category_mapping_security,
    harden_platform_category_mapping_grants,
)


revision = "0199"
down_revision = "0198"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    PlatformCategoryMapping.__table__.create(bind, checkfirst=True)
    apply_platform_category_mapping_security(bind)
    harden_platform_category_mapping_grants(bind)


def downgrade():
    PlatformCategoryMapping.__table__.drop(op.get_bind(), checkfirst=True)
