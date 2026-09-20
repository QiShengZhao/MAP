# T07 storefront presets stage report

## Scope

Added three controlled, editor-applied presets: 商品密集型 (`product_grid`), 品牌展示型 (`brand`), and 活动促销型 (`campaign`). They use only the existing `hero` and `grid` registry modules and the existing `global-discovery-v1` / `crafted-parcel-v1` buyer-delivered artwork paths. No price, sale, discount, countdown, inventory, merchant claim, or product image is authored by the preset.

The preset action writes the same draft shape used by the existing editor, so existing module editing, save, preview, publish, release history, and buyer rendering remain the source of truth. Platform navigation, cart, and key buying information remain outside the editable module list in the existing storefront shell.

## Ownership

Only the ERP editor-state preset factory, the ERP storefront editor integration, this dedicated unit test, and the dedicated Playwright script were changed. README and shared/backend files remain owned by the main agent.

## Verification

- Dedicated preset unit test: `node --test MAPstore/webfront/apps/erp/src/storefront/storefront-presets.test.cjs` -> 2 passed, 0 failed.
- Typecheck: `npm run typecheck --workspace=@map/erp` -> passed (`tsc --noEmit`).
- Dedicated services used without touching shared ports: isolated API `8297`, Shopfront `5298`, ERP `5275`; API used a fresh temporary SQLite database per final run.
- Real Playwright: `T07_ERP_BASE=http://127.0.0.1:5275 T07_SHOP_BASE=http://127.0.0.1:5298/store node MAPstore/webfront/scripts/verify-storefront-presets-playwright.cjs` -> `22/22` passed, Chrome channel `chrome`, real API responses only, no `route.fulfill`.
- Coverage: all three preset selections; real draft saves, previews, and releases 1/2/3; buyer desktop `1440`; buyer mobile `390`; platform navigation and cart; real no-product empty state; no fabricated price/sales/discount/countdown text; no horizontal overflow; no runtime or console errors.
- Final screenshots: `/private/tmp/map-t07-real-playwright-1789097413783/erp-editor-1440.png`, `/private/tmp/map-t07-real-playwright-1789097413783/buyer-desktop-1440.png`, `/private/tmp/map-t07-real-playwright-1789097413783/buyer-mobile-390.png`.
- Earlier failed runs remain preserved in their timestamped `/private/tmp/map-t07-real-playwright-*` directories and were not overwritten.
- Existing homepage evidence and failures remain in their original paths and were not overwritten.
