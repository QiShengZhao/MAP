"""PostgreSQL search DDL shared by Alembic and Catalog-only bootstrap."""
from sqlalchemy import inspect, text

_TABLE = "products"
_COL = "search_vector"
_IDX_NAME = "ix_products_name_trgm"
_IDX_DESC = "ix_products_description_trgm"
_IDX_VEC = "ix_products_search_vector"

_SEARCH_VECTOR_SQL = """
ALTER TABLE products ADD COLUMN search_vector tsvector
GENERATED ALWAYS AS (
  to_tsvector(
    'simple'::regconfig,
    coalesce(name, '') || ' ' ||
    coalesce(description, '') || ' ' ||
    coalesce(tags::text, '')
  )
) STORED
"""


def apply_upgrade(bind) -> None:
    """Idempotent; no-op on non-PostgreSQL (SQLite tests)."""
    if bind.dialect.name != "postgresql":
        return
    insp = inspect(bind)
    if not insp.has_table(_TABLE):
        return
    bind.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
    indexes = {i["name"] for i in insp.get_indexes(_TABLE)}
    if _IDX_NAME not in indexes:
        bind.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_products_name_trgm "
            "ON products USING gin (name gin_trgm_ops)"
        ))
    if _IDX_DESC not in indexes:
        bind.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_products_description_trgm "
            "ON products USING gin (description gin_trgm_ops)"
        ))
    cols = {c["name"] for c in insp.get_columns(_TABLE)}
    if _COL not in cols:
        bind.execute(text(_SEARCH_VECTOR_SQL))
    indexes = {i["name"] for i in inspect(bind).get_indexes(_TABLE)}
    if _IDX_VEC not in indexes:
        bind.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_products_search_vector "
            "ON products USING gin (search_vector)"
        ))


def apply_downgrade(bind) -> None:
    if bind.dialect.name != "postgresql":
        return
    insp = inspect(bind)
    if not insp.has_table(_TABLE):
        return
    indexes = {i["name"] for i in insp.get_indexes(_TABLE)}
    for name in (_IDX_VEC, _IDX_NAME, _IDX_DESC):
        if name in indexes:
            bind.execute(text(f"DROP INDEX IF EXISTS {name}"))
    cols = {c["name"] for c in inspect(bind).get_columns(_TABLE)}
    if _COL in cols:
        bind.execute(text("ALTER TABLE products DROP COLUMN search_vector"))



def search_schema_issues(bind) -> list[str]:
    """Read-only release gate for the Catalog search prerequisites."""
    if bind.dialect.name != 'postgresql':
        return []
    insp = inspect(bind)
    if not insp.has_table(_TABLE):
        return ['products table missing']
    issues = []
    columns = {c['name']: c for c in insp.get_columns(_TABLE)}
    vector = columns.get(_COL)
    if not vector or not vector.get('computed', {}).get('persisted'):
        issues.append('products.search_vector stored generated column missing')
    if not bind.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm')")):
        issues.append('pg_trgm extension missing')
    indexes = {i['name'] for i in insp.get_indexes(_TABLE)}
    for name in (_IDX_NAME, _IDX_DESC, _IDX_VEC):
        if name not in indexes:
            issues.append(f'{name} missing')
    return issues
