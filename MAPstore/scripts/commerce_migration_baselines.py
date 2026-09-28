"""Render immutable initial Alembic revisions for Commerce database owners.

Run this only when intentionally refreshing a baseline from reviewed ORM
metadata. Generated revisions contain static Alembic operations and never
import live application models at migration time.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

from alembic.autogenerate.api import AutogenContext
from alembic.autogenerate.render import render_op
from alembic.migration import MigrationContext
from alembic.operations.ops import CreateIndexOp, CreateTableOp
from sqlalchemy import ForeignKeyConstraint

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from MAPstore.core.db_bindings import CATALOG, ERP, ORDER, SUPPORT, tables_of  # noqa: E402
from MAPstore.scripts.commerce_schema_release import (  # noqa: E402
    Base, commerce_release_tables,
)


def _catalog_support_tables(domain: str) -> tuple[str, ...]:
    """Select metadata without importing another owner's runtime hardening."""
    names = tables_of(domain)
    missing = [name for name in names if name not in Base.metadata.tables]
    if missing:
        raise ValueError(f"{domain}: Commerce metadata missing {sorted(missing)}")
    return names


def _owner_tables() -> dict[str, tuple[str, ...]]:
    return {
        CATALOG: _catalog_support_tables(CATALOG),
        SUPPORT: _catalog_support_tables(SUPPORT),
        ORDER: commerce_release_tables(ORDER),
        ERP: commerce_release_tables(ERP),
    }


def _render_owner(domain: str, names: tuple[str, ...], *, dialect: str) -> str:
    owned = set(names)
    context = MigrationContext.configure(dialect_name=dialect)
    autogen = AutogenContext(
        context, metadata=Base.metadata,
        opts={"sqlalchemy_module_prefix": "sa.",
              "alembic_module_prefix": "op.", "user_module_prefix": None},
    )
    ordered = [table for table in Base.metadata.sorted_tables
               if table.name in owned]
    if {table.name for table in ordered} != owned:
        raise RuntimeError(f"{domain}: missing Commerce table metadata")

    upgrade: list[str] = []
    for table in ordered:
        constraints = [constraint for constraint in table.constraints
                       if not isinstance(constraint, ForeignKeyConstraint)
                       or constraint.referred_table.name in owned]
        operation = CreateTableOp(
            table.name, [*table.columns, *constraints],
            _namespace_metadata=Base.metadata,
        )
        upgrade.extend(render_op(autogen, operation))
        for index in sorted(table.indexes, key=lambda value: value.name or ""):
            upgrade.extend(render_op(autogen, CreateIndexOp.from_index(index)))

    tenant_tables = [name for name in names
                     if "tenant_id" in Base.metadata.tables[name].c]
    if domain == CATALOG:
        tenant_tables = [name for name in tenant_tables
                         if name != "platform_category_mappings"]
    for name in tenant_tables:
        quoted = f'"{name}"'
        tenant_policy = (
            f"CREATE POLICY tenant_isolation ON {quoted} USING "
            "(tenant_id = current_setting('app.tenant_id', true) "
            "OR current_setting('app.is_service', true) = 'true') "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true) "
            "OR current_setting('app.is_service', true) = 'true')"
        )
        upgrade.extend([
            f'op.execute({f"ALTER TABLE {quoted} ENABLE ROW LEVEL SECURITY"!r})',
            f'op.execute({f"ALTER TABLE {quoted} FORCE ROW LEVEL SECURITY"!r})',
            f'op.execute({tenant_policy!r})',
        ])

    if domain == CATALOG:
        search_vector_sql = """ALTER TABLE products ADD COLUMN search_vector tsvector
GENERATED ALWAYS AS (
  to_tsvector(
    'simple'::regconfig,
    coalesce(name, '') || ' ' ||
    coalesce(description, '') || ' ' ||
    coalesce(tags::text, '')
  )
) STORED"""
        upgrade.extend([
            'op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")',
            f"op.execute({search_vector_sql!r})",
            'op.execute("CREATE INDEX ix_products_name_trgm ON products USING gin "',
            '           "(name gin_trgm_ops)")',
            'op.execute("CREATE INDEX ix_products_description_trgm ON products "',
            '           "USING gin (description gin_trgm_ops)")',
            'op.execute("CREATE INDEX ix_products_search_vector ON products USING gin "',
            '           "(search_vector)")',
        ])
        for table, condition in (("products", "active IS TRUE"),
                                 ("product_variants", "active IS TRUE"),
                                 ("product_reviews", "status = 'published'")):
            policy = (
                f"CREATE POLICY marketplace_public_read ON \"{table}\" FOR SELECT "
                f"USING ({condition} AND COALESCE(NULLIF("
                "current_setting('app.public_seller_ids', true), ''), '[]')::jsonb ? tenant_id)"
            )
            upgrade.append(f"op.execute({policy!r})")
        mapping = '"platform_category_mappings"'
        mapping_read_policy = (
            f"CREATE POLICY platform_mapping_read ON {mapping} FOR SELECT USING "
            "(current_user IN ('catalog_runtime', 'catalog_platform_mapping_runtime') "
            "AND tenant_id = current_setting('app.tenant_id', true))"
        )
        mapping_write_policy = (
            f"CREATE POLICY platform_mapping_write ON {mapping} FOR ALL USING "
            "(current_user = 'catalog_platform_mapping_runtime' "
            "AND tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (current_user = 'catalog_platform_mapping_runtime' "
            "AND tenant_id = current_setting('app.tenant_id', true))"
        )
        upgrade.extend([
            f'op.execute({f"ALTER TABLE {mapping} ENABLE ROW LEVEL SECURITY"!r})',
            f'op.execute({f"ALTER TABLE {mapping} FORCE ROW LEVEL SECURITY"!r})',
            f'op.execute({mapping_read_policy!r})',
            f'op.execute({mapping_write_policy!r})',
        ])

    revision = f"commerce_{domain}_0001"
    imports = sorted(autogen.imports)
    import_block = "\n".join(imports)
    body = "\n".join(f"    {line}" if line else "" for line in upgrade)
    downgrade = "\n".join(
        f'    op.drop_table("{name}")' for name in reversed([t.name for t in ordered]))
    return f'''"""Frozen initial Commerce {domain} schema baseline.

Generated by MAPstore.scripts.commerce_migration_baselines; review the
generated operations and do not regenerate after a database has stamped it.
"""
from alembic import op
import sqlalchemy as sa
{import_block}

revision = "{revision}"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
{body}


def downgrade() -> None:
{downgrade}
'''


def render_baselines(*, dialect: str = "postgresql") -> dict[str, str]:
    """Return generated initial revisions keyed by Commerce owner domain."""
    # These tables arrived after immutable 0001; they have additive revisions.
    later_tables = {"seller_shops", "seller_shop_events", "catalog_management_audits",
                    "order_management_audits"}
    return {domain: _render_owner(domain, tuple(name for name in names if name not in later_tables), dialect=dialect)
            for domain, names in _owner_tables().items()}


def write_baselines(*, check: bool = False, dialect: str = "postgresql") -> bool:
    """Write baselines, or check generated files for drift without modifying."""
    rendered = render_baselines(dialect=dialect)
    mismatches = []
    for domain, source in rendered.items():
        revision = f"commerce_{domain}_0001"
        path = ROOT / "MAPstore" / "migrations" / domain / "versions" / f"{revision}_initial.py"
        if check:
            if not path.is_file() or path.read_text() != source:
                mismatches.append(str(path.relative_to(ROOT)))
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
        (path.parent.parent / "__init__.py").touch(exist_ok=True)
        (path.parent / "__init__.py").touch(exist_ok=True)
    if check and mismatches:
        print("Commerce baseline drift: " + ", ".join(mismatches), file=sys.stderr)
        return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    return 0 if write_baselines(check=args.check) else 1


if __name__ == "__main__":
    raise SystemExit(main())
