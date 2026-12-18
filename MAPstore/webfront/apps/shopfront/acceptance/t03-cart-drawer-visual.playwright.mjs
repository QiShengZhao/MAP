import assert from "node:assert/strict";
import fs from "node:fs";

const runtime = process.env.T03_CART_DRAWER_PLAYWRIGHT_RUNTIME || process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";
const base = process.env.T03_CART_DRAWER_SHOPFRONT_BASE;
const output = process.env.T03_CART_DRAWER_ARTIFACT_DIR || `/tmp/map-t03-cart-drawer-visual-${Date.now()}`;
if (!base) throw new Error("T03_CART_DRAWER_SHOPFRONT_BASE is required");
fs.mkdirSync(output, { recursive: true });
const playwright = await import(runtime);
const { chromium } = playwright.default || playwright;
const title = "T06 Professional Precision Travel Workstation Accessory Set With Extra Long Product Name";
const evidence = { source: "real isolated Catalog/Order services and Shopfront; no mock or route.fulfill", checks: [], responses: [], screenshots: [], runtimeErrors: [], consoleErrors: [] };
const check = (name, value) => { const passed = Boolean(value); evidence.checks.push({ name, passed }); assert.ok(passed, name); };

const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--no-proxy-server"] });
try {
  for (const viewport of [{ width: 1440, height: 1000 }, { width: 390, height: 844 }]) {
    const context = await browser.newContext({ viewport });
    const page = await context.newPage();
    page.setDefaultTimeout(20_000);
    await page.addInitScript(() => { localStorage.setItem("mapshop_lang", "en"); localStorage.removeItem("mapshop_cart"); });
    page.on("pageerror", error => evidence.runtimeErrors.push({ viewport: viewport.width, message: error.message }));
    page.on("console", message => { if (message.type() === "error") evidence.consoleErrors.push({ viewport: viewport.width, message: message.text() }); });
    page.on("response", response => { if (response.url().includes("/v1/shop/")) evidence.responses.push({ viewport: viewport.width, status: response.status(), method: response.request().method(), url: response.url() }); });

    await page.goto(new URL("/store/product/t06v-long-product?shop=t06v-alpha", base).href, { waitUntil: "networkidle" });
    await page.getByRole("heading", { level: 1, name: title, exact: true }).waitFor();
    await page.getByRole("button", { name: "Red", exact: true }).click();
    await page.getByText("SKU: T06V-RED-EXACT", { exact: true }).waitFor();
    const add = page.getByRole("button", { name: "Add to cart", exact: true }).first();
    await add.click();
    const drawer = page.locator("[data-cart-drawer]");
    await drawer.waitFor({ state: "visible" });
    const layers = await page.evaluate(() => {
      const panel = document.querySelector(".cart-drawer-panel");
      const scrim = document.querySelector(".cart-drawer-scrim");
      const panelRect = panel.getBoundingClientRect();
      const scrimRect = scrim.getBoundingClientRect();
      const panelStyle = getComputedStyle(panel);
      const scrimStyle = getComputedStyle(scrim);
      const point = document.elementFromPoint(panelRect.left + Math.min(8, panelRect.width / 2), Math.min(panelRect.top + 120, window.innerHeight - 1));
      return { panel: { left: panelRect.left, right: panelRect.right, width: panelRect.width, height: panelRect.height, background: panelStyle.backgroundColor, opacity: panelStyle.opacity, zIndex: panelStyle.zIndex }, scrim: { left: scrimRect.left, top: scrimRect.top, width: scrimRect.width, height: scrimRect.height, zIndex: scrimStyle.zIndex }, panelOwnsPoint: panel.contains(point) };
    });
    check(`${viewport.width}px real catalog response is present`, evidence.responses.some(response => response.viewport === viewport.width && response.status === 200));
    check(`${viewport.width}px drawer contains real cart product`, (await drawer.innerText()).includes(title));
    check(`${viewport.width}px drawer has a merchant/currency group`, await page.locator(".cart-drawer-group").count() >= 1 && await page.locator(".cart-drawer-group-title").first().isVisible());
    check(`${viewport.width}px drawer has amount and one primary CTA`, await drawer.locator(".cart-subtotal strong").isVisible() && await drawer.locator(".btn-primary").count() === 1 && await drawer.locator(".cart-drawer-primary").isVisible());
    check(`${viewport.width}px single group checkout is primary`, await drawer.locator('.cart-drawer-primary[data-action="checkout-group"]').isVisible() && await drawer.locator(".cart-drawer-group-cta").count() === 0 && await drawer.locator('.cart-review-link').isVisible());
    evidence.layerSnapshots ??= [];
    evidence.layerSnapshots.push({ viewport: viewport.width, layers });
    check(`${viewport.width}px drawer surface is opaque and above scrim`, layers.panel.background === "rgb(255, 255, 255)" && layers.panel.opacity === "1" && Number(layers.panel.zIndex) > Number(layers.scrim.zIndex) && layers.panelOwnsPoint);
    check(`${viewport.width}px scrim covers viewport behind panel`, layers.scrim.left === 0 && layers.scrim.top === 0 && layers.scrim.width >= viewport.width && layers.scrim.height >= viewport.height);
    check(`${viewport.width}px drawer has a clear bounded edge`, layers.panel.left >= 0 && layers.panel.right <= viewport.width + 1 && layers.panel.width <= (viewport.width < 640 ? viewport.width : 512) + 1);
    check(`${viewport.width}px close and visible actions meet 44px`, await page.locator(".cart-drawer-panel button:visible").evaluateAll(nodes => nodes.every(node => { const rect = node.getBoundingClientRect(); return rect.width >= 44 && rect.height >= 44; })));
    check(`${viewport.width}px drawer has no horizontal overflow`, await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1));
    await page.screenshot({ path: `${output}/cart-drawer-${viewport.width}.png`, fullPage: false });
    evidence.screenshots.push(`${output}/cart-drawer-${viewport.width}.png`);

    await page.locator("[data-cart-drawer-close]").click();
    check(`${viewport.width}px close restores focus to add trigger`, await add.evaluate(node => document.activeElement === node));
    const cartTrigger = page.locator("[aria-controls='cart-drawer']").first();
    await cartTrigger.click(); await page.locator("[data-cart-drawer]").waitFor({ state: "visible" });
    if (viewport.width >= 640) {
      await page.locator("[data-cart-drawer-backdrop]").click({ position: { x: 3, y: 3 } });
      check(`${viewport.width}px scrim close restores trigger focus`, await cartTrigger.evaluate(node => document.activeElement === node));
    } else {
      check(`${viewport.width}px full-width drawer leaves no exposed scrim click target`, await page.locator("[data-cart-drawer-backdrop]").evaluate(node => { const panel = document.querySelector(".cart-drawer-panel"); const scrim = node.getBoundingClientRect(); const panelRect = panel.getBoundingClientRect(); return panelRect.left <= scrim.left && panelRect.right >= scrim.right; }));
    }
    if (viewport.width < 640) { await page.keyboard.press("Escape"); check(`${viewport.width}px Escape close restores trigger focus`, await cartTrigger.evaluate(node => document.activeElement === node)); }
    await cartTrigger.click(); await page.locator("[data-cart-drawer]").waitFor({ state: "visible" });
    if (viewport.width >= 640) { await page.keyboard.press("Escape"); check(`${viewport.width}px Escape close restores trigger focus`, await cartTrigger.evaluate(node => document.activeElement === node)); }
    await context.close();
  }
  check("real browser has no runtime errors", evidence.runtimeErrors.length === 0);
  check("real browser has no unexpected console errors", evidence.consoleErrors.length === 0);
  evidence.passed = true;
} catch (error) {
  evidence.passed = false;
  evidence.fatal = String(error?.stack || error);
  console.error(evidence.fatal);
  process.exitCode = 1;
} finally {
  fs.writeFileSync(`${output}/evidence.json`, JSON.stringify(evidence, null, 2));
  await browser.close();
}
