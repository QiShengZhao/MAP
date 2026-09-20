# T13 pending checkout React behavior evidence

## Scope

This report covers a mounted React behavior test only. The Order responses are explicitly isolated test fixtures; they are not real-service or payment evidence. No order creation, payment, charge, response interception, or shared application file is used.

## Mounted stack

- `CheckoutPage`
- Real `QueryClientProvider` and `QueryClient`
- Real `MemoryRouter` and `RouterProvider`
- Real `I18nProvider`
- Real `CartProvider` and `UIProvider`
- JSDOM DOM host used by the existing behavior-test convention

## Fixture response sequence

1. `lookupGuestOrder` deferred: `checking`
2. Resolve `pending_payment`: `pending`, cart retained
3. Retry with deferred response: `checking`
4. Leave retry deferred for 5 seconds: `unknown`, cart retained, no success DOM
5. Resolve retry as `pending_payment`: pending recovery
6. Mount without guest access: `no_access`, cart retained, no retry token
7. Separate mount resolves `paid`: `confirmed`, success DOM appears, matching cart snapshot consumed

## Runner integration

Run the dedicated file directly from the Shopfront app directory:

```sh
node --test src/lib/pending-checkout.behavior.test.mjs
```

The existing runner can include this file without changing production code or shared runner configuration.

## Local execution result

Command executed:

```sh
node --test src/lib/pending-checkout.behavior.test.mjs
```

Result: `4 passed, 0 failed`.

Passed mounted behaviors:

- `checking -> pending`
- `pending -> checking -> unknown` after the real mounted timeout, then retry back to `pending`
- `no_access` is explicit, retains the cart, and has no unverifiable retry token
- `confirmed` renders the success heading and consumes the matching CartProvider snapshot; pending and unknown never consume it

The Vite test host emitted a non-fatal WebSocket `EPERM` warning for port `24678`; the test process exited `0` and all four behavior assertions passed.

## Real Chrome handoff

The runner-compatible browser file remains:

`acceptance/pending-checkout-real-browser.playwright.mjs`

The local Hubble task entry was unavailable in this environment, so no real-Chrome result is claimed by this report. The previously captured browser launch failure remains separate from this fixture report and must not be read as real-service behavior evidence.
