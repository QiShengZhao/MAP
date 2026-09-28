"""Generate reviewed static 0002 migrations without rewriting immutable 0001."""
from __future__ import annotations

from pathlib import Path

from alembic.autogenerate.api import AutogenContext
from alembic.autogenerate.render import render_op
from alembic.migration import MigrationContext
from alembic.operations.ops import CreateIndexOp, CreateTableOp

from MAPstore.backend.domain import management_audit_models, seller_models  # noqa: F401
from MAPstore.core.db_base import Base


EXTENSIONS = {
    "catalog": ("seller_shops", "seller_shop_events", "catalog_management_audits"),
    "order": ("order_management_audits",),
}
_APPEND_ONLY = {"seller_shop_events", "catalog_management_audits", "order_management_audits"}


def render(owner: str) -> str:
    tables = EXTENSIONS[owner]
    context = MigrationContext.configure(dialect_name="postgresql")
    autogen = AutogenContext(context, metadata=Base.metadata, opts={
        "sqlalchemy_module_prefix":"sa.", "alembic_module_prefix":"op.", "user_module_prefix":None})
    operations = []
    for name in tables:
        table = Base.metadata.tables[name]
        operations.extend(render_op(autogen, CreateTableOp.from_table(table)))
        for index in sorted(table.indexes, key=lambda item:item.name):
            operations.extend(render_op(autogen, CreateIndexOp.from_index(index)))
        for sql in (f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY',
                    f'ALTER TABLE "{name}" FORCE ROW LEVEL SECURITY',
                    f'CREATE POLICY tenant_isolation ON "{name}" USING '
                    "(tenant_id = current_setting('app.tenant_id', true) OR current_setting('app.is_service', true) = 'true') "
                    "WITH CHECK (tenant_id = current_setting('app.tenant_id', true) OR current_setting('app.is_service', true) = 'true')"):
            operations.append(f"op.execute({sql!r})")
        if name in _APPEND_ONLY:
            function = f"{name}_immutable"
            sql = f"CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'immutable Commerce audit'; END; $$"
            operations.append(f"op.execute({sql!r})")
            sql = f'CREATE TRIGGER {function} BEFORE UPDATE OR DELETE ON "{name}" FOR EACH ROW EXECUTE FUNCTION {function}()'
            operations.append(f"op.execute({sql!r})")
    body = "\n".join("    " + line for line in operations)
    return f'''"""Add Commerce {owner} authority/audits; immutable owner-local DDL."""
from alembic import op
import sqlalchemy as sa

revision = "commerce_{owner}_0002"
down_revision = "commerce_{owner}_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
{body}


def downgrade() -> None:
    raise RuntimeError("Commerce authority/audit rollback would discard history; restore a verified backup")
'''


def main() -> int:
    root = Path(__file__).resolve().parents[1] / "migrations"
    for owner in EXTENSIONS:
        path = root / owner / "versions" / f"commerce_{owner}_0002_authority_audit.py"
        path.write_text(render(owner), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
