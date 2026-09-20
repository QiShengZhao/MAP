# T09 buyer discovery brand-filter acceptance

## Scope

This change closes the one verified discovery gap: buyer search and category lists did not expose or apply a brand filter. Brand is sourced from the existing Catalog attribute contract (`ShopAttributeDef.key = "brand"` and `ProductAttribute.value_json.value`); no title or specification guessing is used.

The public Catalog endpoints accept `brand` on `/v1/shop/marketplace/products` and `/v1/shop/products`. The hard brand predicate is applied before search result counting, suggestions, and pagination. The response exposes real scoped brand values under `facets.brands` for the Shopfront control.

Shopfront parses `brand` from the URL, writes changes back to the URL, deletes `page` when the brand changes, and clears the brand from the category page without enabling unrelated filters. Missing price parameters remain omitted instead of becoming zero.

## Verification

Dedicated files:

- `backend/tests/test_buyer_discovery_brand_filter.py`
- `MAPstore/webfront/apps/shopfront/src/lib/catalog-brand-filter.contract.mjs`
- `backend/tests/buyer_discovery_local_harness.py`
- `backend/tests/buyer_discovery_seed.py`
- `backend/tests/buyer_discovery_acceptance_runner.mjs`
- `backend/tests/buyer_discovery_real.playwright.mjs`

Backend regression: `3 passed`, including the existing platform category mapping test that exercises mapped merchant/category hard filtering on SQLite. The tuple-IN binding failure was corrected to a portable disjunction that preserves every mapped `(tenant_id, category_id)` pair.

Real browser command:

```text
node backend/tests/buyer_discovery_acceptance_runner.mjs
```

Final result: `48/48` assertions passed across search and category pages at 1440px and 390px. The run verified URL restoration for `q`, `category`, `min_price_cents`, `max_price_cents`, `in_stock`, `min_rating`, and `page`; real brand facet rendering; server-side brand filtering before pagination; page reset; existing-filter retention; shareable empty results; empty-result recovery; and zero browser runtime errors.

Evidence:

- `/private/tmp/map-t09-buyer-discovery/evidence.json`
- `/private/tmp/map-t09-buyer-discovery/evidence-desktop-1440.png`
- `/private/tmp/map-t09-buyer-discovery/evidence-mobile-390.png`

Preserved failures include the original 1 failed/1 passed SQLite tuple-binding run, the initial root `/search` acceptance path failure, the DOM card-count timing failures, the missing-price-to-zero recovery failure, and the category fixture mismatch. None of these failure records were overwritten by the final evidence.
