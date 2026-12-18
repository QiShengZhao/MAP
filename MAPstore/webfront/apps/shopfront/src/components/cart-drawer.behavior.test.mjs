import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { fileURLToPath } from "node:url";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";


test("CartDrawer keeps one provider and restores focus through every close path", async () => {
  const dom = new JSDOM("<!doctype html><html><head></head><body></body></html>", { url: "http://localhost/store/" });
  const raf = callback => setTimeout(callback, 0);
  dom.window.requestAnimationFrame = raf;
  dom.window.cancelAnimationFrame = clearTimeout;
  const globals = { window: dom.window, document: dom.window.document, navigator: dom.window.navigator, localStorage: dom.window.localStorage, HTMLElement: dom.window.HTMLElement, Node: dom.window.Node, Element: dom.window.Element, FormData: dom.window.FormData, requestAnimationFrame: raf, cancelAnimationFrame: clearTimeout, IS_REACT_ACT_ENVIRONMENT: true };
  const saved = new Map(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  localStorage.setItem("mapshop_lang", "en");
  let vite; let root; let container;
  try {
    vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
    const React = await import("react");
    const { act, createElement: h, useRef, useState } = React;
    const { createRoot } = await import("react-dom/client");
    const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
    const { createMemoryRouter, RouterProvider } = await import("react-router-dom");
    const { CartProvider } = await vite.ssrLoadModule("/src/state/cart.tsx");
    const { UIProvider, useUI } = await vite.ssrLoadModule("/src/state/ui.tsx");
    const { I18nProvider } = await vite.ssrLoadModule("/src/i18n/index.tsx");
    const { CartDrawer } = await vite.ssrLoadModule("/src/components/layout.tsx");
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
    container = document.createElement("div"); document.body.append(container);
    const Harness = () => {
      const { openCart } = useUI(); const [mounted, setMounted] = useState(true); const safeFocus = useRef(null);
      return h("div", null,
        mounted && h("button", { type: "button", "data-cart-trigger": true, onClick: openCart }, "Open cart"),
        h("button", { type: "button", "data-remove-trigger": true, onClick: () => setMounted(false) }, "Remove opener"),
        h("main", { ref: safeFocus, tabIndex: -1, "data-focus-safe": true }, "Safe main content"),
        h(CartDrawer, { fallbackFocusRef: safeFocus }),
      );
    };
    const router = createMemoryRouter([{ path: "*", element: h(Harness) }], { basename: "/store", initialEntries: ["/store/"] });
    root = createRoot(container);
    await act(async () => root.render(h(QueryClientProvider, { client }, h(I18nProvider, null, h(CartProvider, null, h(UIProvider, null, h(RouterProvider, { router })))))));
    const flush = async () => act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
    const trigger = () => container.querySelector("[data-cart-trigger]");
    const open = async () => { trigger().focus(); await act(async () => trigger().click()); await flush(); assert.ok(container.querySelector("[data-cart-drawer]")); };
    const activeIs = node => assert.equal(document.activeElement, node);
    await open(); activeIs(container.querySelector("[data-cart-drawer-close]"));
    assert.ok(trigger().hasAttribute("inert"));
    assert.ok(container.querySelector("main").hasAttribute("inert"));
    trigger().focus();
    activeIs(container.querySelector("[data-cart-drawer-close]"));
    const tab = new dom.window.KeyboardEvent("keydown", { key: "Tab", cancelable: true, bubbles: true });
    document.activeElement.dispatchEvent(tab);
    assert.ok(tab.defaultPrevented);
    await act(async () => container.querySelector("[data-cart-drawer-close]").click()); await flush(); activeIs(trigger());
    assert.ok(!trigger().hasAttribute("inert"));
    assert.ok(!container.querySelector("main").hasAttribute("inert"));
    await open(); await act(async () => container.querySelector("[data-cart-drawer-backdrop]").click()); await flush(); activeIs(trigger());
    await open(); await act(async () => document.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }))); await flush(); activeIs(trigger());
    await open(); await act(async () => container.querySelector("[data-remove-trigger]").click()); await flush(); assert.equal(trigger(), null);
    await act(async () => document.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }))); await flush(); activeIs(container.querySelector("[data-focus-safe]"));
    assert.equal(container.querySelector("[data-cart-drawer]"), null);
    await act(async () => root.unmount()); router.dispose(); client.clear(); container.remove();
  } finally { await vite?.close(); dom.window.close(); for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key]; } }
});
