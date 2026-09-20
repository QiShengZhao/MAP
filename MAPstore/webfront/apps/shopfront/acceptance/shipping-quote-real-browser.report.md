# T12 real shipping quote browser acceptance

The dedicated Playwright script observes real `/v1/shop/quote` responses through product detail, cart, and checkout while changing destination, SKU, and quantity. It does not use `route.fulfill`, fabricate a quote, start payment, or charge money. The script carries the selected merchant in the product URL and every quote request, preserves the desktop cart in the 390px context, saves screenshots and `evidence.json`, and writes failure screenshots before rethrowing.

The shipping quote lifecycle gate rejects missing, non-finite, fractional, or negative `shipping_fee_cents`; unknown fees cannot render as zero or unlock checkout. Each browser response must also reconcile `total_cents` from subtotal, shipping, and payable tax. A zero shipping fee is accepted only when the real response includes a reached free-shipping threshold. Re-quoting remains required after destination, SKU, quantity, cart revision, and mobile reload changes.

Real isolated acceptance on 2026-09-11 passed with six HTTP 200 quote responses: US blue SKU quantity 1 returned USD 1511 cents, US red SKU quantity 1 returned USD 1499 cents, US red quantity 2 returned USD 1703 cents, US red quantity 3 returned USD 0 cents with the returned USD 12500 free-shipping threshold reached, CA quantity 3 returned USD 2607 cents, and mobile checkout reload returned the same CA quote. Every response stayed scoped to `local-storefront`; no payment or order submission was attempted. Desktop layout was `1440/1440` and 390px layout was `390/390`.

Evidence: `/tmp/map-t12-shipping-quote-real-browser-1789103810561/evidence.json`, `/tmp/map-t12-shipping-quote-real-browser-1789103810561/checkout-desktop-1440.png`, and `/tmp/map-t12-shipping-quote-real-browser-1789103810561/checkout-mobile-390.png`.

The following earlier failures remain preserved as evidence of the acceptance fixes: `ERR_CONNECTION_REFUSED` when the reusable Vite service was not listening, an unavailable country option when the isolated service had no shipping-zone facts, a merchant product page reached without its `shop` query, and a broad mobile heading locator matching both `Checkout` and `Check items before checkout`.

Run with an existing isolated service and real product:

```text
SHOPFRONT_SHIPPING_BASE=http://127.0.0.1:<isolated-port> SHOPFRONT_SHIPPING_PRODUCT=<real-product-id> SHOPFRONT_SHIPPING_SHOP=<merchant-slug> node acceptance/shipping-quote-real-browser.playwright.mjs
```

## T12 currency and unknown-fee boundary acceptance

- Product detail identifies the product API's catalog currency as `Catalog currency: USD`.
- Cart grouping and checkout identify `local-storefront · USD` as the actual checkout/payment currency. No reference-currency element is rendered because the real quote API provides no exchange-rate source; the UI does not invent a conversion.
- Shipping and tax readiness is fail-closed. `not_quoted`, missing, or unknown tax amounts do not reach money formatting, so they cannot appear as `0` or `Free`; explicit zero due-on-delivery or collected tax remains valid only when the API labels it.
- A real browser offline quantity refresh hid the previous quote and kept `Place order` disabled. After network recovery, a fresh quote for the new quantity was obtained by reload; the old quantity quote was not reused.
- Real Playwright result: 7 quote requests; desktop `1440/1440`; mobile `390/390`; no payment, order creation, charge, route interception, or fabricated response.
- Latest evidence: `/tmp/map-t12-shipping-quote-real-browser-1789104786700/evidence.json`
- Screenshots: `/tmp/map-t12-shipping-quote-real-browser-1789104786700/checkout-stale-offline.png`, `/tmp/map-t12-shipping-quote-real-browser-1789104786700/checkout-desktop-1440.png`, `/tmp/map-t12-shipping-quote-real-browser-1789104786700/checkout-mobile-390.png`

## T12 multilingual, RTL, and destination-unavailable closure

- Destination selectors now use the existing complete storefront market directory rather than treating the current language subset or loaded shipping zones as delivery capability. The quote API remains authoritative.
- Real unsupported destination proof: `DE` returned HTTP `422` with `shipping not available for this region`. Product detail, cart, and checkout expose `data-status="destination-unavailable"`; no fee, tax, or ETA is rendered, and checkout remains blocked.
- Recovery proof: switching back to real supported `CA` obtained a fresh HTTP 200 quote for the same basket; the unavailable state did not reuse an old quote.
- Arabic RTL proof at `390px`: product detail, cart, and checkout set `document.dir=rtl`, preserve the USD payment-currency label and currency-formatted amounts, and remain within `390/390` scroll width.
- English desktop/mobile proof remains green at `1440/1440` and `390/390`.
- Latest real Playwright result: 11 quote requests; no mock, `route.fulfill`, payment, charge, fabricated tax, or fabricated ETA.
- Latest evidence: `/tmp/map-t12-shipping-quote-real-browser-1789105676682/evidence.json`
- RTL screenshot: `/tmp/map-t12-shipping-quote-real-browser-1789105676682/checkout-rtl-390.png`

### Translation handoff (not applied to shared i18n)

The existing generic quote-error keys do not explicitly say that a destination is unsupported. Main agent should add this exact key/value set:

- `market.destinationUnavailable.en`: `This destination is not available for this item.`
- `market.destinationUnavailable.zh-CN`: `该商品暂不支持配送至此目的地。`
- `market.destinationUnavailable.ar`: `لا يتوفر شحن هذا المنتج إلى هذه الوجهة.`


## T12 address-format and long-copy closure

- Checkout now sends the existing API-supported `state` and `zip` fields instead of hard-coded empty strings. The UI exposes country-context address fields with semantic autocomplete: `address-level1` and `postal-code`.
- US uses a numeric ZIP hint; CA uses a text postal-code hint; DE uses a numeric postal-code hint. Changing destination clears the previous region and postal code so an old country's address cannot be sent with a new country's quote identity.
- The selected checkout address country is asserted against the real quote URL country. US and CA real 200 quotes and DE real HTTP 422 (`shipping not available for this region`) were observed. No order creation or payment was attempted; final address validity remains server-owned.
- DE unavailable state renders the server reason, shows no fee/tax/ETA, and blocks `Place order`; switching back to CA obtains a fresh quote.
- Arabic RTL detail, cart, and checkout at `390px` passed with a long Arabic address; English desktop `1440px` and mobile `390px` also passed without horizontal overflow.
- Latest real Playwright result: 13 quote requests; no mock, `route.fulfill`, fabricated tax, fabricated ETA, fabricated exchange rate, payment, or charge.
- Latest evidence: `/tmp/map-t12-shipping-quote-real-browser-1789109215549/evidence.json`
- RTL screenshot: `/tmp/map-t12-shipping-quote-real-browser-1789109215549/checkout-rtl-390.png`

### Translation handoff (not applied to shared i18n)

The address labels currently use local country-context fallback copy because shared i18n changes are out of scope. Main agent should add:

- `checkout.state.en`: `State`
- `checkout.state.zh-CN`: `州/省`
- `checkout.state.ar`: `الولاية`
- `checkout.province.en`: `Province`
- `checkout.province.zh-CN`: `省`
- `checkout.province.ar`: `المقاطعة`
- `checkout.postalCode.en`: `Postal code`
- `checkout.postalCode.zh-CN`: `邮政编码`
- `checkout.postalCode.ar`: `الرمز البريدي`
- `checkout.zipCode.en`: `ZIP code`
- `checkout.zipCode.zh-CN`: `邮政编码`
- `checkout.zipCode.ar`: `الرمز البريدي`

