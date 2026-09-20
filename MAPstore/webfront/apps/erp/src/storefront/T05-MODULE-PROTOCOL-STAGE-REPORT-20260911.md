# T05 module protocol consistency stage report

Date: 2026-09-11

## Scope

- Canonical matrix: `/Users/feifei/MAP/docs/storefront-module-support-matrix.json`.
- Backend authority: `MAPstore/services/shop_erp/storefront_publishing.py:MODULE_REGISTRY` and `validate_layout`.
- Editable and publishable module types are exactly `hero`, `grid`, `collection`, and `rich_text`, with schema version `1`.
- Shopfront compatibility aliases `image_banner`, `about`, `contact`, and `policy_links` remain renderer-only and are not authorable or publishable.
- Unknown modules and higher schema versions are preserved read-only in ERP, rejected by the publish gate, and fail closed in the buyer renderer.
- Catalog bindings remain scoped by shop and destination, and only published/available facts are rendered. URLs are constrained to safe relative or HTTP(S) values; rich text markup is rejected.

## Changes

- Added the machine-checkable support matrix JSON.
- Added matching ERP field presentation metadata for `columns`, `collection_handle`, and `activity_handle`.
- Added ERP/Shopfront source contract test and backend registry/security contract test.
- Added `verify-storefront-module-matrix-playwright.cjs`, using the absolute Playwright runtime and Chrome channel.

## Results

- ERP matrix contract: `4/4 passed`.
- Backend matrix/security contract: `1 passed`.
- ERP typecheck: exit `0`.
- Shopfront typecheck: exit `0`.
- Real Playwright: `6/6 passed` against isolated real ERP API `18208`, ERP Vite `15208`, and Shopfront Vite `15298`.
- Real browser coverage: authenticated workspace registry, exact four-module registry match, ERP `1440px`, Shopfront `1440px` and `390px`, screenshots, no horizontal overflow, no page errors, and no console errors.

Evidence: `/private/tmp/map-t05-module-matrix-evidence-final-v2/`

## Preserved failure evidence

- `/private/tmp/map-t05-module-matrix-evidence-final/` was not marked as passing: its first run returned real workspace `401` because the harness fetch omitted the ERP `map.erp.session` bearer token. The harness was corrected to reuse the logged-in session; the second run passed without mocking or `route.fulfill`.
- The isolated services were stopped after the final run. No deployment or commit was performed.

## Coverage boundary

The real browser run proves the live registry/API session and responsive shell are consistent. The per-module field, unknown, higher-version, URL, and rich-text protocol guarantees are covered by the backend/ERP/Shopfront machine contracts; no claim is made that this run independently exercised every catalog binding with populated merchant data.
