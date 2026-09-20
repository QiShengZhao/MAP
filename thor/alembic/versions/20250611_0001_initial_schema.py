"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-06-11

Creates all tables from SQLAlchemy models and enables PostgreSQL RLS policies.
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

from thor_platform.db import RLS_SQL

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_PG_ENUMS = ("runstatus", "approvalstatus")


def _ascii_sql(sql: str) -> str:
    """Keep bootstrap SQL compatible with legacy PostgreSQL client encodings.

    The shared RLS template contains human-language line comments.  They are
    not part of the database operation, but psycopg2 encodes the complete SQL
    string before sending it, so a non-UTF-8 client encoding can otherwise
    abort a fresh-schema migration before any later revision runs.
    """
    return "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))


def upgrade() -> None:
    from thor.domain.models import Base
    # Keep the create_all bootstrap independent of application route imports.
    from MAPstore.backend.domain import (  # noqa: F401
        c4_product_model,
        c5_storefront_models,
        c6_ugc_models,
        d3_inventory_integrity,
        d4_openapi_models,
        d6_data_transfer,
        e1_notifications,
        e2_customers,
        e3_b2b,
        e4_apac,
        erp_models,
    )

    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)
    if bind.dialect.name == "postgresql":
        op.execute(text(_ascii_sql(RLS_SQL)))


def downgrade() -> None:
    from thor.domain.models import Base
    from MAPstore.backend.domain import (  # noqa: F401
        c4_product_model,
        c5_storefront_models,
        c6_ugc_models,
        d3_inventory_integrity,
        d4_openapi_models,
        d6_data_transfer,
        e1_notifications,
        e2_customers,
        e3_b2b,
        e4_apac,
        erp_models,
    )

    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind)
    if bind.dialect.name == "postgresql":
        for enum_name in _PG_ENUMS:
            op.execute(text(f"DROP TYPE IF EXISTS {enum_name} CASCADE"))
