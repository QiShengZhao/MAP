# Commerce frontend reproducibility and checkout evidence

Final sequential verification: **68/68 groups passed**, no failures or unrun groups (63 unit groups, 2 application typechecks, 3 build checks). See `frontend.json` and `frontend-run.txt`. Executed 2026-09-22 07:58:14–07:59:14 UTC with Node v24.6.0 and npm 11.5.1.

## Commands and results

Working directory: `/Users/feifei/MAP/MAPstore/webfront`.

- Original reproduction: `npm run verify:shop-development -- --scope unit --output /tmp/commerce-unit-before-20260922.json` failed 0/62 groups with `MODULE_NOT_FOUND: jsdom`, resolving from `/private/tmp/map-support-dom/package.json`. The original report is preserved as `frontend-before.json`.
- Clean installation: `npm ci --no-audit --no-fund --prefer-offline --fetch-timeout=120000 --fetch-retries=2` exited 0 and installed 263 packages. The lockfile was generated from an empty dependency tree and includes native platform variants rather than relying on the existing Mac installation. A prior short network timeout omitted an optional Rolldown binding; the successful clean reinstall and complete test/build runs verified that it was actually installed.
- All workspace typechecks: `npm run typecheck` exited 0 for shared, ERP, and Shopfront. See `frontend-all-typechecks.txt`.
- Mounted checkout: from `apps/shopfront`, `node --experimental-strip-types --test src/lib/pending-checkout.behavior.test.mjs` passed 8/8 tests. See `frontend-checkout-snapshot.txt`.
- Canonical Shopfront build: `npm run build:shopfront`, followed by `npm run verify:production-mock-gate --workspace @shop/shopfront`, both exited 0. The gate scanned 118 actual canonical output files. See `frontend-canonical-build.txt`.
- Final unified verification: `npm run verify:development -- --keep-going --build-dir /tmp/commerce-frontend-build.jVKZIb --output /Users/feifei/MAP/docs/verification/commerce-20260922/frontend.json` exited 0. All 68 groups ran sequentially. The temporary Shopfront gate also scanned 118 files.
- The canonical compiled checkout forwards `quote_snapshot` from the server response, and its shared compiled guard requires schema version 1 and matching quote identity. See `frontend-canonical-snapshot.txt`.
- `git diff --check -- MAPstore/webfront` passed.

## Changes and limits

Declared jsdom, esbuild, Playwright, and TypeScript as repository test dependencies and added a portable npm lockfile. Nine DOM tests now import jsdom normally. Verification scripts resolve dependencies within Commerce instead of the removed root frontend or a developer-specific runtime. Node minimum is consistently 22.12. The development runner has a matching command alias, includes the main agent's landed-cost contract, supports temporary output directories, and optionally continues after failures while retaining a failed report and nonzero exit.

The Vite public-asset copy and mock scan now use the resolved build output directory. Temporary builds were verified to leave tracked static assets unchanged before the separately authorized canonical Shopfront rebuild. Tracked ERP output was not rebuilt. ERP remains desktop-only.

Checkout subtests verify exact server snapshot object identity (including opaque nested facts), disabled submission for missing/mismatched snapshots, rejection of direct submit events, preservation of the idempotency key, and retention of the cart until payment confirmation. They use isolated fixtures and make no live order or payment claims.

Stale tests were repaired against existing implementation: the module matrix moved to `thor/webfront/docs`; commit `ad7a55e` replaced the old image hero with the search-led homepage and campaign rail; the consent panel gained a conditional class. Ledger, asset existence, responsive-image, labeled search, accessibility, and business/security assertions remain enforced.

Warnings: npm reports the transitive `whatwg-encoding@3.1.1` deprecation. Vite reports existing `__dirname` usage as incompatible with a future native config-loader default. An earlier contended temporary build also emitted plugin timing diagnostics; the final unified build had no timing diagnostic. No warning was suppressed. No unrelated functional failures remained in the 68-group run. Browser acceptance scripts and the auxiliary esbuild-based verification scripts were not executed; their dependency-loading changes are not browser or live-service acceptance evidence.

No commits, deployment, or README edits were made by this worker. Main-agent source edits to API types/client, checkout page, shipping-quote helpers, and the landed-cost contract were preserved and exercised by the tests and rebuilt Shopfront bundle. Process inspection after the exploratory build identified no orphaned children from this worker; other workers' busy Node processes were left untouched.

## Exact owned frontend files

Paths below are relative to `/Users/feifei/MAP/MAPstore/webfront` (29 files):

- `package.json`
- `package-lock.json`
- `apps/erp/src/components/OpeningReadinessChecklist.behavior.test.mjs`
- `apps/erp/src/storefront/storefront-module-matrix.test.cjs`
- `apps/shopfront/src/components/OfferPriceBreakdown.behavior.test.mjs`
- `apps/shopfront/src/components/RefundSummaryPanel.behavior.test.mjs`
- `apps/shopfront/src/components/analytics-consent-ui.contract.mjs`
- `apps/shopfront/src/components/cart-drawer.behavior.test.mjs`
- `apps/shopfront/src/components/home.behavior.test.mjs`
- `apps/shopfront/src/components/home.component.behavior.test.mjs`
- `apps/shopfront/src/components/ui-image.behavior.test.mjs`
- `apps/shopfront/src/components/visual-assets.behavior.test.cjs`
- `apps/shopfront/src/lib/pending-checkout.behavior.test.mjs`
- `apps/shopfront/src/lib/production-mock-gate.contract.mjs`
- `apps/shopfront/src/pages/CatalogAdminPage.platform-category-mappings.behavior.test.mjs`
- `apps/shopfront/src/pages/MerchantsPage.behavior.test.mjs`
- `apps/shopfront/vite.config.ts`
- `scripts/verify-buyer-support.cjs`
- `scripts/verify-erp-accounts.cjs`
- `scripts/verify-homepage-real-playwright.mjs`
- `scripts/verify-marketing-render.cjs`
- `scripts/verify-shop-development.mjs`
- `scripts/verify-shopfront-ui-accessibility-playwright.mjs`
- `scripts/verify-storefront-module-matrix-playwright.cjs`
- `scripts/verify-storefront-presets-playwright.cjs`
- `scripts/verify-storefront-sort-playwright.cjs`
- `scripts/verify-storefront-unknown-module-playwright.cjs`
- `scripts/verify-support-desk.cjs`
- `scripts/verify-visual-assets-playwright.mjs`

## Canonical generated files

`/Users/feifei/MAP/MAPstore/static/store/index.html` was updated. These generated assets under its `assets/` directory were replaced by the normal build; old versions remain recoverable from Git:

| Removed old filename | New filename |
| --- | --- |
| `CatalogAdminPage-cMB2W61Z.js` | `CatalogAdminPage-DCLQB5ZI.js` |
| `MerchantsPage-BrHfs2_h.js` | `MerchantsPage-DqXf0Sjc.js` |
| `ShopJournalPage-uZzjxrYQ.js` | `ShopJournalPage-QFZfTt2C.js` |
| `ShopPage--snUEvz2.js` | `ShopPage-Cg06zPj5.js` |
| `ShopPolicyPage-Bo21ru-j.js` | `ShopPolicyPage-Bj0oVV9-.js` |
| `blog-product-shelf-fh65T8Ok.js` | `blog-product-shelf-CVtq3of1.js` |
| `catalog-controls-DVfS0nlr.js` | `catalog-controls-CTe4guCQ.js` |
| `content-Q0nFnm8a.js` | `content-DPOUVHdf.js` |
| `index-4THISrbH.js` | `index-PChqkXr1.js` |
| `query-vendor-BGRrQ5DN.js` | `query-vendor-B8tWBHgq.js` |
| `react-vendor-C-IikG7p.js` | `react-vendor-BpVSLF2Y.js` |
| `schema-FijS9k8L.js` | `schema-1O7U89Wq.js` |
| `shop-CZpZiWvi.js` | `shop-BY2RePNs.js` |
| `ui-D7Tauu9c.js` | `ui-BZBHLssV.js` |
