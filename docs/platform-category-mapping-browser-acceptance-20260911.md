# Platform category mapping browser acceptance

This evidence covers the real Shopfront desktop `CatalogAdminPage` mapping flow against an isolated ASGI service mesh and temporary SQLite databases. The browser uses the real GET/PUT/DELETE endpoints; no route interception, `route.fulfill`, API fixtures, or synthetic success responses are used.

Scope:

- Platform administrator loads live platform categories, merchant shops, merchant categories, and existing mappings.
- The administrator creates a mapping, edits it to a different merchant category, and observes the persisted result in the rendered page.
- An ordinary merchant is denied access to the page/API.
- A platform administrator attempting to map a merchant-A shop to a merchant-B category is rejected and the foreign category is not displayed.
- The administrator deletes the mapping and observes the real empty state.

Runtime ports are dedicated to this acceptance only: API `8897`, Shopfront Vite `5897`. It does not use `8197`, `5198`, `8817`, `5817`, or PostgreSQL `55439`.

Evidence output: `/private/tmp/map-platform-category-mapping/evidence.json` and `/private/tmp/map-platform-category-mapping/evidence.png`.
## Follow-up result (2026-09-11)

The strict real-browser rerun confirmed that the deletion issue is not owned by `CatalogAdminPage`. The real DELETE returned success, but the subsequent real GET still returned a non-empty `mappings` list; the Playwright assertion intentionally failed at that point, before accepting the UI empty state. No `CatalogAdminPage` patch was retained, and the real empty-state assertion was not weakened.

Preserved evidence:

- Previous UI-empty-state failure: `/private/tmp/map-platform-category-mapping/evidence.json`
- Rerun evidence: `/private/tmp/map-platform-category-mapping-rerun/evidence.json`
- Strict GET-after-DELETE evidence: `/private/tmp/map-platform-category-mapping-final/evidence.json`

The dedicated 8897/5897 services were stopped after the run. No shared 8197/5198, 8817/5817, or protected PostgreSQL data was touched. An accessible Aristotle task was not discoverable, so no direct task notification could be sent.

## T14 runner suitability

The existing OpeningReadinessChecklist contract and behavior tests are already included in `verify-shop-development`. The new backend test and real two-merchant Playwright acceptance require an isolated API/Vite service pair and therefore remain a manual gate rather than a unified-runner entry.

Exact commands:

```sh
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_opening_readiness.py
cd /Users/feifei/MAP/MAPstore/webfront && npm run verify:shop-development
MAP_PLAYWRIGHT_MODULE=/opt/homebrew/lib/node_modules/@playwright/mcp/node_modules/playwright OPENING_READINESS_ERP=http://127.0.0.1:5297 OPENING_READINESS_EVIDENCE=/private/tmp/map-opening-readiness-real/evidence.json node /Users/feifei/MAP/backend/tests/opening_readiness_real_playwright.cjs
```

The real Playwright command assumes the dedicated readiness harness is serving on `8297` and ERP Vite on `5297`; the harness and Vite startup commands are intentionally kept outside the shared runner.

## DELETE follow-up and backend fix (2026-09-11)

Request trace and independent Catalog-session facts identified the original failure as a PUT update-semantic bug, not DELETE commit failure, cache, read/write split, or fixture reseeding. The PUT path looked up an existing mapping by the new merchant category, so changing merchant A from its original category inserted a second row. DELETE then correctly removed one row while GET correctly returned the other row.

The minimal backend fix makes PUT locate the existing row by `(platform tenant, platform category, merchant tenant)` and update `merchant_category_id` in place. The dedicated regression now asserts the mapping ID is stable, the update does not increase row count, DELETE followed by GET retains only the other merchant, and repeated DELETE returns 404.

Final real-browser evidence:

- Playwright result and screenshot: `/private/tmp/map-platform-category-mapping-fixed/evidence-verified.json` and `/private/tmp/map-platform-category-mapping-fixed/evidence-verified.png`
- Request log plus independent database facts: `/private/tmp/map-platform-category-mapping-fixed/mapping-request-trace-verified.json`
- Backend regression: `2 passed` for `backend/tests/test_platform_category_mappings.py`

The final trace records A update reusing one ID, A DELETE leaving one B row, repeated DELETE returning 404 without changing the database, B DELETE leaving zero rows, and the final GET returning zero rows. The browser run also verified merchant DELETE 403, cross-merchant PUT 404, no runtime errors, and the actual post-reload empty state. The dedicated 8901/5901 services were stopped afterward.
