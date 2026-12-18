import assert from "node:assert/strict";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

// The repository has no DOM-test dependency. This deliberately small host is
// enough to mount React DOM and exercise the real React Query hook without
// adding jsdom/Vitest or changing production packages.
class FakeEventTarget {
  addEventListener() {}
  removeEventListener() {}
}

class FakeNode extends FakeEventTarget {
  constructor(nodeType, ownerDocument) {
    super();
    this.nodeType = nodeType;
    this.ownerDocument = ownerDocument;
    this.parentNode = null;
    this.childNodes = [];
  }
  appendChild(node) { node.parentNode?.removeChild(node); node.parentNode = this; this.childNodes.push(node); return node; }
  insertBefore(node, before) {
    node.parentNode?.removeChild(node); node.parentNode = this;
    const index = before ? this.childNodes.indexOf(before) : -1;
    if (index < 0) this.childNodes.push(node); else this.childNodes.splice(index, 0, node);
    return node;
  }
  removeChild(node) { const index = this.childNodes.indexOf(node); if (index >= 0) this.childNodes.splice(index, 1); node.parentNode = null; return node; }
  get firstChild() { return this.childNodes[0] || null; }
  get nextSibling() { return this.parentNode ? this.parentNode.childNodes[this.parentNode.childNodes.indexOf(this) + 1] || null : null; }
  contains(node) { return node === this || this.childNodes.some((child) => child.contains?.(node)); }
  get textContent() { return this.childNodes.map((child) => child.textContent || "").join(""); }
  set textContent(value) { this.childNodes = value ? [new FakeText(String(value), this.ownerDocument)] : []; }
}

class FakeText extends FakeNode {
  constructor(value, ownerDocument) { super(3, ownerDocument); this.nodeValue = value; }
  get textContent() { return this.nodeValue; }
  set textContent(value) { this.nodeValue = String(value); }
}

class FakeElement extends FakeNode {
  constructor(tagName, ownerDocument) {
    super(1, ownerDocument);
    this.tagName = tagName.toUpperCase();
    this.nodeName = this.tagName;
    this.style = {};
    this.attributes = new Map();
  }
  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  removeAttribute(name) { this.attributes.delete(name); }
  hasAttribute(name) { return this.attributes.has(name); }
  getAttribute(name) { return this.attributes.get(name) || null; }
  focus() {}
}

class FakeDocument extends FakeNode {
  constructor() {
    super(9, null);
    this.ownerDocument = this;
    this.documentElement = new FakeElement("html", this);
    this.body = new FakeElement("body", this);
    this.documentElement.appendChild(this.body);
    this.appendChild(this.documentElement);
    this.activeElement = this.body;
    this.defaultView = null;
  }
  createElement(tagName) { return new FakeElement(tagName, this); }
  createElementNS(_namespace, tagName) { return this.createElement(tagName); }
  createTextNode(value) { return new FakeText(value, this); }
  createComment(value) { const node = new FakeText(value, this); node.nodeType = 8; return node; }
  createEvent() { return { initEvent() {} }; }
}

const document = new FakeDocument();
const window = new FakeEventTarget();
window.document = document;
window.Node = FakeNode;
window.HTMLElement = FakeElement;
window.HTMLIFrameElement = class FakeIFrame extends FakeElement {};
document.defaultView = window;
const temporaryGlobals = ["document", "window", "Node", "HTMLElement", "HTMLIFrameElement", "IS_REACT_ACT_ENVIRONMENT", "navigator"];
const originalGlobals = new Map(temporaryGlobals.map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)]));
Object.assign(globalThis, {
  document,
  window,
  Node: FakeNode,
  HTMLElement: FakeElement,
  HTMLIFrameElement: window.HTMLIFrameElement,
  IS_REACT_ACT_ENVIRONMENT: true,
});
// Node 24 exposes navigator through a read-only getter. Keep that host value;
// older Node versions receive the minimal browser-shaped fixture instead.
if (!originalGlobals.get("navigator")) {
  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    value: { userAgent: "shipping-quote-contract" },
  });
}
function restoreGlobals() {
  for (const [name, descriptor] of originalGlobals) {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor);
    else delete globalThis[name];
  }
}

let vite;
try {
  vite = await createTestViteServer({ root: process.cwd(), appType: "custom" });
  const React = await import("react");
  const { act } = React;
  const { createRoot } = await import("react-dom/client");
  const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
  const { shopApi } = await vite.ssrLoadModule("/src/api/client.ts");
  const { useShippingQuote } = await vite.ssrLoadModule("/src/api/shipping-quote.ts");
  const { hasKnownTaxQuote, isShippingQuoteReady } = await vite.ssrLoadModule("/src/lib/shipping-quote.ts");
  const originalQuote = shopApi.getShippingQuote;
  const requests = [];
  const snapshots = [];
  shopApi.getShippingQuote = (country, items, shop, signal, currency) => new Promise((resolve, reject) => {
    requests.push({ country, items, shop, signal, currency, resolve, reject });
  });

  function Probe({ country, variantId, quantity, currency }) {
    const quote = useShippingQuote({
      country,
      shop: "merchant-a",
      lines: [{ productId: "sku-product", variantId, quantity }],
      currency,
      revision: quantity * 1000,
    });
    const ready = isShippingQuoteReady(quote.isCurrent, quote.data?.currency, currency, quote.data?.shipping_fee_cents, quote.data?.tax);
    snapshots.push({ country, variantId, quantity, currency, fee: quote.isCurrent ? quote.data?.shipping_fee_cents : undefined, ready });
    return React.createElement("button", { disabled: !ready }, quote.isCurrent ? String(quote.data?.shipping_fee_cents) : "requoting");
  }

  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const container = document.createElement("div");
  const root = createRoot(container);
  const render = async (props) => {
    await act(async () => {
      root.render(React.createElement(QueryClientProvider, { client }, React.createElement(Probe, props)));
      await Promise.resolve();
    });
  };
  const flush = async () => act(async () => {
    await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
    await Promise.resolve();
  });
  const disabled = (node) => node.disabled === true || node.hasAttribute("disabled");

  await render({ country: "US", variantId: "red", quantity: 1, currency: "USD" });
  assert.equal(requests.length, 1);
  await render({ country: "CA", variantId: "red", quantity: 1, currency: "USD" });
  assert.equal(requests.length, 2, "destination change starts a replacement quote");
  assert.equal(requests[0].signal.aborted, true, "country A request receives React Query cancellation");
  requests[0].resolve({ currency: "USD", shipping_fee_cents: 111, tax: { collected: false, due_on_delivery_cents: 0 } });
  await flush();
  assert.equal(snapshots.at(-1).fee, undefined, "late country A response is never rendered for country B");
  assert.equal(disabled(container.firstChild), true, "re-quoting keeps the DOM submit gate disabled");

  await render({ country: "CA", variantId: "blue", quantity: 2, currency: "USD" });
  assert.equal(requests.length, 3, "SKU and quantity change starts another quote");
  assert.equal(requests[1].signal.aborted, true, "superseded country B quote is cancelled");
  requests[1].resolve({ currency: "USD", shipping_fee_cents: 222, tax: { collected: false, due_on_delivery_cents: 0 } });
  await flush();
  assert.equal(snapshots.at(-1).fee, undefined, "old SKU/quantity fee stays hidden while re-quoting");
  assert.equal(disabled(container.firstChild), true, "the DOM gate remains disabled before the new quote settles");

  requests[2].resolve({ currency: "EUR", shipping_fee_cents: 333, tax: { collected: false, due_on_delivery_cents: 0 } });
  const settlementDeadline = Date.now() + 2_000;
  while (snapshots.at(-1)?.fee !== 333 && Date.now() < settlementDeadline) {
    await flush();
  }
  assert.equal(snapshots.at(-1).fee, 333, "the current response may render for disclosure");
  assert.equal(snapshots.at(-1).ready, false, "a quote in a different currency cannot unlock checkout");
  assert.equal(disabled(container.firstChild), true, "currency mismatch is disabled in the mounted DOM probe");

  assert.equal(hasKnownTaxQuote({ status: "not_quoted", amount_cents: null }), false, "not_quoted tax cannot be treated as zero");
  assert.equal(isShippingQuoteReady(true, "USD", "USD", 100, { status: "not_quoted", amount_cents: null }), false, "not_quoted tax keeps checkout locked");
  assert.equal(isShippingQuoteReady(true, "USD", "USD", 100, { collected: false, due_on_delivery_cents: 0 }), true, "explicit zero due-on-delivery tax is known");
  assert.equal(isShippingQuoteReady(true, "USD", "USD", 100, { collected: true, payable_cents: 0 }), true, "explicit zero collected tax is known");

  await render({ country: "CA", variantId: "green", quantity: 3, currency: "USD" });
  assert.equal(requests.length, 4, "another basket identity starts a fresh quote");
  assert.equal(disabled(container.firstChild), true, "refreshing after a settled quote cannot keep the old submit gate open");
  requests[3].reject(new Error("network unavailable"));
  await flush();
  assert.equal(snapshots.at(-1).ready, false, "a failed refresh cannot keep the previous quote ready");
  assert.equal(disabled(container.firstChild), true, "a failed refresh keeps the DOM submit gate disabled");

  await render({ country: "CA", variantId: "green", quantity: 3, currency: "EUR" });
  assert.equal(requests.length, 5, "a currency change alone requires a fresh quote");
  assert.equal(requests[4].currency, "EUR");
  assert.equal(disabled(container.firstChild), true);
  await act(async () => { root.unmount(); });
  client.clear();
  shopApi.getShippingQuote = originalQuote;
} finally {
  await vite?.close();
  restoreGlobals();
}

  console.log("shipping quote lifecycle: cancellation, stale-response hiding, currency/tax gates, and failed-refresh lock passed");
