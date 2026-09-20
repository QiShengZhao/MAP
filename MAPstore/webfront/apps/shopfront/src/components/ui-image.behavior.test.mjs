import assert from "node:assert/strict";
import test from "node:test";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

const domRequire = createRequire(`${process.env.MAP_DOM_TOOLS || "/private/tmp/map-support-dom"}/package.json`);
const { JSDOM } = domRequire("jsdom");

test("Img mounts without React DOM warnings and preserves native image priority semantics", async () => {
  const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "http://localhost/store/" });
  const saved = new Map(["window", "document", "navigator", "HTMLElement", "Node", "IS_REACT_ACT_ENVIRONMENT"].map((key) => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries({ window: dom.window, document: dom.window.document, navigator: dom.window.navigator, HTMLElement: dom.window.HTMLElement, Node: dom.window.Node, IS_REACT_ACT_ENVIRONMENT: true })) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  let vite;
  const warnings = [];
  const originalError = console.error;
  console.error = (...args) => warnings.push(args.join(" "));
  try {
    vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
    const React = await import("react");
    const { act, createElement: h } = React;
    const { createRoot } = await import("react-dom/client");
    const { Img } = await vite.ssrLoadModule("/src/components/ui.tsx");
    const { I18nProvider } = await vite.ssrLoadModule("/src/i18n/index.tsx");
    const container = document.createElement("div"); document.body.append(container); const root = createRoot(container);
    const renderImg = props => root.render(h(I18nProvider, null, h(Img, props)));
    await act(async () => renderImg({ src: "/fixture.jpg", alt: "Fixture", priority: true, ratio: "8 / 5" }));
    const priorityImage = container.querySelector("img");
    assert.equal(priorityImage?.getAttribute("fetchpriority"), "high"); assert.equal(priorityImage?.getAttribute("loading"), "eager"); assert.equal(priorityImage?.getAttribute("width"), "1600"); assert.equal(priorityImage?.getAttribute("height"), "1000");
    await act(async () => renderImg({ src: "/fixture-lazy.jpg", alt: "", priority: false }));
    const lazyImage = container.querySelector("img"); assert.equal(lazyImage?.getAttribute("loading"), "lazy"); assert.equal(lazyImage?.getAttribute("fetchpriority"), null);
    await act(async () => renderImg({ src: "", alt: "Real product name", fallback: "product" }));
    assert.match(container.querySelector('[role="img"]')?.getAttribute("aria-label") || "", /^Real product name\. /);
    assert.equal(container.querySelector('[role="img"]')?.getAttribute("data-image-fallback-visual"), "true");
    assert.equal(container.querySelector('figure[role="img"]')?.getAttribute("data-image-asset-kind"), "generated-neutral-product-fallback");
    assert.equal(container.querySelector('figure[role="img"]')?.getAttribute("data-image-asset-state"), "loading");
    assert.equal(container.querySelector('picture')?.getAttribute("data-image-asset-media"), "responsive");
    assert.equal(container.querySelector('source[type="image/avif"]')?.getAttribute("srcset")?.includes("product-image-unavailable-v1-640.avif"), true);
    assert.equal(container.querySelector('[role="img"]')?.textContent?.includes("Merchant has not provided a product image"), true);
    assert.equal(warnings.some((warning) => warning.includes("fetchPriority")), false, warnings.join("\n"));
    await act(async () => root.unmount()); container.remove();
  } finally { console.error = originalError; await vite?.close(); dom.window.close(); for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key]; } }
});
