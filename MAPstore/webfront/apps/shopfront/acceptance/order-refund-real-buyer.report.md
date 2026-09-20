# T13 buyer order/refund acceptance

## Scope

The acceptance uses the real Platform gateway, Order service mesh, Shopfront page, authenticated buyer session, and isolated SQLite facts. It does not start payment, call a provider, charge money, or send external messages.

## Current incremental evidence

- `refund_summary.request.status` is exposed as an accessible `role="status"` node with a stable `data-status` value.
- The browser path covers `approved`, `rejected`, and a pending provider-confirmation state; request amount remains separate from provider cumulative refund amount.
- A controlled failed refund-request transport shows the existing error alert and leaves the refund action enabled for recovery; the retry is not submitted, so no refund action is created.
- A USD order containing only an EUR receipt remains fail-closed: no provider success or EUR amount is shown.
- The existing refund and return entry points remain visible on the eligible order.
- Component behavior coverage now explicitly checks accessible `pending`, `approved`, and `rejected` states; the real browser path also checks failed-button recovery.
- At 390px viewport, the real order page keeps refund status, requested amount, refund entry, and return entry within the viewport with no document horizontal overflow.

Final run exited `0` with `passed: true` on the real browser page. It used Chrome through the absolute Playwright runtime and the isolated Order gateway on `8817` with Shopfront on `5817`. The verified facts were: approved request with no receipt, approved request with USD cumulative refund, EUR-only receipt on a USD order, rejected request, controlled refund-request failure recovery, original refund/return actions, and another buyer's `404` ownership boundary.

## Run

```text
node acceptance/order-refund-real-buyer.playwright.mjs
```

Ports: Order gateway `8817`; Shopfront Vite `5817`.

The successful receipt is an isolated database row with `source=order_execution`; it is not real provider payment evidence.
