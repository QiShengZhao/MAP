# Shop development batch 03 / 2026-09-10

## Scope and ownership

ERP remains a desktop-browser web product. Buyer Shopfront supports desktop and
mobile; storefront-editor mobile preview remains a buyer preview. No production
write, deployment, commit or push is included in this batch.

| Work package | Owner | Concrete delivery |
| --- | --- | --- |
| T10 | Terra / Hume | Explainable immutable publication differences and publication log |
| T12 | Terra / Faraday | Destination / SKU / quantity quotation invalidation and race safety |
| T14 buyer policy connection | Main | Merchant-scoped published returns page and store entry |
| Policy end-to-end acceptance | Terra / Erdos | Local real-service publish-to-buyer browser checks |

## Buyer policy implementation

- Route: `/shop/:slug/policy/returns`, linked from the merchant storefront.
- Source: existing public storefront API with explicit shop and destination.
- Only immutable releases with visible rich-text policy sections are displayed.
- No static platform policy, legacy CMS variant or mock fallback is substituted.
- Query identity includes merchant, destination and language. Loading, missing
  publication, unavailable destination and request failures have explicit states.
- Platform terms retain their separate route and meaning. Policy text is rendered
  as text, not executable HTML. The feature does not certify legal adequacy.
- Six policy-section behavior tests passed using Node's built-in runner.
- Shopfront typecheck exited 0 after the buyer-policy implementation.
- Build and real browser evidence are not yet recorded as passed.

## Active Codex prompts

### T10

Extend the existing immutable-release publishing system with explainable release
differences and an actionable publication log. Preserve tenant/role boundaries,
schedule cancellation and restore semantics. Reuse existing models and actual
APIs. Do not invent actor records or return synthetic history. Desktop ERP only.

### T12

Use the existing destination context and real quotation API. Changing country,
SKU or quantity must invalidate old quotations, and late responses must not
restore stale costs or permit stale checkout. Preserve per-merchant and currency
checkout grouping. Do not invent shipping or tax commitments.

### Buyer policy acceptance

Use isolated local real services and Playwright to publish a merchant returns
policy in ERP and read it from the buyer storefront. Exercise merchant isolation,
unpublished policy and failure states without fabricated API responses. Record
actual outcomes and stop temporary services. No production writes.

## T12 implementation evidence

Faraday implemented a shared shipping quotation hook backed by `/v1/shop/quote`.
Its identity includes destination, merchant, exact SKU/variant, quantity and
price-review revision; obsolete requests consume cancellation signals. Product,
cart-group and checkout consumers use current quotes rather than stale amounts
while revalidating. Checkout writes its country back to the shared context.
Server order calculation remains authoritative.

Changed files: `api/client.ts`, `api/shipping-quote.ts`, `lib/shipping-quote.ts`,
`lib/shipping-quote.contract.mjs`, `components/shopping.tsx`, `pages/shop.tsx`,
`state/shopping.ts` under the Shopfront source directory. Build regenerated
`MAPstore/static/store` assets.

The shipping-quote identity contract and Shopfront production build passed.
The contract exercises country normalization, SKU aggregation and isolation by
country, merchant, SKU, quantity and revision. This is not yet evidence of a
real-browser out-of-order response scenario. Vite emitted a non-fatal advisory
about future native config loading and `__dirname`.

## Buyer policy real-browser failure (not accepted)

Erdos ran `backend/tests/shop_policy_playwright.cjs` with the isolated real-service
`backend/tests/shop_policy_local_harness.py`. The browser run exited 1: merchants
A and B successfully published policies and their APIs returned isolated text,
but the new buyer page rendered no body. The helper reads `config.body` whereas
the actual ERP rich-text snapshot uses `config.text`. The earlier six helper
tests did not represent that real payload and do not establish end-to-end success.
The main thread reported the implementation defect and requested permission to
correct it and rerun acceptance. The policy feature is not accepted as complete.

Store entry, response isolation, unpublished 404, network failure and retry checks
passed. Evidence: `/tmp/map-shop-policy-acceptance/evidence.json` and `shop-a.png`.
Three temporary services were stopped and the database cleaned. Known local
analytics `metric_specs` absence is separate from the policy defect.

## T12 final typecheck failure (not accepted)

Faraday's final Shopfront typecheck failed with three possibly-undefined
`quote.data` errors in `components/shopping.tsx:56`; Vite build success did not
catch these TypeScript errors. The chained contract rerun did not execute after
the typecheck failure. The previously completed identity contract still passed,
but hook cancellation, out-of-order UI and checkout-submit behavior have not
been browser-accepted. This work package is not complete pending correction.

## T10 implementation evidence

Hume added immutable-release comparison and publication log APIs through the
ERP owner service, internal RPC client, Catalog merchant/platform routes and
`StorefrontReleaseDiffPanel.tsx` in the desktop editor. Diffs cover template and
module addition/removal/configuration/visibility/order. Logs retain real actor
IDs and distinguish scheduler actions. No migration was introduced.

ERP API contract, typecheck and build passed. The agent initially lacked a Python
test runtime; the main thread used the existing Python 3.12 delivery environment:
`PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q --no-cov backend/tests/test_storefront_release_diff.py`.
Result: 1 test passed. New log-panel real-browser acceptance remains unverified.
This is not full T10 completion or production delivery.

## Authorized correction and renewed acceptance

The user authorized correcting the two reported defects and continuing acceptance.
The buyer-policy helper now prioritizes the actual ERP rich-text `config.text`
field and supports legacy `body` only when `text` is absent. Explicit empty text
never revives an older body. Eight helper regression tests passed, including
actual field shape, precedence, legacy compatibility, visibility and isolation
of accepted sections. These tests are not substituted for the real browser run.

Terra is rerunning policy publication-to-buyer acceptance, correcting quotation
type narrowing with cancellation/ordering tests, and exercising the desktop ERP
release comparison/log panel against local real services. Results follow below.

### Quotation correction accepted at type/unit/build level

Faraday corrected the reported optional `quote.data` narrowing. Shopfront
`npm run typecheck`, `node --experimental-strip-types src/lib/shipping-quote.contract.mjs`
and `npm run build` all passed. The previous typecheck failure is resolved.
The production hook consumes the tested `resolveShippingQuote` cancellation
resolver, and checkout uses the tested submission gate. Controlled-response
contracts cover an aborted old request completing late, a replacement returning,
revalidation not being current, and revalidation/currency mismatch preventing
submission. These are unit contracts, not React Query/DOM or live API race evidence.

### Policy real-service browser reacceptance passed

Erdos reran the actual local ERP -> service gateway -> buyer storefront flow.
All 14 checks passed, process exit 0. Merchants A/B showed their correct published
policy text without cross-store leakage; the unpublished shop had no policy;
network failure hid stale text and retry restored the actual A text. The buyer
390px viewport rendered policy text without page overflow; ERP remained 1440px.
Screenshots were inspected by the acceptance agent. Evidence is in
`/tmp/map-shop-policy-acceptance/evidence.json`, `shop-a-mobile-390.png` and
`shop-retry-desktop.png`. Three temporary services were stopped and the isolated
database cleaned. This resolves the earlier field mismatch failure.

### Related backend regression

Main ran the release-diff, schedule, publishing and opening-readiness pytest files
in the existing Python 3.12 delivery environment with `--no-cov`: all 23 tests
passed, exit 0. Existing dependency/datetime deprecation warnings remain.

### ERP log UI acceptance progress, not yet a pass

The real local browser logged in and opened the desktop editor; pages, workspace,
releases, schedules and publication-log requests returned 200. Full two-release
comparison, actor and restore assertions have not completed. Test execution was
blocked by local proxy/bootstrap settings and an empty-list visibility selector;
these are harness issues, not evidence of a product assertion passing. The new
script is `backend/tests/storefront_release_diff.playwright.cjs`. A bounded final
run and cleanup are in progress. No product defect was reported from this attempt.

### Final ERP log browser limitation and cleanup

The bounded final attempt could not start assertions: the existing harness did
not become READY or exit within the 45-second readiness window. It was not
recreated or retried indefinitely. Two-release diff, real-actor display and
restore-log UI acceptance therefore remain unverified; prior HTTP 200 responses
are not substituted for those assertions. The agent reported no new product defect.
The harness and ERP Vite were stopped; local ports 8000 and 5185 no longer responded.
The agent removed its attributable temporary SQLite directories from the test
location. The acceptance script remains for a future authorized environment run.

## Current batch outcome

The two reported implementation defects are corrected. Buyer policy real-service
Playwright: 14 checks passed; policy helper: 8 tests passed; related backend: 23
tests passed. Shopfront typecheck, quotation unit contract and build passed.
ERP typecheck/build and API contract previously passed, but the new log-panel
full browser journey is not accepted. No commit, push or deployment was performed.

## Continuous-goal ERP browser run: product defect identified

Using the already proven policy harness on 8197 and ERP Vite on 5197, the main
thread completed two real publications and passed the persisted title-difference
UI assertion. The run then failed waiting for publication-log actor entries.
Evidence shows publication-log was requested only before the first publication;
publish refreshed workspace/releases but not the log query. The log remained at
its initial empty state. This is a product cache-invalidation defect, not the
previous environment-startup problem. Evidence:
`/tmp/map-storefront-release-diff-evidence.json` (process exit 1).

The main thread reported the defect and requested permission to correct it.
The quotation DOM lifecycle harness separately failed before hook execution on
Node 24's read-only global navigator property; that fixture correction was also
reported for approval. Existing passed tests remain valid, but neither new run
is recorded as passed. Independent collection-binding implementation continues.

## Continuous-goal T09 collection binding increment

Hume implemented merchant-scoped validation of `collection.category_id` using the
real category API, then translates the validated category to the product query.
Missing/out-of-shop bindings no longer widen to all products; limit is bounded
1..48; empty data and category/product request errors are explicit. Storefront
specific hooks avoid mock fallback. Ordinary grid remains a whole-store option.
Changed: Shopfront `storefront/content.tsx`, `api/hooks.ts`, `api/client.ts`,
`storefront/collection-binding.contract.mjs`. The binding contract, typecheck and
build passed. No real-browser collection journey was run, so it is not accepted
as end-to-end verified. No backend API or ERP layout changed.

## Resumed-goal ERP log correction: real browser passed

Publication/restore now invalidate the current page's publication-log cache;
schedule creation and cancellation invalidate it as well. ERP typecheck and
production build passed. The main thread ran the actual editor against the proven
isolated policy harness on 8199 and ERP Vite on 5199 with a real test merchant.
`storefront_release_diff.playwright.cjs` exited 0 with 10 assertions: two actual
published revisions and their stored title difference, log actor matching the
persisted release actor, available restoration and its actual new log event,
real diff/log/restore routes and no browser exceptions. No synthetic API payloads
were used. Evidence: `/tmp/map-storefront-release-diff-evidence.json` and `.png`.
This resolves the previously reported publication-log UI failure. Creation/cancel
cache invalidations were included in the build but not newly browser-asserted in
this particular run. The local harness and Vite were stopped and their temporary
database directory removed. No production deployment was performed.
