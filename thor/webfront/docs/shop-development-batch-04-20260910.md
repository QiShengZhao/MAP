# Shop development batch 04 / 2026-09-10

## Scope

Continue the full development plan without treating previous batches as full
completion. ERP is desktop-browser web only; buyer Shopfront supports mobile.
No commit, push, deployment or production write is authorized in this batch.

## Work packages and executable prompts

### T09: actual collection binding browser acceptance

Owner: Terra / Hume. Publish actual merchant-scoped collection modules through
local ERP and load the buyer storefront. Use two isolated merchants with real
category and product rows to demonstrate correct category and merchant binding,
empty/deleted bindings and network errors. Do not replace service responses with
mock payloads. Record screenshots/results and clean up temporary services.
Current status: running; previous source-pattern contract is not browser evidence.

### T16: merchant journal entry and scoped article browsing

Owner: main. Provide merchant journal routes and a store entry using existing
published article list/detail APIs. Carry the merchant identity through pagination,
article detail and related-product queries. Preserve exact seller/SKU product
links and separate platform content routes. No static article or product fallback.

Implemented routes: `/shop/:slug/journal` and `/shop/:slug/journal/:article`.
Changed: Shopfront `App.tsx`, `pages/ShopPage.tsx`,
`components/blog-product-shelf.tsx`; new `pages/ShopJournalPage.tsx`,
`lib/shop-journal.ts`, `lib/shop-journal.test.mjs`.
Four routing/pagination helper tests passed. Full acceptance is not yet claimed.

### T16: real journal isolation and product-link acceptance

Owner: Terra / Erdos. Use isolated real service/database fixtures for two merchants
with the same article slug, multiple pages of articles, unpublished drafts and
actual related products. Browse merchant entry -> article -> seller/SKU product
link, and exercise pagination, draft 404 and network failure/retry. No fabricated
API success payloads. Record outcomes and clean up the environment.

## Reported corrections awaiting user decision

- Third-batch publication log cache does not refresh after publication; real
  version-difference UI passed before the actor-log assertion failed.
- Quotation DOM test harness cannot assign Node 24's getter-only navigator.

These reports are not silently marked complete while independent work proceeds.

## Main-thread build evidence

Shopfront typecheck and production build exited 0 after merchant journal changes.
The build generated a separate `ShopJournalPage` chunk and updated
`MAPstore/static/store`. The existing Vite future native-config `__dirname`
advisory was non-fatal. This is local build evidence, not browser or production
acceptance. Two real-service browser work packages remain in progress.

## T16 real-service browser result: 17 passed, 1 failed

Erdos ran the new `backend/tests/shop_journal_local_harness.py` and
`backend/tests/shop_journal_playwright.cjs`. Two merchants with matching article
slugs remained isolated; 12+2 server pagination, exact seller/SKU product links,
draft 404, and list/detail network error and retry checks passed.

The related-product shelf network-failure check failed: the existing
`components/blog-product-shelf.tsx` silently hides itself without a visible error
or retry action. No product correction was applied during acceptance. This is
not an accepted complete T16 journey. The defect was reported to the user.
Evidence: `/tmp/map-shop-journal-acceptance/evidence.json` and
`related-products-error.png`. Temporary services stopped and the harness removed
its database. The run exited 1 despite the other 17 passing checks.

## T09 real-service browser run did not pass

The real harness published two collection releases and served ERP/Shopfront.
The first core bound-collection assertion failed; later empty/retired/cross-shop
and network-error assertions were not reached. Services and temporary databases
were cleaned. Evidence: `/tmp/map-shopfront-collection-acceptance/evidence.json`.

Focused failure analysis found the script requires `Bound Product One` while
excluding `Bound Product Two`, but the actual public API defaults to creation
order descending with an ID tie-breaker, not a promise that Product One comes
first. The captured request correctly carried shop, category and limit=1 and
returned HTTP 200, but response bodies were not captured. Thus the test includes
an unsupported ordering assumption; the exact rendered failure cause is not yet
proven and the collection journey is still unaccepted. No production change or
test-assertion relaxation was made in this analysis.

## Resumed-goal merchant journal correction passed

Erdos replaced the related-product shelf's silent failure with explicit loading,
error and retry states. Query identity includes shop/article, and old requests
are cancelled so merchant/article switches cannot display stale bindings. The
real-service journal Playwright now passes all 18 checks, including network
failure, loading and restoration of the actual A-store SKU after retry. Shopfront
typecheck passed. Temporary services and database were cleaned. Evidence:
`/tmp/map-shop-journal-acceptance/evidence.json` and `related-products-retry.png`.
This resolves the previous shelf failure; it does not imply all T16 capabilities
or production delivery are complete.

## Quotation DOM lifecycle fixture corrected and passed

Faraday corrected the Node 24 global setup and teardown. The dedicated
`src/api/shipping-quote.lifecycle.contract.mjs` mounted actual useShippingQuote
with React DOM and React Query and passed 12 assertions, exiting 0. Controlled
asynchronous quote fixtures exercised US -> CA cancellation, an aborted response
arriving late without appearing in the newer UI, SKU/quantity replacement,
hidden old cost and disabled submission during revalidation, and currency
mismatch keeping the DOM gate disabled. QueryClient, Vite and temporary globals
were cleaned up. This is client lifecycle evidence, not a real quote API call,
full CheckoutPage mount or real-business browser acceptance.
