# T09 buyer discovery attribute filter: PostgreSQL scale evidence

Date: 2026-09-11

## Scope

This check covers the Catalog query path used by brand plus dynamic
`ShopAttributeDef` / `ProductAttribute` filters. It does not change Shopfront,
shared types, README, or the unified runner.

## Isolation

- PostgreSQL: `127.0.0.1:55439/postgres`, role `map_test`
- Schema: generated per run as `t09_attr_plan_<uuid>`
- Fixture: 12,000 products in the target tenant and 3,000 products in a
  separate tenant, with separate brand and voltage definitions
- Cleanup: the test drops the temporary index and schema in `finally`
- No fixed schema or shared data is used

## Evidence

Command:

```text
T09_PG_QUERY_PLAN_URL=postgresql+asyncpg://map_test@127.0.0.1:55439/postgres PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_buyer_discovery_attribute_query_plan_pg.py
```

Result: `1 passed`.

The machine-readable plan is at
`/private/tmp/map-t09-pg-query-plan/report.json`.

- Combined tenant, category, brand and attribute filter total: `200`
- Stable page read: `40` rows after offset `40`
- Target tenant isolation: every returned row belongs to the target tenant
- Dynamic attribute options: one SQL SELECT, values `110V` and `220V`
- Before the fix: `product_attributes` used `Bitmap Heap Scan` over `4,000`
  rows from the broad `attribute_def_id` index and filtered normalized values
- After the fix: `product_attributes` uses
  `ix_shop_catalog_product_attr_value`; the index returns the narrowed
  candidate set and removes the broad value filter from the heap node
- The four-row attribute-definition table still uses its primary key; no
  definition-table migration was justified
- No per-product attribute-options query was observed; the batch read counted
  exactly one SELECT

## Minimal migration and rollback

Migration [20260911_0200_catalog_attribute_filter_indexes.py](/Users/feifei/MAP/backend/alembic/versions/20260911_0200_catalog_attribute_filter_indexes.py)
adds one PostgreSQL-only expression index covering tenant, definition, the
same normalized value expression as the query, and product id. SQLite is a
no-op for this migration and keeps the existing portable query semantics.

The PG test invokes the actual migration `upgrade()` and `downgrade()` inside
the random schema. After downgrade, both `to_regclass` checks return `NULL`,
then the schema is dropped. No deployment was performed.
