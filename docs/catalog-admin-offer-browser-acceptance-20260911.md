# CatalogAdmin Offer governance browser acceptance

The dedicated acceptance entry is `backend/tests/catalog_admin_offer_playwright.mjs`. It imports the absolute Codex Playwright runtime and uses only real Shopfront HTTP responses. It does not intercept routes or manufacture responses.

Required inputs are a running isolated Shopfront/Catalog service at `T11_CATALOG_ADMIN_BASE`, a real platform-admin login, a real ordinary-merchant login, and isolated Offer data. Evidence is written to `T11_OFFER_EVIDENCE` or `/private/tmp/map-t11-catalog-admin-offer/evidence.json`.

The script checks real Offer pagination, batch validation, source-quality rendering through the returned validation result, audit-history loading and pagination, browser runtime errors, and ordinary-merchant denial. Approval/revocation require an isolated fixture whose exact SKU and current identity snapshot are available to the UI; the script never bypasses those gates.

## Final isolated run

The dedicated runner `backend/tests/catalog_admin_offer_acceptance_runner.mjs` starts the isolated API mesh on `8898`, Shopfront on `5898`, seeds the fixture through `backend/tests/catalog_admin_offer_seed.py`, and invokes the acceptance script with the absolute Playwright runtime. No browser route interception or `route.fulfill` is used.

Command:

```text
node backend/tests/catalog_admin_offer_acceptance_runner.mjs
```

Result: 9/9 assertions passed. Real responses covered paginated Offer GET, batch validation, audit history GET on pages 1 and 2, complete source-quality approval, persisted revoke, invalid revoke rejection with HTTP 422, zero browser runtime errors, and ordinary merchant denial. Evidence: `/private/tmp/map-t11-catalog-admin-offer/evidence.json`; screenshot: `/private/tmp/map-t11-catalog-admin-offer/evidence.png`.

The first connection-refused evidence remains at `docs/catalog-admin-offer-browser-acceptance-connection-refused-20260911.json`. The only T11 harness defect found during rerun was fixture tenant lookup by an assumed slug; it was corrected to resolve the merchant tenant through the real registered user membership before the successful rerun.
