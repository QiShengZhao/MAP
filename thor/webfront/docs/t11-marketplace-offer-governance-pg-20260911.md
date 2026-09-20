# T11 marketplace offer governance acceptance

## Scope

This acceptance covers immutable approval and revoke history, operator/reason/snapshot traceability, platform-admin display, PostgreSQL row-level isolation, and stable history pagination. Batch validation remains read-only and does not create fabricated audit events.

## Evidence

- `backend/tests/test_marketplace_offers.py` covers approval reason validation, exact-SKU snapshot conflict (`409`), revoke behavior, and history API data.
- `backend/tests/catalog_admin_offer_playwright.mjs` covers the real platform-admin Shopfront page, approval reason entry, history operator display, history pagination, batch validation, revoke, and ordinary merchant authorization.
- `backend/tests/test_marketplace_offer_governance_pg.py` creates a random schema on local PostgreSQL `127.0.0.1:55439`, applies the real governance migrations, inserts 26 same-timestamp history rows, rejects UPDATE/DELETE through the immutable trigger, rejects merchant writes through forced RLS, verifies deterministic `(created_at DESC, id DESC)` pagination, and executes migration downgrade.
- The machine-readable PG result is written to `/private/tmp/map-t11-offer-governance-pg/report.json`.

## Commands

```text
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_marketplace_offers.py
T11_OFFER_GOVERNANCE_PG_URL=postgresql+asyncpg://map_test@127.0.0.1:55439/postgres PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_marketplace_offer_governance_pg.py
node backend/tests/catalog_admin_offer_acceptance_runner.mjs
```

No deployment is performed. README, the shared runner, buyer filtering, shared types, and shared i18n are outside this T11 change.
