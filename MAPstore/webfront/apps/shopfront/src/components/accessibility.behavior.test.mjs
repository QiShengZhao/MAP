import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { JSDOM } from "jsdom";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

test("skip link precedes the first navigation and leaves history scroll restoration intact", async () => {
  const app = await readFile(new URL("../App.tsx", import.meta.url), "utf8");
  const layout = app.slice(app.indexOf("function Layout()"));
  assert.ok(layout.indexOf('href="#shop-main"') >= 0 && layout.indexOf('href="#shop-main"') < layout.indexOf("<AnnouncementBar"));
  assert.match(layout, /a11y\.skipToContent/);
  assert.match(layout, /id="shop-main" tabIndex=\{-1\}/);
  assert.match(layout, /focus\(\{ preventScroll: true \}\)/);
  assert.match(layout, /"POP"/);
  const css = await readFile(new URL("../styles/accessibility.css", import.meta.url), "utf8");
  for (const rule of ["scroll-padding-top", "scroll-padding-bottom", ":focus-visible", "prefers-reduced-motion: reduce", "forced-colors: active"]) {
    assert.ok(css.includes(rule), rule);
  }
});

test("keyboard access to categories, menu and non-modal analytics preferences", async t => {
  const { window } = new JSDOM("<html><body><div id='root'></div><div inert id='other'></div></body></html>", {
    url: "http://localhost/store/", pretendToBeVisual: true,
  });
  const writes = [];
  const globals = {
    window, document: window.document, localStorage: window.localStorage, HTMLElement: window.HTMLElement,
    Node: window.Node, Element: window.Element, IS_REACT_ACT_ENVIRONMENT: true,
    fetch: async (url, options) => {
      assert.match(String(url), /analytics-consent/);
      const consent = options.method === "POST" ? JSON.parse(options.body).consent : "unknown";
      if (options.method === "POST") writes.push(consent);
      return Response.json({ consent, policy_version: "shop-analytics-v1" });
    },
  };
  const saved = new Map(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  window.HTMLElement.prototype.scrollIntoView = () => {};
  const vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
  let dispose;
  t.after(async () => {
    await dispose?.();
    await vite.close();
    window.close();
    for (const [key, descriptor] of saved) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  });
  const { act, createElement: h } = await import("react");
  const { createRoot } = await import("react-dom/client");
  const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
  const { MemoryRouter } = await import("react-router-dom");
  const { CartProvider } = await vite.ssrLoadModule("/src/state/cart.tsx");
  const { UIProvider } = await vite.ssrLoadModule("/src/state/ui.tsx");
  const { I18nProvider } = await vite.ssrLoadModule("/src/i18n/index.tsx");
  const { shopApi } = await vite.ssrLoadModule("/src/api/client.ts");
  shopApi.getCategories = async () => [{ id: "home", slug: "home", name: "Home & kitchen" }];
  shopApi.getShippingZones = async () => ({ zones: [] });
  const { Header } = await vite.ssrLoadModule("/src/components/layout.tsx");
  const { AnalyticsConsentPreferences } = await vite.ssrLoadModule("/src/components/AnalyticsConsentPreferences.tsx");
  const client = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity, retry: false } } });
  const find = selector => document.querySelector(selector);
  const root = createRoot(find("#root"));
  dispose = async () => { await act(async () => root.unmount()); client.clear(); };
  const key = async (key, shiftKey = false) => act(async () => {
    document.activeElement.dispatchEvent(new window.KeyboardEvent("keydown", { key, shiftKey, bubbles: true, cancelable: true }));
  });
  const click = async node => act(async () => { node.focus(); node.click(); });
  const focusIs = node => assert.ok(node && document.activeElement === node, "unexpected focus: " + document.activeElement.tagName);
  const shell = h(MemoryRouter, null, h(Header), h(AnalyticsConsentPreferences), h("main", { id: "shop-main", tabIndex: -1 }, h("button", null, "Action")));
  await act(async () => root.render(h(QueryClientProvider, { client }, h(I18nProvider, null, h(CartProvider, null, h(UIProvider, null, shell))))));
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });

  await t.test("desktop keyboard opens the category list and Escape returns to its button", async () => {
    const trigger = find(".shop-main-links button");
    trigger.focus();
    await key("ArrowDown");
    assert.equal(trigger.getAttribute("aria-expanded"), "true");
    focusIs(find("#market-departments a"));
    await key("Escape");
    focusIs(trigger);
    assert.equal(trigger.getAttribute("aria-expanded"), "false");
  });
  await t.test("both mobile launchers isolate the background and wrap Tab in either direction", async () => {
    for (const selector of [".shop-bottom-nav button", ".shop-brand button"]) {
      const trigger = find(selector);
      await click(trigger);
      const dialog = find("#shop-menu");
      assert.ok(dialog && find("main").hasAttribute("inert"));
      assert.equal(trigger.getAttribute("aria-expanded"), "true");
      focusIs(dialog.querySelector("button"));
      find("main button").focus();
      focusIs(dialog.querySelector("button"));
      const links = dialog.querySelectorAll("a");
      links[0].focus();
      await key("Tab", true);
      focusIs(links[links.length - 1]);
      await key("Tab");
      focusIs(links[0]);
      await key("Escape");
      focusIs(trigger);
      assert.equal(trigger.getAttribute("aria-expanded"), "false");
      assert.ok(!find("main").hasAttribute("inert") && find("#other").hasAttribute("inert"));
      assert.equal(document.body.style.overflow, "");
    }
  });
  await t.test("keyboard focus clears the sticky header and bottom bar without moving visible controls", async () => {
    const target = find("main button");
    const entry = find(".shop-brand button");
    const scroll = [];
    const rect = (top, height) => ({ top, height, bottom: top + height });
    const original = window.HTMLElement.prototype.getBoundingClientRect;
    const raf = window.requestAnimationFrame, cancel = window.cancelAnimationFrame, scrollBy = window.scrollBy;
    try {
      window.requestAnimationFrame = callback => { callback(0); return 1; };
      window.cancelAnimationFrame = () => {};
      window.scrollBy = value => scroll.push(value.top);
      find(".shop-header").getBoundingClientRect = () => rect(0, 112);
      find(".shop-bottom-nav").getBoundingClientRect = () => rect(690, 78);
      for (const top of [64, 250, 672]) {
        entry.focus();
        target.getBoundingClientRect = () => rect(top, 44);
        target.focus();
      }
      assert.deepEqual(scroll, [-56, 34]);
    } finally {
      for (const node of [target, find(".shop-header"), find(".shop-bottom-nav")]) node.getBoundingClientRect = original;
      Object.assign(window, { requestAnimationFrame: raf, cancelAnimationFrame: cancel, scrollBy });
    }
  });
  await t.test("analytics dismissal never grants consent or traps focus, and saving restores its entry", async () => {
    const entry = find(".analytics-consent-entry");
    assert.equal(find("#analytics-consent").getAttribute("aria-modal"), "false");
    await click(entry);
    focusIs(find("#analytics-consent-title"));
    await key("Escape");
    focusIs(entry);
    assert.deepEqual(writes, []);
    await click(entry);
    await click(find(".analytics-consent-actions button:last-child"));
    assert.deepEqual(writes, ["denied"]);
    assert.ok(!find("#analytics-consent"));
    focusIs(entry);
  });
});
