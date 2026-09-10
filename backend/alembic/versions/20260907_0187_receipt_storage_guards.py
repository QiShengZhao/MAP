"""Enforce commerce receipt evidence at the PostgreSQL storage boundary.

0185/0186 introduced ERP booking and Order refund receipt tables.  This
revision hardens already-deployed PostgreSQL tables with format/state checks
and append-only triggers.  An execution-origin refund receipt has exactly one
intentional exception: its first verified webhook delivery may be linked after
the provider callback arrives.  No money, provider, order, or creation fact is
mutable through that exception.

The same implementation is exposed to the owner-scoped commerce release
runner.  Production split databases use that runner rather than global
Alembic, so the guard is installed independently on ORDER and ERP without
touching Agent-owned tables or reapplying global RLS.
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import inspect

from MAPstore.backend.domain.receipt_storage_guards import (
    ERP_DB,
    ORDER_DB,
    PAYMENT_TABLE,
    YUNEXPRESS_TABLE,
    apply_receipt_hardening_sync,
    remove_receipt_hardening_sync,
)


revision: str = "0187"
down_revision: Union[str, None] = "0186"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        # SQLite unit tests retain the equivalent portable model CHECKs.  Its
        # trigger syntax/regexp behavior is intentionally not substituted for
        # the production PostgreSQL receipt audit boundary.
        return
    inspector = inspect(bind)
    if inspector.has_table(PAYMENT_TABLE):
        apply_receipt_hardening_sync(bind, ORDER_DB)
    if inspector.has_table(YUNEXPRESS_TABLE):
        apply_receipt_hardening_sync(bind, ERP_DB)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    inspector = inspect(bind)
    if inspector.has_table(PAYMENT_TABLE):
        remove_receipt_hardening_sync(bind, ORDER_DB)
    if inspector.has_table(YUNEXPRESS_TABLE):
        remove_receipt_hardening_sync(bind, ERP_DB)
