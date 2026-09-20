# T12 strict quote gate and landed-cost closeout (2026-09-11)

This closeout addresses the two T12 P1 findings without changing T10, T14, the T02 runner, ERP scope, or unrelated visual work.

## Contract

- Public `POST /v1/shop/orders` requires a current server-issued `quote_id`.
- Missing, `null`, empty, malformed, or non-hex quote IDs return structured `422` with `quote_required` or `quote_invalid` before order, inventory, or payment work.
- A valid but stale quote returns structured `409` with `quote_stale`. The identity includes destination, exact SKU/variant lines, quantity, currency, subtotal, shipping fee, tax/duty facts, fee status/source/currency, and tax-rate inputs.
- Any `tax`, `duty`, or `brokerage` fact that is not `confirmed` with a numeric amount returns structured `422` with `fee_quote_incomplete` and `action=refresh_quote`. No stock reservation, payment provider call, order row, or idempotency saga is created.
- DDU is not used as a silent compatibility path. A future DDU checkout requires a separate explicit policy and buyer confirmation.

## Buyer surface

- Checkout retains and submits the current quote ID and requires all fee facts to be complete before enabling submit.
- Unknown and `not_quoted` fee states remain visible with a real explanation and a refresh action; they are never formatted as zero or treated as payable.
- Order details render each server snapshot charge with `status`, `source`, and `currency`; legacy `dduDisclosure` is rejected by the order-detail contract.

## Verification

The focused backend contract `backend/tests/test_t12_strict_quote_gate.py` covers missing/null/empty/invalid/stale quote IDs, incomplete fee fail-closed, and repeated idempotency-key retries without side effects. The order-detail contract passed and Shopfront `npm run typecheck` passed. The real runner uses Playwright headless Chromium and covers Shopfront 1440px and 390px checkout; evidence is written under `/private/tmp/map-t12-strict-final-20260911`. No mock, `route.fulfill`, deployment, or real payment is used.

## Checkout pending-state regression guard (2026-09-11)

The checkout UI previously dereferenced `quoteDisplay.tax.status` when an older pending checkout response had no fee structure. `CheckoutPage` now uses optional fee access and marks such a settled response `data-quote-state="not_quoted"`; missing or partial `charges` keeps `isShippingQuoteReady` false, renders the real incomplete-quote prompt, omits the unverified total, and disables the submit path. Pending storage remains a non-financial resume envelope, so legacy pending data cannot be treated as a fee quote or complete checkout state.

The focused behavior suite adds complete-quote, no-quote, missing-`charges`, partial-`charges`, and legacy pending response coverage. This is a local component regression guard; it does not create an order, call a payment provider, use a mock provider, or establish production readiness.

## Final real Playwright evidence (2026-09-11)

Command:

```bash
T12_LANDED_COST_EVIDENCE=/private/tmp/map-t12-strict-final-20260911-v6 node backend/tests/t12_landed_cost_real_playwright.mjs
```

Result: `ok=true`, `24/24` checks passed, `6` real quote responses observed, `routeFulfillUsed=false`. The run covered real Shopfront quote persistence and checkout gates at 1440px and 390px, two merchants, US/CA destination contexts, and real public create-order rejection cases: missing/null/empty quote (`422 quote_required`), stale quote (`409 quote_stale`), destination/SKU/quantity/tax-rule-context mismatch (`409 quote_stale`), currency mismatch (`409`), and incomplete `not_quoted` fees (`422 fee_quote_incomplete`). Each rejected response contained no `order_id`; no payment was attempted. The order-detail contract remains strict per-charge `status/source/currency` and does not render legacy `dduDisclosure`.

Chrome was launched with the absolute project Playwright runtime and `channel: "chrome"`, dynamic localhost ports, and independent writable `HOME`, `XDG_CONFIG_HOME`, `XDG_CACHE_HOME`, and persistent user-data directories under `/private/tmp`; the runner cleans its own processes and profile directory. No mock, `route.fulfill`, unsafe bypass flag, deployment, or real payment was used.

The isolated real fixture returned `brokerage.status=not_quoted` for every quote. Under the required fail-closed policy, no complete quote existed to enter payment confirmation; this leg is explicitly recorded as unavailable rather than simulated. The generated evidence is `/private/tmp/map-t12-strict-final-20260911-v6/evidence.json`, with screenshots:

- `/private/tmp/map-t12-strict-final-20260911-v6/merchant-a-product-1440.png`
- `/private/tmp/map-t12-strict-final-20260911-v6/merchant-a-checkout-1440-failed.png`
- `/private/tmp/map-t12-strict-final-20260911-v6/merchant-b-checkout-390.png`
- `/private/tmp/map-t12-strict-final-20260911-v6/merchant-b-cart-390.png`
