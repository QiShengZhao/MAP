import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { fileURLToPath } from "node:url";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";


// TEST FIXTURE ONLY: Order responses below are deterministic deferred values.
// They are not real-service evidence and never create, pay, or charge an order.
test("CheckoutPage mounted five-state pending checkout behavior", async (t) => {
  const dom = new JSDOM("<!doctype html><html><head></head><body></body></html>", { url: "http://localhost/store/checkout" });
  const globals = {
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    localStorage: dom.window.localStorage,
    HTMLElement: dom.window.HTMLElement,
    HTMLInputElement: dom.window.HTMLInputElement,
    HTMLSelectElement: dom.window.HTMLSelectElement,
    HTMLFormElement: dom.window.HTMLFormElement,
    Node: dom.window.Node,
    Text: dom.window.Text,
    Element: dom.window.Element,
    FormData: dom.window.FormData,
    Event: dom.window.Event,
    MouseEvent: dom.window.MouseEvent,
    IS_REACT_ACT_ENVIRONMENT: true,
  };
  const saved = new Map(Object.keys(globals).map((key) => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  localStorage.setItem("mapshop_lang", "en");

  let vite;
  let shopApi;
  let originals;
  try {
    vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
    const React = await import("react");
    const { act, createElement: h } = React;
    const { createRoot } = await import("react-dom/client");
    const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
    const { createMemoryRouter, RouterProvider } = await import("react-router-dom");
    const { CheckoutPage } = await vite.ssrLoadModule("/src/pages/shop.tsx");
    const { CartProvider } = await vite.ssrLoadModule("/src/state/cart.tsx");
    const { UIProvider } = await vite.ssrLoadModule("/src/state/ui.tsx");
    const { I18nProvider } = await vite.ssrLoadModule("/src/i18n/index.tsx");
    const { guestOrderStore } = await vite.ssrLoadModule("/src/api/session.ts");
    const { pendingCheckoutStore } = await vite.ssrLoadModule("/src/state/pendingCheckout.ts");
    const { shoppingStore } = await vite.ssrLoadModule("/src/state/shopping.ts");
    ({ shopApi } = await vite.ssrLoadModule("/src/api/client.ts"));

    const fixtureProduct = {
      id: "fixture-t13-product",
      slug: "fixture-t13-product",
      name: "T13 isolated product",
      price_cents: 4200,
      currency: "USD",
      image_url: "",
      stock: 10,
      reserved_stock: 0,
      safety_stock: 0,
      weight_g: 420,
      active: true,
      in_stock: true,
      has_variants: true,
      variants: [{ id: "fixture-t13-red", sku: "T13-RED", label: "Red", price_cents: 4200, stock: 10, in_stock: true, active: true }],
      sale_policy: { kind: "physical" },
    };
    const fixtureCart = {
      id: "",
      productId: fixtureProduct.id,
      name: fixtureProduct.name,
      price_cents: 4200,
      currency: "USD",
      qty: 1,
      variant_id: "fixture-t13-red",
      variant_label: "Red",
      shop: "fixture-shop",
    };
    const fixturePending = {
      version: 2,
      idempotency_key: "fixture-t13-checkout-key",
      order_no: "T13-FIXTURE-ORDER",
      destination_country: "US",
      items: [{ product_id: fixtureProduct.id, variant_id: "fixture-t13-red", qty: 1, currency: "USD", shop: "fixture-shop" }],
    };
    const pendingOrder = { id: "fixture-order-id", order_no: fixturePending.order_no, status: "pending_payment", total_cents: 5699, currency: "USD", checkout_url: "" };
    // TEST FIXTURE ONLY: guest lookup uses the real response field order_status.
    const paidOrder = { ...pendingOrder, status: undefined, order_status: "paid" };
    const fixtureCharge = (amount_cents) => ({ status: "confirmed", source: "isolated-quote-fixture", amount_cents, currency: "USD" });
    const fixtureQuoteId = "a".repeat(64);
    const fixtureSnapshot = {
      schema_version: 1, quote_id: fixtureQuoteId,
      country: "US", currency: "USD", shop_id: "fixture-shop",
      subtotal_cents: 4200, shipping_fee_cents: 1499, total_cents: 5801,
      brokerage_fee_cents: 56, fee_quote_complete: true,
      lines: [{ product_id: fixtureProduct.id, variant_id: "fixture-t13-red", qty: 1, unit_price_cents: 4200 }],
      opaque_server_fact: { revision: "fixture-v1", nested: [12, 34, 56] },
    };
    const fixtureQuote = {
      quote_id: fixtureQuoteId, quote_snapshot: fixtureSnapshot,
      currency: "USD", subtotal_cents: 4200, shipping_fee_cents: 1499, total_cents: 5801,
      tax: { status: "confirmed", source: "isolated-quote-fixture", tax_cents: 12, duty_cents: 34, payable_cents: 12, due_on_delivery_cents: 34, collected: true, incoterm: "DDP" },
      brokerage: fixtureCharge(56),
      charges: { tax: fixtureCharge(12), duty: fixtureCharge(34), brokerage: fixtureCharge(56) },
      zone: "US", service_level: "Tracked standard", eta_min_business_days: 4, eta_max_business_days: 8,
    };
    const fixturePaymentMethods = { methods: [{ code: "card", display_name: "Card" }] };
    originals = {
      getShop: shopApi.getShop,
      getCartProduct: shopApi.getCartProduct,
      getShippingZones: shopApi.getShippingZones,
      getShippingQuote: shopApi.getShippingQuote,
      getPaymentMethods: shopApi.getPaymentMethods,
      lookupGuestOrder: shopApi.lookupGuestOrder,
      createOrder: shopApi.createOrder,
    };
    shopApi.getShop = async () => ({ store_slug: fixtureCart.shop, store_name: "Fixture Merchant" });
    shopApi.getCartProduct = async () => fixtureProduct;
    shopApi.getShippingZones = async () => [];
    let activeQuote = fixtureQuote;
    shopApi.getShippingQuote = async () => activeQuote;
    shopApi.getPaymentMethods = async () => fixturePaymentMethods;

    const deferred = () => {
      let resolve;
      let reject;
      const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
      return { promise, resolve, reject };
    };
    const settle = async (predicate, timeoutMs = 2_000) => {
      const deadline = Date.now() + timeoutMs;
      while (Date.now() < deadline) {
        await act(async () => {
          await new Promise((resolve) => setTimeout(resolve, 10));
        });
        if (predicate()) return;
      }
      assert.fail(`mounted DOM state did not settle within ${timeoutMs}ms`);
    };
    const mount = async (orderHandler, access = true, quoteData = fixtureQuote, restorePending = true, cart = [fixtureCart]) => {
      activeQuote = quoteData;
      localStorage.setItem("mapshop_cart", JSON.stringify(cart));
      localStorage.setItem("mapshop_guest_orders", access ? JSON.stringify([{ order_no: fixturePending.order_no, token: "fixture-token" }]) : "[]");
      pendingCheckoutStore.clear();
      if (restorePending) pendingCheckoutStore.save(fixturePending);
      shoppingStore.setCountry("US");
      shopApi.lookupGuestOrder = orderHandler;
      const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
      const container = document.createElement("div"); document.body.append(container);
      const root = createRoot(container);
      const router = createMemoryRouter([{ path: "*", element: h(CheckoutPage) }], { initialEntries: [`/checkout?group=${encodeURIComponent(JSON.stringify([fixtureCart.shop, fixtureCart.currency]))}`] });
      await act(async () => root.render(h(QueryClientProvider, { client }, h(I18nProvider, null, h(CartProvider, null, h(UIProvider, null, h(RouterProvider, { router })))))));
      return {
        container,
        close: async () => {
          await act(async () => root.unmount());
          router.dispose();
          client.clear();
          container.remove();
        },
      };
    };

    const fillCheckoutForm = async (container) => {
      for (const [autocomplete, value] of Object.entries({ email: "fixture@example.com", name: "Fixture Buyer", "address-level2": "Seattle", "address-line1": "123 Fixture Street" })) {
        const input = container.querySelector(`input[autocomplete="${autocomplete}"]`);
        assert.ok(input, `${autocomplete} field must be mounted`);
        await act(async () => {
          Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value").set.call(input, value);
          input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
        });
      }
    };

    await t.test("the selected seller, item count and subtotal precede labeled fields and exclude other cart groups", async () => {
      const view = await mount(() => Promise.resolve(pendingOrder), false, fixtureQuote, false, [
        fixtureCart, { ...fixtureCart, shop: "other-shop", qty: 4 }, { ...fixtureCart, currency: "EUR", qty: 2 },
      ]);
      try {
        const { container } = view;
        const details = container.querySelector("[data-checkout-summary]");
        const summary = details.querySelector("summary");
        await settle(() => summary.textContent.includes("Fixture Merchant"));
        assert.ok(summary.compareDocumentPosition(container.querySelector("input")) & Node.DOCUMENT_POSITION_FOLLOWING);
        assert.match(summary.textContent, /1\D+USD/);
        assert.match(summary.textContent, /Subtotal\s*\$42\.00/);
        assert.doesNotMatch(summary.textContent, /fixture-shop|other-shop|EUR/);
        assert.equal(details.open, false);
        await act(async () => summary.click());
        assert.equal(details.open, true);
        assert.equal(details.querySelectorAll("li").length, 1);
        assert.match(details.querySelector("li").textContent, /T13 isolated product.*Red/);
        await settle(() => container.querySelector('[data-total-state="ready"]'));
        assert.match(container.querySelector("[data-checkout-total]").textContent, /\$58\.01/);
        const submit = container.querySelector('button[type="submit"]');
        assert.equal(submit.disabled, true);
        assert.ok(container.querySelector("#checkout-next-step")?.textContent);
        await fillCheckoutForm(container);
        await settle(() => !submit.disabled);
        for (const field of container.querySelectorAll("input,select")) {
          assert.ok(field.getAttribute("autocomplete"), "contact and address inputs must remain eligible for autofill");
          assert.ok(field.labels[0]?.querySelector("span")?.textContent, "the field name must remain after entry");
        }
        assert.equal(container.querySelector("#checkout-next-step"), null);
      } finally { await view.close(); }
    });

    await t.test("an incomplete or inconsistent cost cannot be shown or submitted as a payable total", async () => {
      for (const change of [
        { total_cents: null }, { subtotal_cents: 5100 }, { fee_quote_complete: false }, { brokerage: undefined },
        { tax: { ...fixtureQuote.tax, duty_cents: null } },
        { brokerage: { ...fixtureQuote.brokerage, currency: "EUR" } },
      ]) {
        let calls = 0;
        shopApi.createOrder = async () => { calls += 1; return pendingOrder; };
        const view = await mount(() => Promise.resolve(pendingOrder), false, { ...fixtureQuote, ...change }, false);
        try {
          await fillCheckoutForm(view.container);
          await settle(() => view.container.querySelector('[data-status="quote-unavailable"]'));
          const total = view.container.querySelector("[data-checkout-total]");
          assert.equal(total.dataset.totalState, "pending");
          assert.doesNotMatch(total.textContent, /\$/, "unknown totals cannot be shown as zero or a stale amount");
          assert.ok(view.container.querySelector('button[type="submit"]').disabled);
          await act(async () => view.container.querySelector("form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
          assert.equal(calls, 0);
        } finally { await view.close(); }
      }
    });

    await t.test("direct form events cannot bypass address, shipping zone or payment method checks", async () => {
      const originalZones = shopApi.getShippingZones;
      const originalMethods = shopApi.getPaymentMethods;
      let calls = 0;
      shopApi.createOrder = async () => { calls += 1; return pendingOrder; };
      for (const failure of ["address", "zones", "payment"]) {
        shopApi.getShippingZones = failure === "zones" ? async () => { throw new Error("zones unavailable"); } : originalZones;
        shopApi.getPaymentMethods = failure === "payment" ? async () => ({ methods: [] }) : originalMethods;
        const view = await mount(() => Promise.resolve(pendingOrder), false, fixtureQuote, false);
        try {
          const { container } = view;
          if (failure !== "address") await fillCheckoutForm(container);
          await settle(() => container.querySelector('[data-total-state="ready"]'));
          if (failure === "zones") await settle(() => container.querySelector('select[autocomplete="country"]:disabled'));
          if (failure === "payment") await settle(() => container.querySelector('[data-status="payment-methods-unavailable"]'));
          assert.ok(container.querySelector('button[type="submit"]').disabled);
          await act(async () => container.querySelector("form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
          assert.equal(calls, 0, `direct submission must respect the ${failure} check`);
          assert.equal(pendingCheckoutStore.get().idempotency_key, "");
        } finally {
          shopApi.getShippingZones = originalZones;
          shopApi.getPaymentMethods = originalMethods;
          await view.close();
        }
      }
    });

    await t.test("stock changes during the final review withdraw the payable total and block order creation", async () => {
      const product = shopApi.getCartProduct;
      let calls = 0;
      shopApi.createOrder = async () => { calls += 1; return pendingOrder; };
      const view = await mount(() => Promise.resolve(pendingOrder), false, fixtureQuote, false);
      try {
        await fillCheckoutForm(view.container);
        const submit = view.container.querySelector('button[type="submit"]');
        await settle(() => !submit.disabled);
        shopApi.getCartProduct = async () => ({
          ...fixtureProduct, variants: [{ ...fixtureProduct.variants[0], stock: 0, in_stock: false }],
        });
        await act(async () => submit.click());
        await settle(() => view.container.textContent.includes("Insufficient stock"));
        assert.equal(view.container.querySelector("[data-checkout-total]").dataset.totalState, "pending");
        assert.ok(submit.disabled);
        assert.equal(calls, 0);
        assert.equal(pendingCheckoutStore.get().idempotency_key, "");
      } finally {
        shopApi.getCartProduct = product;
        await view.close();
      }
    });

    await t.test("successful submission forwards the exact opaque server quote snapshot", async () => {
      const calls = [];
      shopApi.createOrder = async (payload, key) => {
        calls.push({ payload, key });
        return { ...pendingOrder, guest_token: "fixture-token" };
      };
      const view = await mount(() => Promise.resolve(pendingOrder), false, fixtureQuote, false);
      try {
        await fillCheckoutForm(view.container);
        await settle(() => view.container.querySelector('button[type="submit"]')?.disabled === false);
        await act(async () => view.container.querySelector('button[type="submit"]').click());
        await settle(() => calls.length === 1);
        assert.equal(calls[0].payload.shop, fixtureCart.shop, "display names never change the merchant identifier");
        assert.equal(calls[0].payload.currency, fixtureCart.currency);
        assert.equal(calls[0].payload.quote_id, fixtureQuoteId);
        assert.strictEqual(calls[0].payload.quote_snapshot, fixtureSnapshot, "forward the original server object without reconstruction or dropping opaque facts");
        assert.ok(calls[0].key, "submission retains its idempotency key");
        await settle(() => view.container.querySelector('[data-status="payment-pending"]'));
        assert.equal(JSON.parse(localStorage.getItem("mapshop_cart") || "[]").length, 1, "order creation is not payment confirmation");
      } finally { await view.close(); }
    });

    await t.test("missing or mismatched server snapshot disables submit and rejects direct form submission", async () => {
      for (const snapshot of [undefined, { ...fixtureSnapshot, quote_id: "b".repeat(64) }]) {
        let calls = 0;
        shopApi.createOrder = async () => { calls += 1; return pendingOrder; };
        const view = await mount(() => Promise.resolve(pendingOrder), false, { ...fixtureQuote, quote_snapshot: snapshot }, false);
        try {
          await fillCheckoutForm(view.container);
          await settle(() => view.container.querySelector('[data-status="quote-unavailable"]'));
          assert.equal(view.container.querySelector('button[type="submit"]')?.disabled, true);
          await act(async () => view.container.querySelector("form").dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true })));
          assert.equal(calls, 0, "a direct submit event must not bypass the snapshot gate");
          assert.equal(pendingCheckoutStore.get().idempotency_key, "");
        } finally { await view.close(); }
      }
    });

    await t.test("checking transitions to pending; timeout becomes unknown and retry recovers", async () => {
      const first = deferred();
      const retry = deferred();
      let calls = 0;
      const view = await mount(() => (++calls === 1 ? first.promise : retry.promise));
      try {
        await settle(() => view.container.querySelector('[data-status="payment-checking"]'));
        assert.equal(calls, 1, "checking state must be backed by the first Order query");
        first.resolve(pendingOrder);
        await settle(() => view.container.querySelector('[data-status="payment-pending"]'));
        assert.equal(view.container.querySelector('[data-payment-confirmation="unconfirmed"]')?.getAttribute("data-status"), "payment-pending");
        assert.equal(JSON.parse(localStorage.getItem("mapshop_cart") || "[]").length, 1, "pending must not consume the cart");
        view.container.querySelector('[data-action="retry-payment-verification"]').click();
        await settle(() => view.container.querySelector('[data-status="payment-checking"]'));
        assert.equal(calls, 2, "retry must issue a second Order query");
        await settle(() => view.container.querySelector('[data-status="payment-unknown"]'), 6_000);
        assert.equal(JSON.parse(localStorage.getItem("mapshop_cart") || "[]").length, 1, "timeout unknown must not consume the cart");
        assert.equal([...view.container.querySelectorAll("h1")].some((node) => /Order placed/i.test(node.textContent || "")), false, "timeout unknown must not render success");
        retry.resolve(pendingOrder);
        await settle(() => view.container.querySelector('[data-status="payment-pending"]'));
      } finally {
        await view.close();
      }
    });

    await t.test("no_access is explicit and remains fail-closed", async () => {
      const view = await mount(() => Promise.resolve(pendingOrder), false);
      try {
        await settle(() => view.container.querySelector('[data-status="payment-no-access"]'));
        assert.equal(view.container.querySelector('[data-action="retry-payment-verification"]'), null, "no_access has no unverifiable guest retry token");
        assert.equal(JSON.parse(localStorage.getItem("mapshop_cart") || "[]").length, 1, "no_access must retain the cart");
        assert.equal([...view.container.querySelectorAll("h1")].some((node) => /Order placed/i.test(node.textContent || "")), false, "no_access must not render success");
      } finally {
        await view.close();
      }
    });

    await t.test("confirmed alone completes and consumes the matching CartProvider snapshot", async () => {
      let confirmedCalls = 0;
      const view = await mount(() => { confirmedCalls += 1; return Promise.resolve(paidOrder); });
      try {
        await settle(() => confirmedCalls === 1, 5_000);
        const confirmedDeadline = Date.now() + 5_000;
        while (!view.container.querySelector('[data-status="payment-confirmed"]') && Date.now() < confirmedDeadline) {
          await act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
        }
        assert.ok([...view.container.querySelectorAll("h1")].some((node) => /Order placed/i.test(node.textContent || "")), `paid fixture did not complete; statuses=${JSON.stringify([...view.container.querySelectorAll("[data-status]")].map((node) => node.getAttribute("data-status")))} text=${view.container.textContent}`);
        assert.match(view.container.querySelector("h1")?.textContent || "", /Order placed/i, "paid Order response may render success");
        await settle(() => JSON.parse(localStorage.getItem("mapshop_cart") || "[]").length === 0);
        assert.equal(pendingCheckoutStore.get().idempotency_key, "", "confirmed completion clears only the pending envelope");
      } finally {
        await view.close();
      }
    });

    await t.test("missing quote data is not quoted and keeps submit disabled", async () => {
      const view = await mount(() => Promise.resolve(pendingOrder), true, null);
      try {
        await settle(() => view.container.querySelector('[data-status="quote-unavailable"]'));
        assert.equal(view.container.querySelector('button[type="submit"]')?.disabled, true, "no quote cannot unlock checkout");
        assert.equal(view.container.querySelector('[data-status="payment-pending"]') !== null, true, "legacy pending verification remains visible");
        assert.equal(view.container.querySelector('[data-status="fee-quote-incomplete"]'), null, "no quote must not render a partial fee block");
      } finally {
        await view.close();
      }
    });

    await t.test("missing or partial fee charges stay not_quoted without invented amounts", async () => {
      for (const quoteData of [
        { ...fixtureQuote, tax: undefined, brokerage: undefined, charges: undefined },
        { ...fixtureQuote, charges: { tax: fixtureCharge(12) }, brokerage: undefined },
      ]) {
        const view = await mount(() => Promise.resolve(pendingOrder), true, quoteData);
        try {
          await settle(() => view.container.querySelector('[data-status="fee-quote-incomplete"]'));
          assert.equal(view.container.querySelector('[data-quote-state="not_quoted"]') !== null, true, "incomplete charges must be explicitly not_quoted");
          assert.equal(view.container.querySelector('button[type="submit"]')?.disabled, true, "incomplete charges cannot unlock checkout");
          assert.equal(view.container.querySelector('[data-status="payment-pending"]') !== null, true, "pending order remains unconfirmed");
          assert.equal(view.container.textContent.includes("$0.00"), false, "missing fee facts must not become zero");
        } finally {
          await view.close();
        }
      }
    });
  } finally {
    if (originals) {
      shopApi.getShop = originals.getShop;
      shopApi.getCartProduct = originals.getCartProduct;
      shopApi.getShippingZones = originals.getShippingZones;
      shopApi.getShippingQuote = originals.getShippingQuote;
      shopApi.getPaymentMethods = originals.getPaymentMethods;
      shopApi.lookupGuestOrder = originals.lookupGuestOrder;
      shopApi.createOrder = originals.createOrder;
    }
    await vite?.close();
    dom.window.close();
    for (const [key, descriptor] of saved) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key];
    }
  }
});
