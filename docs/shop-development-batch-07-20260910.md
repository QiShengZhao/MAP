# Shop development batch 07 / 2026-09-10

## T03/T08 real generated artwork selection

Main used the built-in imagegen tool to create a new optional crafted-parcel
illustration, inspected it, retained the PNG in `docs/assets/shop`, converted a
quality-82 JPEG for Shopfront and bundled a separate ERP preview. The existing
global-discovery illustration is offered alongside it. Full prompt and provenance
are recorded in `docs/shop-visual-assets.md`.

The new `StorefrontArtworkPicker.tsx` and `artwork-library.ts` appear only for
selected hero modules. User selection calls the existing module update path,
therefore edits draft state with existing autosave/undo semantics rather than
publishing or mutating a live release. Copy explicitly labels assets as generated
decorative illustrations, not merchandise photography. Public assets are real
workspace files, not remote Codex-private paths or SVG substitutes for generation.

Asset-file contract, ERP typecheck and Shopfront build passed. Terra / Erdos is
running actual local browser selection/save/undo/redo/publish/image-loading checks.
No browser success is claimed until its result arrives.

## T15 real operational funnel

Terra / Hume owns an incremental merchant-scoped funnel through existing Order
analytics/transaction authority and ERP insights. The implementation must preserve
server-only financial facts, distinguish redirects from payments, disclose unknown
source coverage and time windows, and avoid enabling optional analytics without
consent authority. It must reuse rather than replace existing models/APIs.
Specific implementation and acceptance evidence will be recorded on delivery.

ERP is desktop-browser only; buyer Shopfront supports mobile. No commit, push,
production writes or deployment were authorized in this batch.

## T17 repeatable local frontend regression entry

Added `MAPstore/webfront/scripts/verify-shop-development.mjs` and workspace npm
script `verify:shop-development`. The default all scope runs 10 test/contract
groups, both app typechecks and both builds sequentially, stopping on failure.
Explicit narrower scopes are recorded as such; optional new JSON reports include
exit codes, signals, durations and not-run groups. No browser/backend/production
success is implied. Node 22.6+ is required. The runner is implemented but its
aggregate execution result will be recorded after concurrent code edits finish.

## Artwork real-service browser acceptance passed

Erdos ran `backend/tests/shop_artwork_playwright.cjs`: all 12 checks passed,
exit 0. Both ERP thumbnail images loaded; selecting crafted-parcel, undo, redo
and reload preserved the correct URL with four real save responses of 200.
No automatic publication occurred; explicit publication returned 200. The actual
new buyer image loaded at 1440px and 390px without overflow. Evidence:
`/tmp/map-shop-artwork-acceptance/evidence.json`, `erp-artwork-saved.png`,
`buyer-artwork-1440.png`, `buyer-artwork-390.png`. Services/database were cleaned.

## T15 implementation defect reported, not accepted

Hume added a merchant funnel RPC, ERP facade, Insights panel and dedicated tests.
The targeted test failed with NameError: `erp_internal_api.py` references
`platform_client` without importing it. Subsequent checks and builds were not
run by that agent; no test services were started. The main thread reported the
new defect for correction approval. No funnel completion or acceptance is claimed.

## Unified frontend regression execution passed

Main executed `npm run verify:shop-development -- --output
/tmp/map-shop-frontend-regression-20260910-b07.json` from `MAPstore/webfront`.
All 14 selected groups passed, exit 0: 10 unit/contract groups, both typechecks
and both builds. The report explicitly excludes backend and real-service browser
acceptance; therefore it does not clear the pending T15 backend NameError.

## T15 import correction and stronger backend evidence

Hume fixed the reported missing platform_client import. The original two tests,
merchant-funnel frontend source contract and ERP typecheck passed. Main added
`backend/tests/test_merchant_funnel_window.py` and ran it with the original suite:
6 tests passed, exit 0. Cases cover 1/7/30/90-day UTC half-open boundaries,
currency separation, exclusion of test orders, seller-as-buyer cross-store
isolation, absent paid timestamps, separate refund-confirmation windows,
repeat-read consistency and untrusted client payment-success rows not changing GMV.
All facts are isolated database fixtures; no real payment/refund was executed.

Browser API: `GET /v1/erp/analytics/merchant-funnel?days=...`, tenant from auth.
Owner RPC: `/internal/orders/analytics/merchant-funnel`, internal-token protected.
GMV uses Order.paid_at/total_cents; refunds use provider-verified immutable receipts,
with currencies separated. Attribution uses paid-order session linkage and labels
missing source unknown. Existing platform-scoped buyer events are not incorrectly
assigned to a merchant; their merchant stages remain unavailable/count:null.
This still does not deliver a complete attributable traffic-to-payment funnel.

## T15 real browser result: stale values on failed refresh

`merchant_funnel_local_harness.py` and `merchant_funnel_playwright.cjs` exercised
real ERP -> Order RPC -> database fixtures. Thirteen checks passed: merchant A/B
isolation, multiple currencies, paid-at/test-order exclusion, verified refund
receipts, 7/30-day windows and unavailable traffic stages. One check failed:
after successful load followed by a real network failure during refresh, StatsPage
kept old monetary values visible while claiming no cached data was displayed.
The main thread reported this new UI defect; no fix was applied during acceptance.

Evidence: `/tmp/map-merchant-funnel-acceptance/evidence.json` and
`merchant-a-offline-refresh.png`. Services/databases were cleaned. Other analytics
requests have the known isolated-environment missing-table limitation; the test
does not certify the entire Insights page or live payments.
